# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Library management tools for Altium Designer MCP Server."""

import asyncio
import json
import math
import os
import re
from pathlib import Path
from typing import Any

from ... import dblib_direct
from ...atomicfile import replace_with_retry
from ...bridge import get_bridge
from ...bridge.path_spelling import same_file
from ...bridge.payload import payload_safe
from ...config import get_config
from ...library_db import is_dblib_path, redact_connection_text, redact_reply, search_hit_as_result
from ...preferences import if_the_user_insists
from ...units import format_length, length_in, normalise_units
from ...via_structures import via_structure_number
from ..datasheet_hints import tag_response

_PCBLIB_CHECKS = (
    "duplicate_pads",
    "duplicate_primitives",
    "missing_pad_names",
    "mirrored_component",
    "offset_reference",
    "shorted_copper",
    "unconnected_copper",
    "duplicate_footprints",
)

_SUPPLIER_LINK_FIELDS = ("manufacturer", "mpn", "supplier", "supplier_part_number")

_SCHLIB_CHECKS = (
    "duplicate_pins",
    "duplicate_component",
    "missing_pin_number",
    "missing_default_designator",
    "missing_footprint",
    "missing_description",
    "missing_pin_name",
    "missing_pins_in_sequence",
)


def _extracted_sources(result: dict) -> dict:
    """An extract_intlib reply that found no source is a failure.

    The script lists the extract folder itself (sch_libs / pcb_libs); this
    only turns "nothing appeared" into ok false with the reason.
    """
    if not (result.get("sch_lib_found") or result.get("pcb_lib_found")):
        result["ok"] = False
        result["reason"] = (
            "nothing was extracted into "
            + str(result.get("extract_dir") or "")
            + (": " + result["problem"] if result.get("problem") else "")
        )
    return result


def _file_locked(path: str) -> bool | None:
    """Whether another process holds ``path`` against writing.

    A handle probe only: the file is opened for update and closed with
    nothing read or written. None when the file is missing.
    """
    p = Path(path)
    if not p.is_file():
        return None
    try:
        with open(p, "r+b"):
            pass
    except PermissionError:
        return True
    except OSError:
        return None
    return False


def _file_stamps(folder: Path) -> dict:
    """Each file directly in ``folder`` and its modified time."""
    stamps = {}
    try:
        for entry in folder.iterdir():
            if entry.is_file():
                stamps[str(entry)] = entry.stat().st_mtime
    except OSError:
        pass
    return stamps


def _schlib_check_report(library: Path, since: float):
    """Altium's component rule check report for ``library``: the
    ``<library>.ERR`` written beside it since ``since``. Returns the path
    (None when no fresh report is there) and one entry per symbol with
    the problems Altium named, e.g. ``["No Footprint"]``."""
    report = library.with_suffix(".ERR")
    try:
        if not report.is_file() or report.stat().st_mtime < since:
            return None, []
        text = report.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, []
    problems = []
    rows = False
    for line in text.splitlines():
        if line.startswith("-----"):
            rows = True
            continue
        if not rows or not line.strip():
            continue
        name = line.split("(", 1)[0].strip()
        found = re.findall(r"\(([^)]*)\)", line)
        if name and found:
            problems.append({"symbol": name, "problems": found})
    return report, problems


def _encode_layer_ops(layers) -> "str | dict":
    """Layer dicts to the batch string, or a refusal dict.

    Shared by ``lib_set_mech_layers`` and ``lib_run_across``. It lived
    inside the first of those, so a sweep passing the same list through
    the second sent a JSON array where the handler expected the encoded
    string. The handler parsed no operations from it, changed nothing,
    and reported success, which across twenty two libraries read as
    twenty two successes and no work done.
    """
    if not isinstance(layers, (list, tuple)):
        return {
            "success": False,
            "error": (f"layers must be a list of dicts, got {type(layers).__name__}"),
        }
    ops: list[str] = []
    for entry in layers:
        if not isinstance(entry, dict):
            return {"success": False, "error": f"each layer must be a dict, got {entry!r}"}
        name = str(entry.get("layer") or "").strip()
        if not name:
            return {"success": False, "error": "every layer entry needs a 'layer' key"}
        fields = [f"layer={name}"]
        if entry.get("name") is not None:
            fields.append(f"name={entry['name']}")
        if entry.get("enabled") is not None:
            fields.append(f"enabled={'true' if entry['enabled'] else 'false'}")
        if entry.get("kind") is not None:
            fields.append(f"kind={entry['kind']}")
        joined = ";".join(str(f) for f in fields)
        # ';' separates fields and '~~' separates operations, so a value
        # carrying either would silently split into something else.
        if "~~" in joined:
            return {
                "success": False,
                "error": (f"a value contains the '~~' separator and cannot be encoded: {joined}"),
            }
        ops.append(joined)

    if not ops:
        return {
            "success": False,
            "error": (
                "layers is empty, so nothing would change. An "
                "empty request that reports success is how a "
                "library gets skipped unnoticed"
            ),
        }
    return "~~".join(ops)


# Schematic symbol grid is 100 mils. Every pin Location and every
# rectangle/line corner authored via the lib_add_* tools is rounded to
# this grid before the bridge call. Off-grid pins break wire routing
# in placed instances; off-grid rectangle corners produce blurry-looking
# bodies and prevent the Altium snap mechanism from aligning them.
# This is a hard invariant, not a hint -- every coord goes through here.
_SCHEMATIC_GRID_MILS = 100

# Footprint-policy sweep: footprints per bulk-geometry page, and the per-page
# timeout. The first page also opens the PcbLib, which on a large library is
# seconds; the default command timeout is far too short for it.
_GEOMETRY_PAGE = 250
_GEOMETRY_TIMEOUT = 120.0

# A repaired designator further than this from its pads did not land on the
# part. The biggest footprints here span a couple of thousand mils; a designator
# dropped at the board origin is ~50000 away.
_STRAY_MILS = 5000

# Apply/reload passes before giving up. Each pass fixes what the previous one's
# geometry change revealed (a resized text has a new bounding box). Convergence
# is fast -- ~90% in the first pass -- so this is a runaway guard, not a budget.
_MAX_PASSES = 6


def _batch_encoding() -> str:
    """The encoding the Pascal batch reader actually decodes.

    The batch handlers read with classic AssignFile/ReadLn, which hands
    Altium bytes in the SYSTEM ANSI codepage; Python's name for that is
    "mbcs" (Windows only). The previous latin-1 choice was wrong twice
    on a CP1252 machine: 0x80-0x9F characters (trademark sign, curly
    quotes, en/em dashes) crashed the tool with UnicodeEncodeError, and
    any latin-1/ANSI divergence would have reached Altium as the wrong
    character. Off Windows there is no "active ANSI codepage", so fall
    back to cp1252, the codepage of the Windows machine the workspace
    is shared with in every real deployment.
    """
    try:
        "".encode("mbcs")
        return "mbcs"
    except LookupError:
        return "cp1252"


def _first_unencodable(value: str, encoding: str) -> str:
    """The first character of ``value`` the codepage cannot represent.

    Not taken from UnicodeEncodeError.start/end: the native mbcs codec
    reports those in UTF-16 code units, so slicing the code-point
    string with them lands past an astral character and names ''.
    """
    for ch in value:
        try:
            ch.encode(encoding)
        except UnicodeEncodeError:
            return ch
    return ""


def _edit_line(act: dict) -> str:
    """One tab-separated edit row: name, layer_id, x, y, height, create.

    An empty field tells the script to leave that property alone.
    """

    def _f(key):
        v = act.get(key)
        return "" if v is None else str(v)

    return "\t".join(
        (
            str(act["footprint"]),
            _f("layer_id"),
            _f("x"),
            _f("y"),
            _f("height"),
            "1" if act.get("create") else "0",
        )
    )


def write_designator_edits(workspace_dir, actions) -> tuple:
    """Write the edit file the bulk script reads. Returns (path, written,
    rejected).

    A footprint whose name contains a tab or newline cannot be expressed in
    this format; it is rejected rather than silently corrupting the row that
    follows it. Written atomically (temp + replace) so the script can never
    observe a half-written file.
    """
    import os
    import tempfile
    from pathlib import Path

    written, rejected = [], []
    for act in actions:
        name = str(act.get("footprint", ""))
        if not name or "\t" in name or "\n" in name or "\r" in name:
            rejected.append({"footprint": name, "reason": "name contains a tab or newline"})
            continue
        written.append(act)

    path = Path(workspace_dir) / "designator_edits.tsv"
    body = "".join(_edit_line(a) + "\n" for a in written)
    fd, tmp = tempfile.mkstemp(dir=str(workspace_dir), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(body)
        replace_with_retry(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path, written, rejected


def _same_plan(a, b) -> bool:
    """Two plans that ask for exactly the same edits. If a pass applied and the
    next plan is identical, nothing landed and repeating will not help."""

    def key(acts):
        return sorted(
            (
                x["footprint"],
                x.get("x"),
                x.get("y"),
                x.get("layer_id"),
                x.get("height"),
                x.get("create"),
            )
            for x in acts
        )

    return bool(a) and key(a) == key(b)


def _step_solid_count(path: str) -> int | None:
    """Solids in a STEP file, or None when it cannot be read."""
    try:
        text = Path(path).read_text(encoding="latin-1", errors="ignore")
    except OSError:
        return None
    return text.count("MANIFOLD_SOLID_BREP(") + text.count("BREP_WITH_VOIDS(")


async def _remove_old_bodies(bridge, footprint: str) -> dict:
    """Take a footprint's 3D bodies off before a new model is linked.

    Linking adds a body; it never replaced one. A follow-up take rebuilt
    every footprint's model and each kept its old plain box beside the
    new one, removed afterwards by hand.
    """
    if not footprint.strip():
        return {"skipped": "no footprint name, so the current one's bodies were left as they are"}
    try:
        out = await bridge.send_command_async(
            "library.delete_footprint_primitives",
            {"footprint_name": footprint, "object_type": "component_body", "confirm": "true"},
        )
    except Exception as exc:  # noqa: BLE001 - the error goes into the result
        return {"error": str(exc)}
    if isinstance(out, dict):
        return {"removed": out.get("removed", 0), "leftover": out.get("leftover", 0)}
    return {"removed": 0}


async def _save_library(bridge, library_path) -> tuple[bool, str]:
    """Write ONE library to disk: (saved, reason).

    These passes used application.save_all, which writes every open
    document, so fixing one library's designators rewrote sheets and
    boards in other projects (issue #94). save_document measures the save
    by the file getting newer, and file times tick every two seconds, so
    a save right after the previous one is tried once more.
    """
    params = {"file_path": library_path} if library_path else {}
    reply: dict = {}
    for attempt in range(2):
        reply = await bridge.send_command_async(
            "application.save_document", params, timeout=_GEOMETRY_TIMEOUT
        )
        reply = reply if isinstance(reply, dict) else {}
        if reply.get("saved"):
            return True, ""
        if attempt == 0:
            await asyncio.sleep(2.1)
    return False, str(reply.get("reason") or "the library did not get newer on disk")


async def _open_document(bridge, path: str) -> str:
    """Make sure Altium has ``path`` open as a document; '' or the problem.

    Focused when it is open already; opened (WorkspaceManager:OpenObject)
    and focused when it is not.
    """
    from ...bridge.exceptions import AltiumError

    async def focus() -> str:
        try:
            await bridge.send_command_async("application.set_active_document", {"file_path": path})
            return ""
        except AltiumError as exc:
            return str(exc)

    problem = await focus()
    if problem and "not loaded" in problem.lower():
        try:
            await bridge.send_command_async(
                "application.run_process",
                {
                    "process_name": "WorkspaceManager:OpenObject",
                    "parameters": f"ObjectKind=Document|FileName={path}",
                },
            )
        except AltiumError as exc:
            return f"could not open {path}: {exc}"
        problem = await focus()
    return f"could not open {path}: {problem}" if problem else ""


async def _reload_library(bridge, library_path) -> bool:
    """Close and reopen the PcbLib so Altium rebuilds its caches from disk.

    ``IPCB_Text.BoundingRectangle`` is populated at load and is NOT refreshed by
    assigning XLocation or Size. Without a reload, everything read after a write
    reports the text's OLD extent, and a centring pass computed from that moves
    the text by a wrong delta. Save before calling this.
    """
    if not library_path:
        return False
    try:
        res = await bridge.send_command_async(
            "library.reload_library", {"library_path": library_path}, timeout=_GEOMETRY_TIMEOUT
        )
        return bool(isinstance(res, dict) and res.get("reloaded"))
    except Exception:  # noqa: BLE001 - False is the answer; each caller reports it
        return False


async def _apply_edits(bridge, actions, resolved_path, failed):
    """Write one batch of designator edits. Returns (applied, created)."""
    edits_path, written, rejected = write_designator_edits(bridge.config.workspace_dir, actions)
    failed.extend(rejected)
    if not written:
        return 0, 0

    params = {"edits_path": str(edits_path)}
    if resolved_path:
        params["library_path"] = resolved_path
    try:
        res = await bridge.send_command_async(
            "library.set_designators", params, timeout=_GEOMETRY_TIMEOUT
        )
        res = res if isinstance(res, dict) else {}
    except Exception as e:  # noqa: BLE001 - the error goes into the result
        failed.append({"footprint": "*", "error": str(e)})
        return 0, 0

    if res.get("failed"):
        failed.append({"footprint": "*", "error": f"{res['failed']} edits failed"})
    if res.get("refused"):
        # The script refused to create a designator on a footprint that already
        # had one. Never silent: that guard firing means reader and writer
        # disagree about what exists.
        failed.append(
            {
                "footprint": "*",
                "error": f"{res['refused']} creates refused (footprint already had a .Designator)",
            }
        )
    for name in res.get("missing", []):
        failed.append({"footprint": name, "error": "not found in library"})
    for name in res.get("immovable", []):
        # The script assigned XLocation, read it back, and it had not changed.
        # Silently counting these as applied hid failed repairs behind a
        # success total for an entire session.
        failed.append(
            {
                "footprint": name,
                "error": "designator did not move (XLocation refused the assignment)",
            }
        )
    return res.get("applied", 0), res.get("created", 0)


async def _read_library_geometry(bridge, library_path):
    """Page the whole library's policy geometry. Returns (footprints, path)."""
    base: dict[str, Any] = {}
    if library_path:
        base["library_path"] = library_path
    footprints: list[dict[str, Any]] = []
    resolved: str | None = None
    offset, total = 0, None
    while total is None or offset < total:
        page = await bridge.send_command_async(
            "library.get_library_geometry",
            dict(base, offset=offset, limit=_GEOMETRY_PAGE),
            timeout=_GEOMETRY_TIMEOUT,
        )
        if not isinstance(page, dict):
            break
        resolved = resolved or page.get("library_path")
        total = page.get("total") or 0
        batch = page.get("footprints") or []
        footprints.extend(batch)
        if not batch:  # never spin if the script reports a short page
            break
        offset += len(batch)
    return footprints, (resolved or library_path)


def _snap(value: int) -> int:
    """Round a mil coordinate to the schematic 100-mil grid.

    Banker's-style: nearest-50 rounds away from zero. The placement
    pipelines all snap downward (// 100 * 100), but the symbol author
    tools accept user-supplied coords that may be off by a few mils
    (e.g., a hand-typed 503) -- rounding is more forgiving than
    truncating in that case.
    """
    if value >= 0:
        return ((value + _SCHEMATIC_GRID_MILS // 2) // _SCHEMATIC_GRID_MILS) * _SCHEMATIC_GRID_MILS
    return -(((-value + _SCHEMATIC_GRID_MILS // 2) // _SCHEMATIC_GRID_MILS) * _SCHEMATIC_GRID_MILS)


def _snap_grid(value: int, grid: int) -> int:
    """Round a mil coordinate to an arbitrary grid (<=1 disables snapping).

    For glyph primitives (lines / arcs / polygons), which -- unlike pins
    and rectangle corners (discipline rule 15) -- do NOT need the 100-mil
    grid, so finer detail (cap plates, diode triangles, resistor zigzags)
    can be drawn.
    """
    value = int(value)
    if grid <= 1:
        return value
    if value >= 0:
        return ((value + grid // 2) // grid) * grid
    return -(((-value + grid // 2) // grid) * grid)


#: Only two sequences actually delimit the batch payload, confirmed
#: against the Pascal parser (Main.pas GetBatchField):
#:   Pos(';', ...)  -> fields split on the FIRST ";"
#:   Pos('=', ...)  -> key/value split on the FIRST "=", so a value may
#:                     contain further "=" safely
#: and ops are separated by "~~". A single "~" is NOT a delimiter, and
#: must survive: it is standard overbar notation in pin names (~RESET).
_MULTI_TILDE = re.compile(r"~{2,}")


def _payload_safe(value: object) -> str:
    """Delegates to the shared sanitiser; see bridge/payload.py.

    Kept as a module-local name because a lot of call sites use it,
    but the RULES live in one place now: generic.py had a near-copy
    that collapsed tildes differently, so identical input produced
    different output depending on which tool sent it.
    """
    return payload_safe(value)


#: What ``lib_set_pad_properties`` passes on when it names its pad by
#: id: the id, its position guard and every field the id writer takes.
_PAD_CALL_FIELDS = (
    "footprint_name",
    "library_path",
    "units",
    "id",
    "x_mm",
    "y_mm",
    "x_size",
    "y_size",
    "bottom_x_size",
    "bottom_y_size",
    "shape",
    "corner_radius_pct",
    "stack_mode",
    "rotation",
    "hole_type",
    "hole_size",
    "hole_width",
    "hole_rotation",
    "plated",
    "paste_expansion",
    "paste_manual",
    "mask_expansion",
    "mask_bottom_expansion",
    "mask_separate",
    "mask_manual",
    "mask_from_hole_edge",
    "paste_top_enabled",
    "x",
    "y",
    "new_name",
    "clear_name",
)


def _units_refusal(units: str) -> dict[str, Any] | None:
    """The reply for a unit the authoring tools do not take, or None."""
    if normalise_units(units) is None:
        return {"error": f"units must be 'mil' or 'mm', not {units!r}"}
    return None


def _with_units(params: dict[str, Any], units: str) -> dict[str, Any]:
    """Name millimetres on the wire; mils, the default, are left implicit
    so a call that never mentions units sends what it always sent."""
    if normalise_units(units) == "mm":
        params["units"] = "mm"
    return params


def corner_pct_from_radius(radius: float, x_size: float, y_size: float) -> int:
    """Altium's roundrect percentage for an absolute corner radius.

    Altium has no setter for the absolute radius: it stores a percentage
    (0..100) of half the pad's shortest side, so a pad resized later keeps
    the percentage and its radius changes with it."""
    half = min(float(x_size), float(y_size)) / 2.0
    if half <= 0:
        return 0
    return max(0, min(100, round(100.0 * float(radius) / half)))


def _pad_corner_pct(p: dict[str, Any], units: str) -> int:
    """A pad dict's corner percentage; corner_radius_length wins when given."""
    if p.get("corner_radius_length") is not None:
        return corner_pct_from_radius(
            p["corner_radius_length"],
            p.get("x_size", length_in(units, 60)),
            p.get("y_size", length_in(units, 60)),
        )
    return round(p.get("corner_radius", 25))


def _grouped_designators(items: list[dict[str, Any]]) -> list[str]:
    """Designators that name several pins or pads at once ("A4,A6,B1").

    Written as one pin or pad they make one object that matches none of
    its pins on the other side.
    """
    out = []
    for item in items:
        des = str(item.get("designator", "")).strip()
        if des and any(ch in des for ch in ",;\t\n\r"):
            out.append(des)
    return out


#: The symbol lib_create_symbol made last, while it is the current one: pins
#: added to it are a symbol built pin by pin, and are checked against the
#: datasheet pin table as lib_create_ic_symbol checks its pins.
_NEW_SYMBOL: list[str] = []

#: Footprints made empty by lib_create_footprint in this server, lower
#: case, until their lands are checked; and the last one made, which is
#: the current footprint a pad call without a name writes into.
_NEW_FOOTPRINTS: set[str] = set()
_LAST_NEW: list[str] = []


def _unchecked_lands(footprint_name: str, count: int, compared: str) -> dict[str, Any] | None:
    """Refuses lands placed one by one into a new, empty footprint unless
    they were compared with the datasheet figure: a footprint drawn pad by
    pad passes none of the checks the package route makes."""
    from ...design.landpattern.compare_figure import ISSUED
    from ...preferences import check_on

    name = (footprint_name or (_LAST_NEW[-1] if _LAST_NEW else "")).lower()
    if name not in _NEW_FOOTPRINTS or not check_on("footprint_drawing"):
        return None
    if compared and ISSUED.get(compared, 0) >= count:
        _NEW_FOOTPRINTS.discard(name)
        return None
    return {
        "ok": False,
        "added": 0,
        "check": "footprint_drawing",
        "if_the_user_insists": if_the_user_insists("footprint_drawing"),
        "reason": (
            f"{footprint_name or name} is a new footprint without lands: build "
            "them with lib_create_footprint_from_package, which checks them "
            "against the datasheet, or give compared, the id "
            "footprint_compare_drawing returned for these lands"
            + (" (that id is not one it returned, or covers fewer lands)" if compared else "")
            + ". If the comparison cannot run, stop and report why; do not "
            "build the lands another way."
        ),
    }


async def _footprint_pads(
    bridge, footprint_name: str, near: str = "", docs: Any = None
) -> tuple[list[dict[str, Any]] | None, str]:
    """The pads of ``footprint_name`` from the first open .PcbLib that
    holds it, and that library; ``(None, "")`` when none does. Libraries
    in the folder of ``near`` (the symbol's SchLib) are tried first, so
    other open libraries are only read when the footprint is not there.
    ``docs`` is the open-document list when the caller has read it."""
    from ...bridge.exceptions import AltiumError

    if docs is None:
        try:
            docs = await bridge.send_command_async("application.get_open_documents", {})
        except AltiumError:
            return None, ""
    docs = docs if isinstance(docs, list) else (docs or {}).get("documents") or []
    folder = os.path.dirname(near).lower() if near else ""
    libs = sorted(
        {
            str(d.get("file_path") or "")
            for d in docs
            if isinstance(d, dict) and str(d.get("file_path") or "").lower().endswith(".pcblib")
        },
        key=lambda f: (os.path.dirname(f).lower() != folder, f.lower()),
    )
    for lib in libs:
        try:
            got = await bridge.send_command_async(
                "library.get_pad_geometry", {"footprint_name": footprint_name, "library_path": lib}
            )
        except AltiumError:
            continue
        if (
            isinstance(got, dict)
            and isinstance(got.get("pads"), list)
            and (str(got.get("name") or footprint_name).lower() == footprint_name.lower())
        ):
            return got["pads"], lib
    return None, ""


async def _link_footprint(
    component_name: str, footprint_name: str, replace: bool, pads_of: dict[str, tuple] | None = None
) -> dict[str, Any]:
    """lib_link_footprint for one symbol. ``pads_of`` holds footprints'
    pads already read (``_footprint_pads`` answers by name), so a list of
    links reads each footprint once instead of a trip to its PcbLib per
    link."""
    from ...preferences import check_on, check_skipped

    bridge = get_bridge()
    checking = check_on("pins_pads")
    parity = None
    if checking:
        if pads_of is not None and footprint_name in pads_of:
            pads, where = pads_of[footprint_name]
        else:
            # Pads first: reading them brings their PcbLib forward, so the
            # SchLib in front is put back afterwards.
            schlib = await _front_schlib(bridge)
            pads, where = await _footprint_pads(bridge, footprint_name, schlib)
            if schlib:
                await _focus_document(bridge, schlib)
        if pads is None:
            return {
                "success": False,
                "check": "pins_pads",
                "if_the_user_insists": if_the_user_insists("pins_pads"),
                "reason": (
                    f"no open .PcbLib holds {footprint_name!r}, so its pads "
                    "cannot be compared with the symbol's pins: open the "
                    "library that holds it and link again"
                ),
            }
        await _bring_schlib_forward(bridge)
        pins = await bridge.send_command_async(
            "library.get_pin_list",
            {"component_name": component_name} if str(component_name).strip() else {},
        )
        from ...design.pin_pad_parity import parity_reason, pin_pad_parity

        parity = pin_pad_parity(
            (pins or {}).get("pins") or [] if isinstance(pins, dict) else [], pads
        )
        parity["footprint_library"] = where
        if not parity["ok"]:
            return {
                "success": False,
                "check": "pins_pads",
                "if_the_user_insists": if_the_user_insists("pins_pads"),
                "pin_pad_parity": parity,
                "reason": parity_reason(parity, footprint_name),
            }
    await _bring_schlib_forward(bridge)
    result = await bridge.send_command_async(
        "library.link_footprint",
        {
            "component_name": component_name,
            "footprint_name": footprint_name,
            # footprint_library is deliberately NOT sent: nothing on
            # the Pascal side reads it, and the only place it could
            # go is the datafile link location, which wedges AD26.
            "replace": "true" if replace else "false",
        },
    )
    if component_name and isinstance(result, dict) and result.get("success"):
        from ...bridge.exceptions import AltiumError

        try:
            details = await bridge.send_command_async(
                "library.get_component_details", {"component_name": component_name}
            )
        except AltiumError:
            details = None
        models = (details or {}).get("models") if isinstance(details, dict) else None
        if isinstance(models, list):
            result = {
                **result,
                "footprints": [
                    m.get("model_name")
                    for m in models
                    if isinstance(m, dict) and str(m.get("model_type", "")).upper() == "PCBLIB"
                ],
            }
    if isinstance(result, dict):
        if parity is not None:
            result = {**result, "pin_pad_parity": parity}
        elif not checking:
            result = {**result, "unchecked": check_skipped("pins_pads")}
    return result


async def _front_schlib(bridge) -> str:
    """The .SchLib in front, or '' when something else is."""
    from ...bridge.exceptions import AltiumError

    try:
        front = await bridge.send_command_async("application.get_active_document", {}) or {}
    except AltiumError:
        front = {}
    schlib = str(front.get("file_path") or "") if isinstance(front, dict) else ""
    return schlib if schlib.lower().endswith(".schlib") else ""


async def _links_together(items: list, shared: dict) -> dict[str, Any] | None:
    """lib_link_footprint for a list: every footprint's pads read in one
    visit to the PcbLibs, then the links one after another in order."""
    from ...preferences import check_on

    calls = [{**shared, **i} for i in items if isinstance(i, dict)]
    if len(calls) != len(items) or any(
        not str(c.get("footprint_name") or "").strip() for c in calls
    ):
        return None
    bridge = get_bridge()
    pads_of: dict[str, tuple] = {}
    if check_on("pins_pads"):
        from ...bridge.exceptions import AltiumError

        schlib = await _front_schlib(bridge)
        try:
            docs = await bridge.send_command_async("application.get_open_documents", {})
        except AltiumError:
            return None
        for name in dict.fromkeys(str(c["footprint_name"]) for c in calls):
            pads_of[name] = await _footprint_pads(bridge, name, schlib, docs)
        if schlib:
            await _focus_document(bridge, schlib)
    out = []
    for c in calls:
        try:
            out.append(
                await _link_footprint(
                    str(c.get("component_name") or ""),
                    str(c["footprint_name"]),
                    bool(c.get("replace", True)),
                    pads_of,
                )
            )
        except Exception as exc:  # noqa: BLE001 - reported per item
            out.append({"success": False, "error": str(exc) or type(exc).__name__})
    failed = sum(1 for r in out if not (isinstance(r, dict) and r.get("success")))
    return {
        "bulk": True,
        "count": len(out),
        "succeeded": len(out) - failed,
        "failed": failed,
        "items": out,
    }


def _lands_skipped(footprint_name: str) -> dict[str, str] | None:
    """The note a result carries when lands go into a new footprint with
    the drawing check switched off on the Config tab."""
    from ...preferences import check_on, check_skipped

    name = (footprint_name or (_LAST_NEW[-1] if _LAST_NEW else "")).lower()
    if name in _NEW_FOOTPRINTS and not check_on("footprint_drawing"):
        return check_skipped("footprint_drawing")
    return None


def _pads_payload(pads: list[dict[str, Any]], units: str = "mil") -> tuple[str, int]:
    """Build the ``pads`` batch payload, and count what was dropped.

    Sibling of :func:`_pins_payload`, extracted for the same reason: the
    exact string Pascal parses can be produced without a bridge, so the
    cross-validation suite runs it through the real ``GetBatchField``
    compiled by FPC. Land patterns are where a payload mistake becomes a
    board that cannot be assembled, so this is the payload most worth
    checking against the real parser rather than a reading of it.

    Returns ``(payload, skipped_invalid)``. A pad with a blank
    designator is dropped, as a designator left out by mistake, and
    counted so the loss is reported instead of silently absorbed; an
    unplated hole, or a pad marked ``unnumbered`` (a fiducial), keeps it
    blank.
    """
    op_strs: list[str] = []
    skipped_invalid = 0
    for p in pads:
        # Free-text fields are neutralised for the same reason as pins: a
        # designator or layer carrying ";", "=" or "~~" reshapes the
        # payload and lands the pad somewhere else.
        desig = _payload_safe(str(p.get("designator", "")).strip())
        # A non-plated mounting hole carries no designator in a land pattern.
        if (
            not desig
            and not p.get("unnumbered")
            and not (p.get("hole_size") and _unplated(p.get("plated")))
        ):
            skipped_invalid += 1
            continue
        fields = [
            f"designator={desig}",
            # Lengths unrounded, in ``units``: round() here quantised every
            # millimetre land pattern to whole mils before it left Python.
            f"x={format_length(p.get('x', 0))}",
            f"y={format_length(p.get('y', 0))}",
            f"x_size={format_length(p.get('x_size', length_in(units, 60)))}",
            f"y_size={format_length(p.get('y_size', length_in(units, 60)))}",
            f"hole_size={format_length(p.get('hole_size', 0))}",
            f"shape={_payload_safe(p.get('shape', 'rectangular'))}",
            f"corner_radius={_pad_corner_pct(p, units)}",
            f"rotation={_payload_safe(p.get('rotation', 0))}",
            f"layer={_payload_safe(p.get('layer', 'TopLayer'))}",
        ]
        # Optional, and only sent when the pad carries them, so every
        # payload without them is byte-identical to what it always was.
        for key in _OPTIONAL_PAD_LENGTHS:
            if p.get(key) is not None:
                fields.append(f"{key}={format_length(p[key])}")
        turn = _slot_rotation(p, units)
        if turn is not None:
            fields.append(f"hole_rotation={format_length(turn)}")
        if p.get("plated") is not None:
            fields.append(f"plated={'false' if _unplated(p['plated']) else 'true'}")
        op_strs.append(";".join(fields))
    return "~~".join(op_strs), skipped_invalid


def _unplated(plated: Any) -> bool:
    if plated is None:
        return False
    if isinstance(plated, str):
        return plated.strip().lower() in ("false", "0", "no")
    return not plated


def _slot_rotation(p: dict[str, Any], units: str) -> float | None:
    """The slot's turn from the pad's X axis, or None for no slot.

    Altium runs a slot along the pad's X. A slot given without
    ``hole_rotation`` runs along the pad's longer side, so a pad taller
    than it is wide has its slot turned 90 degrees. A USB-C receptacle's
    shell pads (1.1 x 1.9 mm with a 1.4 mm slot, 1.1 x 1.6 mm with a
    1.1 mm one) came out with their slots across the pads.
    """
    try:
        hole = float(p.get("hole_size") or 0)
        slot = float(p.get("hole_length") or 0)
    except (TypeError, ValueError):
        return None
    if not (hole > 0 and slot > hole):
        return None
    if p.get("hole_rotation") is not None:
        return float(p["hole_rotation"])
    xs = float(p.get("x_size", length_in(units, 60)))
    ys = float(p.get("y_size", length_in(units, 60)))
    return 90.0 if ys > xs else 0.0


def _tracks_payload(
    tracks: list[dict[str, Any]], units: str = "mil", problems: list[str] | None = None
) -> tuple[str, int]:
    """The ``tracks`` batch payload, and how many entries were dropped.

    Shared by lib_add_footprint_tracks and the package footprint tool so
    the two cannot format a track differently. A track missing an
    endpoint is dropped and counted. A track whose keepout cannot be
    meant (see _keepout_restrictions) is dropped, counted, and its
    reason added to ``problems`` when a list is given.
    """
    op_strs: list[str] = []
    skipped_invalid = 0
    for i, t in enumerate(tracks):
        if not all(k in t for k in ("x1", "y1", "x2", "y2")):
            skipped_invalid += 1
            continue
        keep = _keepout_op(t)
        if keep.startswith("!"):
            skipped_invalid += 1
            if problems is not None:
                problems.append(f"track {i}: {keep[1:]}")
            continue
        fields = [
            f"x1={format_length(t.get('x1', 0))}",
            f"y1={format_length(t.get('y1', 0))}",
            f"x2={format_length(t.get('x2', 0))}",
            f"y2={format_length(t.get('y2', 0))}",
            f"width={format_length(t.get('width', length_in(units, 10)))}",
            f"layer={_payload_safe(t.get('layer', 'TopOverlay'))}",
        ]
        op_strs.append(";".join(fields) + keep)
    return "~~".join(op_strs), skipped_invalid


def _pad_geometry_problem(reply: Any) -> str:
    """Why a library.get_pad_geometry reply is not a footprint, or ''.

    A footprint with no pads reads as an empty list and is a real
    answer; a refusal or a reply with no list at all is not.
    """
    if not isinstance(reply, dict):
        return f"the read returned {type(reply).__name__}, not a footprint"
    if reply.get("success") is False or (
        reply.get("error") and not isinstance(reply.get("pads"), list)
    ):
        err = reply.get("error")
        if isinstance(err, dict):
            err = err.get("message") or err.get("code")
        return f"the read was refused: {err or 'no reason given'}"
    if not isinstance(reply.get("pads"), list):
        return "the read carried no pad list"
    return ""


def _unread_footprint(name: str, reason: str, code: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "reason": (
            f"could not read footprint {name!r}: {reason}. Nothing "
            "was audited; check the name with lib_get_footprints"
        ),
        "findings": [],
    }
    if code:
        out["error_code"] = code
    return out


#: Pad fields the batch handler writes only when present, all lengths in
#: the call's units: a slot length (above hole_size it makes a slotted
#: hole), and manual paste and solder mask expansions.
_OPTIONAL_PAD_LENGTHS = ("hole_length", "paste_expansion", "mask_expansion")


def _outline_fields(pts: Any) -> tuple[str, str]:
    """``points=...`` and, with arc edges, ``;arcs=...`` for one outline of
    ``[x, y]`` / ``[x, y, sweep]`` points, as the bridge reads a region;
    or ``("", problem)``. A closing point equal to the first is dropped."""
    try:
        verts = [(float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0) for p in pts]
    except (TypeError, ValueError, IndexError, KeyError):
        return "", "points must be [x, y] or [x, y, sweep] numbers"
    if len(verts) > 3 and verts[0][:2] == verts[-1][:2]:
        verts = verts[:-1]
    if len(verts) < 3:
        return "", "needs at least three points"
    arcs: list[str] = []
    for k, (x, y, sweep) in enumerate(verts):
        if not sweep:
            continue
        nx, ny, _ = verts[(k + 1) % len(verts)]
        arc = _edge_arc(x, y, nx, ny, sweep)
        if isinstance(arc, str):
            return "", f"point {k}: {arc}"
        cx, cy, r, a1, a2 = arc
        arcs.append(
            f"{k + 1},{format_length(cx)},{format_length(cy)},"
            f"{format_length(r)},{_angle_text(a1)},{_angle_text(a2)}"
        )
    fields = "points=" + "/".join(f"{format_length(x)},{format_length(y)}" for x, y, _ in verts)
    if arcs:
        fields += ";arcs=" + "/".join(arcs)
    return fields, ""


def _outline_polygon(pts: list) -> list[tuple[float, float]]:
    """The outline as a polygon: arc edges ([x, y, sweep]) walked in
    short steps, so a point can be tested against the copper they bound."""
    verts = [(float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0) for p in pts]
    if len(verts) > 3 and verts[0][:2] == verts[-1][:2]:
        verts = verts[:-1]
    poly: list[tuple[float, float]] = []
    for k, (x, y, sweep) in enumerate(verts):
        poly.append((x, y))
        if not sweep:
            continue
        nx, ny, _ = verts[(k + 1) % len(verts)]
        arc = _edge_arc(x, y, nx, ny, sweep)
        if isinstance(arc, str):
            continue
        cx, cy = arc[0], arc[1]
        steps = max(2, int(abs(sweep) // 10))
        for s in range(1, steps):
            a = math.radians(sweep * s / steps)
            dx, dy = x - cx, y - cy
            poly.append(
                (cx + dx * math.cos(a) - dy * math.sin(a), cy + dx * math.sin(a) + dy * math.cos(a))
            )
    return poly


def _inside(poly: list[tuple[float, float]], x: float, y: float) -> bool:
    """Whether (x, y) lies inside the polygon (even-odd rule)."""
    hit = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1], strict=False):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
    return hit


def _edge_distance(poly: list[tuple[float, float]], x: float, y: float) -> float:
    """Distance from (x, y) to the nearest edge of the polygon."""
    best = math.inf
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1], strict=False):
        dx, dy = x2 - x1, y2 - y1
        t = (
            0.0
            if dx == dy == 0
            else max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy)))
        )
        best = min(best, math.hypot(x - x1 - t * dx, y - y1 - t * dy))
    return best


def _depth(poly: list[tuple[float, float]], x: float, y: float) -> float:
    """How deep (x, y) lies in the copper: its distance to the outline,
    negative outside it."""
    d = _edge_distance(poly, x, y)
    return d if _inside(poly, x, y) else -d


def _deepest_point(poly: list[tuple[float, float]]) -> tuple[float, float]:
    """The point of the polygon farthest from its outline (the pole of
    inaccessibility), by a grid search narrowed round the best cell."""
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    best = ((x0 + x1) / 2, (y0 + y1) / 2)
    best_d = _depth(poly, *best)
    for _ in range(12):
        for i in range(25):
            for j in range(25):
                x = x0 + (x1 - x0) * (i + 0.5) / 25
                y = y0 + (y1 - y0) * (j + 0.5) / 25
                d = _depth(poly, x, y)
                if d > best_d:
                    best, best_d = (x, y), d
        wx, wy = (x1 - x0) / 5, (y1 - y0) / 5
        x0, x1, y0, y1 = best[0] - wx, best[0] + wx, best[1] - wy, best[1] + wy
    return best


def _area_centroid(poly: list[tuple[float, float]]) -> tuple[float, float] | None:
    area = cx = cy = 0.0
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1], strict=False):
        cross = x1 * y2 - x2 * y1
        area += cross
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    if abs(area) < 1e-12:
        return None
    return cx / (3 * area), cy / (3 * area)


def _custom_anchor(poly: list[tuple[float, float]]) -> tuple[float, float]:
    """Where a custom pad's anchor goes when none is given: inside the
    copper, since a track is routed to it. The middle of the outline's
    box when it is well inside, else the area centroid when that is,
    else the point deepest in the copper: a U, C or L has its box middle
    in the notch."""
    deepest = _deepest_point(poly)
    enough = 0.5 * _depth(poly, *deepest)
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    for point in (((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2), _area_centroid(poly)):
        if point is not None and _depth(poly, *point) >= enough:
            return point
    return deepest


def round_outline(
    pts: Any, corner_radius: float = 0.0, inside_radius: float = 0.0
) -> tuple[list, str]:
    """An outline of plain corners with every convex corner rounded to
    ``corner_radius`` and every concave one to ``inside_radius``.

    A corner becomes the two points where the fillet meets its edges, the
    first carrying the fillet's sweep: the turn at that corner, positive
    for a left turn. Convex and concave are judged against the outline's
    own direction, either way round. Returns ``(points, problem)``; an
    edge too short for the fillets at its two ends is refused, naming the
    edge and the largest radii of each kind that fit there.
    """
    try:
        verts = [(float(p[0]), float(p[1])) for p in pts]
        if any(len(p) > 2 and float(p[2]) for p in pts):
            return [], "corner rounding takes an outline of plain corners, no sweeps"
    except (TypeError, ValueError, IndexError, KeyError):
        return [], "points must be [x, y] numbers"
    if len(verts) > 3 and verts[0] == verts[-1]:
        verts = verts[:-1]
    n = len(verts)
    if n < 3:
        return [], "needs at least three points"
    if corner_radius < 0 or inside_radius < 0:
        return [], "corner_radius and inside_radius are 0 or more"
    area = sum(
        x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(verts, verts[1:] + verts[:1], strict=False)
    )
    if abs(area) < 1e-12:
        return [], "the outline encloses no area"
    corners = []  # per vertex: (tangent distance, sweep, kind, radius)
    for k, (x, y) in enumerate(verts):
        px, py = verts[k - 1]
        nx, ny = verts[(k + 1) % n]
        ax, ay, bx, by = px - x, py - y, nx - x, ny - y
        la, lb = math.hypot(ax, ay), math.hypot(bx, by)
        if la == 0 or lb == 0:
            return [], f"point {k} repeats its neighbour"
        cross = (x - px) * (ny - y) - (y - py) * (nx - x)
        cos_t = max(-1.0, min(1.0, (ax * bx + ay * by) / (la * lb)))
        theta = math.acos(cos_t)  # angle inside the corner
        convex = cross * area > 0
        r = corner_radius if convex else inside_radius
        if abs(cross) < 1e-12 or r == 0:
            corners.append((0.0, 0.0, "convex" if convex else "concave", r))
            continue
        turn = 180.0 - math.degrees(theta)
        corners.append(
            (
                r / math.tan(theta / 2),
                math.copysign(turn, cross),
                "convex" if convex else "concave",
                r,
            )
        )
    for k in range(n):
        x1, y1 = verts[k]
        x2, y2 = verts[(k + 1) % n]
        length = math.hypot(x2 - x1, y2 - y1)
        need = corners[k][0] + corners[(k + 1) % n][0]
        if need > length + 1e-9:
            f = length / need
            kinds = {corners[k][2], corners[(k + 1) % n][2]}
            parts = []
            if "convex" in kinds and corner_radius:
                parts.append(f"corner_radius {format_length(corner_radius * f)}")
            if "concave" in kinds and inside_radius:
                parts.append(f"inside_radius {format_length(inside_radius * f)}")
            fit = " and ".join(parts)
            return [], (
                f"edge {k} (point {k} to point {(k + 1) % n}) is "
                f"{format_length(length)} long, too short for the fillets "
                f"at its ends; it takes {fit} at most"
            )
    out: list = []
    for k, (x, y) in enumerate(verts):
        t, sweep = corners[k][0], corners[k][1]
        if t == 0:
            out.append([x, y])
            continue
        px, py = verts[k - 1]
        nx, ny = verts[(k + 1) % n]
        la, lb = math.hypot(px - x, py - y), math.hypot(nx - x, ny - y)
        out.append([x + (px - x) / la * t, y + (py - y) / la * t, sweep])
        out.append([x + (nx - x) / lb * t, y + (ny - y) / lb * t])
    return out, ""


def _custom_pads_payload(pads: list[dict[str, Any]], board: bool = False) -> tuple[str, list[str]]:
    """The ``pads`` payload for library.add_footprint_custom_pads, or with
    ``board`` for pcb.place_custom_pads: each pad's designator, layer,
    anchor x, y (default: inside the copper, see _custom_anchor) and
    outline, and on a board its net. A footprint pad needs a designator; a
    board pad may have none. Returns ``(payload, problems)``."""
    ops: list[str] = []
    problems: list[str] = []
    for i, pad in enumerate(pads):
        if not isinstance(pad, dict):
            problems.append(f"custom pad {i} is not an object")
            continue
        given_name = str(pad.get("designator") or pad.get("name") or "").strip()
        if not given_name and not board:
            problems.append(f"custom pad {i} has no designator")
            continue
        name = given_name or str(i)
        outline = pad.get("outline")
        if pad.get("corner_radius_length") or pad.get("inside_radius"):
            try:
                radii = (
                    float(pad.get("corner_radius_length") or 0),
                    float(pad.get("inside_radius") or 0),
                )
            except (TypeError, ValueError):
                problems.append(
                    f"custom pad {name}: corner_radius_length and inside_radius are numbers"
                )
                continue
            outline, problem = round_outline(outline, *radii)
            if problem:
                problems.append(f"custom pad {name}: {problem}")
                continue
        fields, problem = _outline_fields(outline)
        if problem:
            problems.append(f"custom pad {name}: outline {problem}")
            continue
        poly = _outline_polygon(outline)
        try:
            given = pad.get("x") is not None or pad.get("y") is not None
            if given:
                x, y = float(pad["x"]), float(pad["y"])
            else:
                x, y = _custom_anchor(poly)
        except (TypeError, ValueError, KeyError):
            problems.append(f"custom pad {name}: x and y are numbers, both given")
            continue
        if given and not _inside(poly, x, y):
            problems.append(
                f"custom pad {name}: the anchor ({format_length(x)}, "
                f"{format_length(y)}) is outside the outline; a track "
                "is routed to it, so it goes inside the copper (leave "
                "x and y out to have it put there)"
            )
            continue
        hole = ""
        if pad.get("hole_size"):
            try:
                size = float(pad["hole_size"])
            except (TypeError, ValueError):
                problems.append(f"custom pad {name}: hole_size is a number")
                continue
            if size <= 0 or _depth(poly, x, y) < size / 2:
                problems.append(
                    f"custom pad {name}: the hole ({format_length(size)} "
                    "across at the anchor) does not lie inside the copper"
                )
                continue
            hole = f";hole_size={format_length(size)}"
        layer = str(pad.get("layer") or "TopLayer").strip()
        net = ""
        if board and str(pad.get("net") or "").strip():
            net = f";net={_payload_safe(str(pad['net']).strip())}"
        ops.append(
            f"designator={_payload_safe(given_name)};layer={_payload_safe(layer)};"
            f"x={format_length(x)};y={format_length(y)}{hole}{net};{fields}"
        )
    return "~~".join(ops), problems


def _regions_payload(regions: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """The ``regions`` batch payload for library.add_footprint_regions.

    Each region is ``{"layer": ..., "points": [[x, y], ...]}``; points go
    out as ``x,y`` pairs joined by ``/``, unrounded. A point given as
    ``[x, y, sweep]`` makes the edge from it to the next point a true arc
    of ``sweep`` degrees, counterclockwise when positive; those edges go
    out in an ``arcs`` field as ``index,cx,cy,radius,angle1,angle2``, the
    index 1-based and the angles Altium's, which always run
    counterclockwise from angle1 to angle2. Returns ``(payload,
    problems)``: a region with no layer, fewer than three numeric points
    or an arc that cannot be drawn is named in ``problems`` and left out,
    never sent with a guessed layer or a point read as zero.
    """
    ops: list[str] = []
    problems: list[str] = []
    for i, region in enumerate(regions or []):
        if not isinstance(region, dict):
            problems.append(f"region {i} is not an object")
            continue
        layer = str(region.get("layer") or "").strip()
        if not layer:
            problems.append(f"region {i} has no layer")
            continue
        fields, problem = _outline_fields(region.get("points"))
        if problem:
            problems.append(f"region {i} {problem}")
            continue
        op = f"layer={_payload_safe(layer)};{fields}"
        keep = _keepout_op(region)
        if keep.startswith("!"):
            problems.append(f"region {i}: {keep[1:]}")
            continue
        ops.append(op + keep)
    return "~~".join(ops), problems


#: What a keepout track, arc, fill or region can keep out, in the words the
#: lib_add_footprint_* tools take and lib_get_footprint_primitives reports:
#: Altium's Keepout Restrictions (Copper, Track, Via, SMD Pad, TH Pad).
KEEPOUT_RESTRICTIONS = ("copper", "track", "via", "smd_pad", "th_pad")


def _keepout_restrictions(item: dict[str, Any]) -> list[str] | str:
    """An item's keepout restrictions to send, ``[]`` for a plain one.

    For a track, arc, fill or region. ``keepout`` true makes it a
    keepout; ``keepout_for`` lists what
    it keeps out, all five restrictions when it is left out. Restrictions
    without ``keepout`` true, an unknown or empty restriction list, or a
    ``keepout`` that is not a boolean are refused with the reason, never
    sent as a plain region.
    """
    keep = item.get("keepout", False)
    wanted = item.get("keepout_for")
    if not isinstance(keep, bool):
        return "keepout must be true or false"
    if not keep:
        if wanted:
            return "keepout_for needs keepout true"
        return []
    if wanted is None:
        return list(KEEPOUT_RESTRICTIONS)
    if isinstance(wanted, str) or not isinstance(wanted, (list, tuple)):
        return "keepout_for must be a list"
    words = [str(w).strip().lower() for w in wanted]
    unknown = [w for w in words if w not in KEEPOUT_RESTRICTIONS]
    if unknown or not words:
        return "keepout_for must name one or more of " + ", ".join(KEEPOUT_RESTRICTIONS)
    # Altium's order, each once.
    return [w for w in KEEPOUT_RESTRICTIONS if w in words]


def _keepout_op(item: dict[str, Any]) -> str:
    """The batch fields that make ``item`` a keepout: ``""`` for a plain
    item, ``";keepout=1;keepout_for=..."`` for a keepout, or the reason
    it is refused prefixed with ``"!"``."""
    keep = _keepout_restrictions(item)
    if isinstance(keep, str):
        return "!" + keep
    return f";keepout=1;keepout_for={','.join(keep)}" if keep else ""


def _edge_arc(
    x1: float, y1: float, x2: float, y2: float, sweep: float
) -> tuple[float, float, float, float, float] | str:
    """The circle of an edge drawn as an arc from (x1, y1) to (x2, y2)
    that sweeps ``sweep`` degrees, counterclockwise when positive.

    Returns ``(cx, cy, radius, angle1, angle2)`` with the angles in
    Altium's sense, counterclockwise from angle1 to angle2 and each in
    [0, 360), so a clockwise edge has its start at angle2. Returns the
    reason as a string when there is no such arc.
    """
    if not math.isfinite(sweep) or abs(sweep) >= 360:
        return f"sweep {sweep:g} must be between -360 and 360 degrees"
    dx, dy = x2 - x1, y2 - y1
    chord = math.hypot(dx, dy)
    if chord == 0:
        return "an arc needs its end point apart from its start"
    half = math.radians(abs(sweep)) / 2
    radius = chord / (2 * math.sin(half))
    # The centre sits on the chord's perpendicular bisector, on the left
    # of the travel for a counterclockwise arc under 180 degrees and on
    # the right past it; cos(half) changes sign at 180 and does both.
    offset = radius * math.cos(half) * (1 if sweep > 0 else -1)
    cx = (x1 + x2) / 2 - dy / chord * offset
    cy = (y1 + y2) / 2 + dx / chord * offset
    start = math.degrees(math.atan2(y1 - cy, x1 - cx)) % 360
    end = math.degrees(math.atan2(y2 - cy, x2 - cx)) % 360
    if sweep > 0:
        return cx, cy, radius, start, end
    return cx, cy, radius, end, start


def _mils(value: Any) -> str:
    """A length in mils for the wire: whole numbers as integers, the rest
    to 1e-4 mil, which is one Altium internal unit."""
    v = float(value)
    if v.is_integer():
        return str(int(v))
    return f"{v:.4f}".rstrip("0").rstrip(".")


def _angle_text(deg: float) -> str:
    """An angle for the wire: ten decimals, trailing zeros dropped, and a
    value that rounds to 360 sent as 0."""
    text = f"{round(deg, 10) % 360:.10f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def _fills_payload(fills: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """The ``fills`` batch payload for library.add_footprint_fills.

    Each fill is ``{"layer": ..., "x1": .., "y1": .., "x2": .., "y2": ..}``
    with an optional ``rotation`` in degrees, corners unrounded. Returns
    ``(payload, problems)``: a fill with no layer, a corner that is not a
    number, or no area is named in ``problems`` and left out, never sent
    with a guessed layer or a corner read as zero.
    """
    ops: list[str] = []
    problems: list[str] = []
    for i, fill in enumerate(fills or []):
        if not isinstance(fill, dict):
            problems.append(f"fill {i} is not an object")
            continue
        layer = str(fill.get("layer") or "").strip()
        if not layer:
            problems.append(f"fill {i} has no layer")
            continue
        try:
            x1, y1, x2, y2 = (float(fill[k]) for k in ("x1", "y1", "x2", "y2"))
            rotation = float(fill.get("rotation") or 0)
        except (TypeError, ValueError, KeyError):
            problems.append(f"fill {i} needs numeric x1, y1, x2, y2")
            continue
        if x1 == x2 or y1 == y2:
            problems.append(f"fill {i} has no area")
            continue
        op = (
            f"layer={_payload_safe(layer)};x1={format_length(x1)};"
            f"y1={format_length(y1)};x2={format_length(x2)};"
            f"y2={format_length(y2)}"
        )
        if rotation:
            op += f";rotation={format_length(rotation)}"
        keep = _keepout_op(fill)
        if keep.startswith("!"):
            problems.append(f"fill {i}: {keep[1:]}")
            continue
        ops.append(op + keep)
    return "~~".join(ops), problems


# Optional solder mask fields a via may be created with.
_VIA_MASK_FLAGS = ("tenting_top", "tenting_bottom", "mask_from_hole_edge", "mask_separate")
_VIA_MASK_LENGTHS = ("mask_expansion", "mask_bottom_expansion")


def _via_mask_fields(via: dict[str, Any]) -> str | None:
    """The ``;key=value`` tail of a via's optional mask fields and its
    IPC-4761 ``structure_type`` (sent as its number), or None when one of
    them is not what it may hold (a flag must be a bool, an expansion a
    number, the type 0 to 12 or a type name)."""
    tail = ""
    for key in _VIA_MASK_FLAGS:
        if key in via:
            if not isinstance(via[key], bool):
                return None
            tail += f";{key}={'true' if via[key] else 'false'}"
    for key in _VIA_MASK_LENGTHS:
        if key in via:
            try:
                tail += f";{key}={format_length(float(via[key]))}"
            except (TypeError, ValueError):
                return None
    if "structure_type" in via:
        try:
            tail += f";structure_type={via_structure_number(via['structure_type'])}"
        except ValueError:
            return None
    return tail


def _vias_payload(
    vias: list[dict[str, Any]], size: float, hole_size: float
) -> tuple[str, list[str]]:
    """The ``vias`` batch payload for library.add_footprint_vias.

    Each via is ``{"x": .., "y": ..}`` with an optional ``size`` and
    ``hole_size`` (the call's defaults otherwise) and the optional mask
    fields of _via_mask_fields. A via that is not numeric, whose hole is
    not inside its diameter, or with a bad mask field is named in the
    problems and left out.
    """
    ops: list[str] = []
    problems: list[str] = []
    for i, via in enumerate(vias or []):
        if not isinstance(via, dict):
            problems.append(f"via {i} is not an object")
            continue
        try:
            x, y = float(via["x"]), float(via["y"])
            d = float(via.get("size", size))
            h = float(via.get("hole_size", hole_size))
        except (TypeError, ValueError, KeyError):
            problems.append(f"via {i} needs numeric x and y")
            continue
        if not 0 < h < d:
            problems.append(f"via {i} needs 0 < hole_size < size")
            continue
        mask = _via_mask_fields(via)
        if mask is None:
            problems.append(
                f"via {i}: tenting_* / mask_from_hole_edge / "
                "mask_separate take true or false, the "
                "expansions a number, structure_type 0 to 12 "
                "or a type name"
            )
            continue
        ops.append(
            f"x={format_length(x)};y={format_length(y)};"
            f"size={format_length(d)};hole_size={format_length(h)}" + mask
        )
    return "~~".join(ops), problems


def _bodies_payload(bodies: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """The ``bodies`` batch payload for library.add_footprint_bodies.

    Each body is ``{"points": [[x, y], ...], "overall_height": ..}`` with
    optional ``standoff_height``, ``layer``, ``identifier``, ``color``
    (an Altium TColor integer) and ``opacity`` (0 to 1). A body with
    fewer than three numeric points, or heights that do not satisfy
    0 <= standoff < overall, is named in the problems and left out.
    """
    ops: list[str] = []
    problems: list[str] = []
    for i, body in enumerate(bodies or []):
        if not isinstance(body, dict):
            problems.append(f"body {i} is not an object")
            continue
        try:
            pts = [
                (float(p["x"]), float(p["y"]))
                if isinstance(p, dict)
                else (float(p[0]), float(p[1]))
                for p in body.get("points") or []
            ]
            overall = float(body["overall_height"])
            standoff = float(body.get("standoff_height") or 0)
        except (TypeError, ValueError, KeyError, IndexError):
            problems.append(f"body {i} needs numeric points and overall_height")
            continue
        if len(pts) < 3:
            problems.append(f"body {i} needs three or more points")
            continue
        if not 0 <= standoff < overall:
            problems.append(f"body {i} needs 0 <= standoff_height < overall_height")
            continue
        op = (
            "points="
            + "/".join(f"{format_length(x)},{format_length(y)}" for x, y in pts)
            + f";overall_height={format_length(overall)}"
            + f";standoff_height={format_length(standoff)}"
        )
        for key in ("layer", "identifier"):
            if body.get(key):
                op += f";{key}={_payload_safe(str(body[key]))}"
        if body.get("color") is not None:
            op += f";color={int(body['color'])}"
        if body.get("opacity") is not None:
            op += f";opacity={min(max(float(body['opacity']), 0.0), 1.0)}"
        ops.append(op)
    return "~~".join(ops), problems


def _pins_payload(
    pins: list[dict[str, Any]], pins_on_part: int | None = None, grid: int = _SCHEMATIC_GRID_MILS
) -> tuple[str, int]:
    """Build the ``pins`` batch payload, and count what was dropped.

    Extracted so the exact string Pascal will parse can be produced
    without a bridge. The grammar is unforgiving -- operations split on
    "~~", fields on ";", key and value on the FIRST "=" -- and the
    cross-validation suite now runs this output through the real
    ``GetBatchField`` compiled by FPC, which is the only way to know the
    sanitiser and the parser agree rather than merely look like they do.

    Returns ``(payload, skipped_invalid)``. lib_add_footprint_pads drops
    blank designators the same way, so the count is reported, never
    silently absorbed.
    """
    op_strs: list[str] = []
    skipped_invalid = 0
    for p in pins:
        desig = _payload_safe(str(p.get("designator", "")).strip())
        name = _payload_safe(str(p.get("name", "")).strip())
        if not desig:
            skipped_invalid += 1
            continue
        fields = [
            f"designator={desig}",
            f"name={name}",
            f"x={_snap_grid(round(p.get('x', 0)), grid)}",
            f"y={_snap_grid(round(p.get('y', 0)), grid)}",
            f"length={_snap_grid(round(p.get('length', 200)), grid)}",
            f"rotation={round(p.get('rotation', 0))}",
            f"electrical_type={_payload_safe(p.get('electrical_type', 'passive'))}",
            f"hidden={'true' if p.get('hidden') else 'false'}",
        ]
        part_no = p["owner_part_id"] if p.get("owner_part_id") is not None else pins_on_part
        if part_no is not None:
            fields.append("owner_part_id=" + str(int(part_no)))
        # IEEE edge decorations. Omitted entirely when unset, because a
        # fresh pin already carries eNoSymbol and the Pascal only writes
        # the property when the field is present, which keeps every
        # existing caller's payload byte-identical.
        for key in ("symbol_outer_edge", "symbol_inner_edge"):
            value = p.get(key)
            if value not in (None, ""):
                fields.append(f"{key}={_payload_safe(value)}")
        # Label visibility is tri-state on the wire: absent leaves
        # Altium's default alone, so False has to survive as the string
        # "false" rather than being folded into "not set".
        for key in ("show_name", "show_designator"):
            if p.get(key) is not None:
                fields.append(f"{key}={'true' if p[key] else 'false'}")
        op_strs.append(";".join(fields))
    return "~~".join(op_strs), skipped_invalid


def _safe_filename(name: str, fallback: str = "part") -> str:
    """Thin alias for the shared importer helper.

    Kept as a name so existing call sites and their tests do not move;
    the implementation lives in libimport._names so the providers and the
    EasyEDA importer cannot drift apart on which characters are illegal.
    """
    from ...libimport._names import safe_filename

    return safe_filename(name, fallback)


#: Symbols asked for in one pin-list request. An IC runs to hundreds of
#: pins, so a whole library in one reply would grow without bound.
PIN_LIST_CHUNK = 25


async def read_pin_lists(bridge, names: list[str]) -> dict[str, dict]:
    """The pins of several symbols of the library in front, in one request
    per PIN_LIST_CHUNK of them.

    Each name maps to what a single read answers ({"count", "component",
    "pins"}) or to {"success": False, "error": ...}. A name holding the
    list's separator, and every name when Altium's scripts predate the
    list read, is read on its own.
    """
    from ...bridge.exceptions import AltiumError

    async def one(name: str) -> dict:
        try:
            reply = await bridge.send_command_async(
                "library.get_pin_list", {"component_name": name}
            )
        except AltiumError as exc:
            return {"success": False, "error": str(exc)}
        return (
            reply
            if isinstance(reply, dict)
            else {"success": False, "error": f"unexpected reply: {reply!r}"}
        )

    wanted = list(dict.fromkeys(n for n in names if n))
    out: dict[str, dict] = {}
    listed = [n for n in wanted if "|" not in n]
    for start in range(0, len(listed), PIN_LIST_CHUNK):
        chunk = listed[start : start + PIN_LIST_CHUNK]
        if len(chunk) == 1:
            out[chunk[0]] = await one(chunk[0])
            continue
        try:
            reply = await bridge.send_command_async(
                "library.get_pin_list", {"component_names": "|".join(chunk)}
            )
        except AltiumError as exc:
            for n in chunk:
                out[n] = {"success": False, "error": str(exc)}
            continue
        entries = reply.get("components") if isinstance(reply, dict) else None
        if not isinstance(entries, list) or len(entries) != len(chunk):
            for n in chunk:  # scripts without the list read
                out[n] = await one(n)
            continue
        for n, entry in zip(chunk, entries, strict=False):
            if not isinstance(entry, dict) or entry.get("error"):
                err = entry.get("error") if isinstance(entry, dict) else entry
                out[n] = {"success": False, "error": str(err)}
            else:
                out[n] = entry
    for n in wanted:
        if n not in out:
            out[n] = await one(n)
    return out


def _pin_list_reply(result: Any, output_path: str, inline_limit: int) -> Any:
    """A pin-list read as lib_get_pin_list answers it: spilled to a file
    when long, and tagged with the datasheet reminder."""
    if not isinstance(result, dict) or result.get("success") is False:
        return result
    comp = str(result.get("component") or "").strip()
    pins = result.get("pins")
    if isinstance(pins, list) and (output_path or (inline_limit and len(pins) > inline_limit)):
        result = _spill_pin_list(result, pins, comp, output_path)
    explicit = [{"manufacturer": "", "part_number": comp, "designators": ""}] if comp else []
    return tag_response(result, explicit_parts=explicit, context="lib_get_pin_list")


def _spill_pin_list(result, pins, comp, output_path):
    """Write the full pin array to JSON and summarise what is left.

    A pin list that overflows the conversation is not merely awkward: the
    client decides what survives, so the answer becomes environment
    dependent. Writing the whole thing and returning a summary makes the
    outcome the same everywhere, and the file is the more useful artefact
    for the job people actually do with it, which is a field-by-field
    comparison against the datasheet pin table.

    The summary carries the two distributions worth eyeballing: pins per
    part, and electrical type. Both are the checks that catch a symbol
    built from a mis-transcribed table.
    """
    from collections import Counter
    from pathlib import Path

    per_part = Counter()
    per_type = Counter()
    for pin in pins:
        if not isinstance(pin, dict):
            continue
        per_part[str(pin.get("owner_part_id", ""))] += 1
        per_type[str(pin.get("electrical_type", ""))] += 1

    if output_path:
        target = Path(output_path)
    else:
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in (comp or "symbol"))
        target = Path(get_bridge().config.workspace_dir) / f"pins_{safe}.json"

    written = ""
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(pins, indent=1), encoding="utf-8")
        written = str(target)
    except OSError as exc:
        # Never lose the data because the file could not be written.
        # Returning it inline is worse than a file and better than
        # nothing, and the reason has to travel with it.
        out = dict(result)
        out["spill_error"] = f"could not write {target}: {exc}"
        return out

    out = {k: v for k, v in result.items() if k != "pins"}
    out["pins_path"] = written
    out["summary"] = {
        "pins": len(pins),
        "per_part": dict(sorted(per_part.items())),
        "per_electrical_type": dict(sorted(per_type.items())),
    }
    out["note"] = (
        f"{len(pins)} pins written to {written}. Read or diff that file "
        f"directly; it is not summarised further here."
    )
    return out


#: What lib_get_footprint_primitives reads, as its ``kinds`` names them.
_PRIMITIVE_KINDS = ("track", "arc", "region", "fill", "text", "via", "body")


def _primitive_kinds(kinds: str) -> tuple[str, list[str]]:
    """``kinds`` as the script reads it (``a|b``), and the words it would
    not know. The script matches whole singular words between ``|``; any
    other word matched nothing, so ``"regions,texts"`` read no region and
    no text and the reply looked like a footprint that has none."""
    words = [
        w.strip().lower() for w in str(kinds or "").replace(",", "|").replace(";", "|").split("|")
    ]
    known, unknown = [], []
    for w in (w for w in words if w):
        one = {"bodies": "body"}.get(w, w.removesuffix("s"))
        if w in _PRIMITIVE_KINDS:
            one = w
        if one in _PRIMITIVE_KINDS:
            if one not in known:
                known.append(one)
        else:
            unknown.append(w)
    return "|".join(known), unknown


#: Installed library kinds lib_search cannot read, and why, as
#: library.get_installed_libraries names them.
_UNSEARCHED_KINDS = {
    "database": "a database library (DbLib) keeps its parts as rows in a "
    "database; lib_search reads it only with include_dblibs on, "
    "and lib_dblib_search reads it directly",
    "query": "a query library (SVN DbLib) keeps its parts as rows in a "
    "database, which this search does not read",
    "integrated": "an integrated library (IntLib) is a compiled package; this "
    "search reads only open .SchLib files",
    "design_items": "workspace components are not in a file this search reads",
}


async def _search_coverage(bridge, library_path) -> dict[str, Any]:
    """What a lib_search looked through, and what it could not.

    An empty search used to read as "no such part" whatever was installed:
    a user with a database library got 0 hits and no hint that the DbLib
    was never opened. The search walks the open .SchLib documents, which
    the open-documents list names exactly; the installed list names the
    rest. Either read failing leaves its field None rather than failing
    the search.
    """
    if library_path:
        return {"libraries_searched": [library_path], "libraries_searched_count": 1}
    out: dict[str, Any] = {}
    searched: list[str] = []
    try:
        docs = await bridge.send_command_async("application.get_open_documents")
        rows = (
            docs
            if isinstance(docs, list)
            else ((docs or {}).get("result") or (docs or {}).get("documents") or [])
        )
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            path = str(row.get("file_path") or "")
            kind = str(row.get("document_kind") or "").upper()
            if (kind == "SCHLIB" or path.upper().endswith(".SCHLIB")) and path.lower() not in seen:
                seen.add(path.lower())
                searched.append(path)
        out["libraries_searched"] = searched
        out["libraries_searched_count"] = len(searched)
    except Exception:  # noqa: BLE001 - coverage is a report, never a failure
        out["libraries_searched"] = None
    try:
        inst = await bridge.send_command_async(
            "library.get_installed_libraries", {"with_counts": "false"}
        )
        libs = (inst.get("libraries") or []) if isinstance(inst, dict) else []
        open_paths = {p.lower() for p in searched}
        skipped = []
        for lib in libs:
            if not isinstance(lib, dict):
                continue
            path = str(lib.get("library_path") or "")
            kind = str(lib.get("library_type") or "unknown")
            if kind == "unknown" and is_dblib_path(path):
                # Installed but missing from the available list, which is
                # how the type gets lost; the file is still a DbLib.
                kind = "database"
            reason = _UNSEARCHED_KINDS.get(kind)
            if (
                reason is None
                and path.upper().endswith(".SCHLIB")
                and path.lower() not in open_paths
            ):
                reason = (
                    "an installed .SchLib that is not open; open it, or pass "
                    "library_path, to search it"
                )
            if reason:
                skipped.append({"library_path": path, "library_type": kind, "reason": reason})
        out["not_searched"] = skipped
        out["not_searched_count"] = len(skipped)
        note = _coverage_note(len(searched), 0, skipped)
        if note:
            out["coverage_note"] = note
    except Exception:  # noqa: BLE001 - coverage unknown is reported as None
        out["not_searched"] = None
    return out


def _coverage_note(schlib_count: int, dblib_count: int, skipped: list) -> "str | None":
    """The sentence that stops an empty search reading as "no such part"."""
    if not skipped:
        return None
    kinds = sorted({str(s.get("library_type")) for s in skipped})
    what = f"{schlib_count} open .SchLib file(s)"
    if dblib_count:
        what += f" and {dblib_count} database librar{'y' if dblib_count == 1 else 'ies'}"
    else:
        what += " only"
    n = len(skipped)
    return (
        f"Searched {what}. {n} installed librar{'y' if n == 1 else 'ies'} "
        f"({', '.join(kinds)}) were not searched, so an empty result is not "
        "evidence that a part is absent from them."
    )


#: One DbLib search reads table rows over ADO. A network database or a
#: large table takes far longer than the file reads the other tools wait
#: on, so it gets its own, longer, bound.
_DBLIB_TIMEOUT = 120.0


async def _query_one_dblib(bridge, library_path: str, query: str, limit: int) -> dict[str, Any]:
    """One database library searched by library.query_dblib, redacted."""
    direct = await dblib_direct.answer(dblib_direct.search, library_path, query, "", (), limit)
    if direct is not None:
        return redact_reply(direct)
    reply = await bridge.send_command_async(
        "library.query_dblib",
        {"library_path": library_path, "query": query, "limit": str(limit)},
        timeout=_DBLIB_TIMEOUT,
    )
    return redact_reply(reply) if isinstance(reply, dict) else {}


def _dblib_summary(path: str, reply: dict[str, Any]) -> dict[str, Any]:
    """What one DbLib search covered, for ``dblib_searches``."""
    libs = reply.get("libraries") or []
    lib = libs[0] if libs and isinstance(libs[0], dict) else {}
    return {
        "library_path": path,
        "searched": bool(lib.get("searched")),
        "error": lib.get("error"),
        "count": reply.get("count", 0),
        "truncated": bool(reply.get("truncated")),
        "rows_scanned": reply.get("rows_scanned"),
        "scan_capped": bool(reply.get("scan_capped")),
        "tables_searched": lib.get("tables_searched") or [],
        "tables_failed": lib.get("tables_failed") or [],
    }


async def _search_dblibs(
    bridge, result: dict[str, Any], query: str, limit: int, include_dblibs: bool
) -> None:
    """Fold the installed database libraries into a lib_search reply.

    Each DbLib that _search_coverage listed under ``not_searched`` is
    searched in turn with what is left of ``limit``. Its rows join
    ``results`` marked ``source: "dblib"`` and its path moves to
    ``libraries_searched``. A DbLib that is switched off, crowded out by
    the limit, or that fails stays under ``not_searched`` with that
    reason: a DbLib never fails the search, and an unread one is never
    reported as read.
    """
    skipped = result.get("not_searched")
    if not isinstance(skipped, list):
        return
    results = result.setdefault("results", [])
    searched = result.get("libraries_searched")
    schlib_count = len(searched) if isinstance(searched, list) else 0
    truncated = bool(result.get("truncated"))
    remaining: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    dblibs_read = 0
    for entry in skipped:
        if not isinstance(entry, dict) or entry.get("library_type") != "database":
            remaining.append(entry)
            continue
        path = str(entry.get("library_path") or "")
        if not include_dblibs:
            remaining.append(
                {
                    **entry,
                    "reason": (
                        "a database library (DbLib), skipped because include_dblibs "
                        "is off; turn it on, or use lib_dblib_search"
                    ),
                }
            )
            continue
        room = limit - len(results)
        if room <= 0:
            truncated = True
            remaining.append(
                {
                    **entry,
                    "reason": (
                        "a database library (DbLib) left unsearched because the result "
                        "limit was reached first; raise limit or use lib_dblib_search"
                    ),
                }
            )
            continue
        try:
            reply = await _query_one_dblib(bridge, path, query, room)
        except Exception as exc:  # noqa: BLE001 - one DbLib never fails the search
            remaining.append(
                {
                    **entry,
                    "reason": (
                        "a database library (DbLib) whose search failed: "
                        + redact_connection_text(str(exc))[:300]
                    ),
                }
            )
            continue
        summary = _dblib_summary(path, reply)
        summaries.append(summary)
        if not summary["searched"]:
            remaining.append(
                {
                    **entry,
                    "reason": (
                        "a database library (DbLib) that could not be searched ("
                        + str(summary["error"] or "no reply")
                        + "); lib_dblib_info "
                        "reports its connection and tables"
                    ),
                }
            )
            continue
        hits = [
            search_hit_as_result(h) for h in (reply.get("results") or []) if isinstance(h, dict)
        ]
        results.extend(hits[:room])
        if summary["truncated"] or summary["scan_capped"] or len(hits) > room:
            truncated = True
        if isinstance(searched, list):
            searched.append(path)
        dblibs_read += 1
    result["not_searched"] = remaining
    result["not_searched_count"] = len(remaining)
    if isinstance(searched, list):
        result["libraries_searched_count"] = len(searched)
    if summaries:
        result["dblib_searches"] = summaries
    note = _coverage_note(schlib_count, dblibs_read, remaining)
    if note:
        result["coverage_note"] = note
    else:
        result.pop("coverage_note", None)
    result["count"] = len(results)
    result["truncated"] = truncated or len(results) >= limit


async def _search_dblibs_direct(
    bridge,
    query: str,
    library_path: str | None,
    table: str | None,
    fields: tuple,
    limit: int,
    max_rows: int,
) -> dict[str, Any] | None:
    """lib_dblib_search answered from Python, or None to ask Altium.

    Without library_path every installed database library is read, as
    the Pascal handler does; if any one of them cannot be read directly
    the whole search goes to Altium, so a reply never mixes readers.
    """
    if not dblib_direct.enabled():
        return None
    if library_path:
        paths = [library_path]
    else:
        try:
            inst = await bridge.send_command_async(
                "library.get_installed_libraries", {"with_counts": "false"}
            )
        except Exception:  # noqa: BLE001 - None: the direct search is skipped
            return None
        libs = inst.get("libraries") if isinstance(inst, dict) else None
        if not isinstance(libs, list):
            return None
        paths = [
            str(e.get("library_path") or "")
            for e in libs
            if isinstance(e, dict)
            and (
                e.get("library_type") == "database"
                or is_dblib_path(str(e.get("library_path") or ""))
            )
        ]
        paths = [p for p in paths if p]
    out: dict[str, Any] = {
        "query": query,
        "count": 0,
        "limit": limit,
        "truncated": False,
        "rows_scanned": 0,
        "scan_capped": False,
        "libraries": [],
        "results": [],
        "reader": "python_ado",
    }
    for path in paths:
        hits, scanned = len(out["results"]), out["rows_scanned"]
        if hits >= limit or scanned >= max_rows:
            out["libraries"].append(
                {
                    "library_path": path,
                    "searched": False,
                    "error": "LIMIT_REACHED",
                    "tables_searched": [],
                    "tables_failed": [],
                    "unknown_fields": [],
                }
            )
            continue
        one = await dblib_direct.answer(
            dblib_direct.search, path, query, table or "", fields, limit - hits, max_rows - scanned
        )
        if one is None:
            return None
        out["results"].extend(one.get("results") or [])
        out["rows_scanned"] += int(one.get("rows_scanned") or 0)
        out["scan_capped"] = out["scan_capped"] or bool(one.get("scan_capped"))
        out["libraries"].extend(one.get("libraries") or [])
    out["count"] = len(out["results"])
    out["truncated"] = out["count"] >= limit
    return out


async def _search_named_dblib(
    bridge, library_path: str, query: str, search_type: str, limit: int
) -> dict[str, Any]:
    """lib_search with library_path naming a DbLib: that DbLib alone, in
    lib_search's own reply shape."""
    out: dict[str, Any] = {
        "query": query,
        "search_type": search_type,
        "limit": limit,
        "results": [],
    }
    try:
        reply = await _query_one_dblib(bridge, library_path, query, limit)
    except Exception as exc:  # noqa: BLE001 - the error goes into the result
        return {"success": False, "error": redact_connection_text(str(exc))}
    summary = _dblib_summary(library_path, reply)
    out["results"] = [
        search_hit_as_result(h) for h in (reply.get("results") or []) if isinstance(h, dict)
    ]
    out["count"] = len(out["results"])
    out["truncated"] = summary["truncated"] or summary["scan_capped"]
    out["dblib_searches"] = [summary]
    if summary["searched"]:
        out["libraries_searched"] = [library_path]
        out["libraries_searched_count"] = 1
    else:
        out["libraries_searched"] = []
        out["libraries_searched_count"] = 0
        out["not_searched"] = [
            {
                "library_path": library_path,
                "library_type": "database",
                "reason": (
                    "a database library (DbLib) that could not be searched ("
                    + str(summary["error"] or "no reply")
                    + ")"
                ),
            }
        ]
        out["not_searched_count"] = 1
    return out


def _standard_symbol_warnings(components: list[dict]) -> list[dict]:
    """Amplifiers whose body is a rectangle with no triangle (polygon)."""
    from eda_agent.design.symbol_gen import classify_amplifier_pins

    out = []
    for comp in components:
        body = comp.get("body") or {}
        if not body or body.get("polygons", 0) or not body.get("rectangles", 0):
            continue
        groups = classify_amplifier_pins(comp.get("pins") or [])
        if groups is None:
            continue
        out.append(
            {
                "name": comp.get("name"),
                "description": comp.get("description", ""),
                "units": len(groups["units"]),
                "reason": "the pins form an amplifier (IN+, IN-, OUT) but the "
                "body is a rectangle; the standard symbol is a "
                "triangle",
            }
        )
    return out


async def _emit_amplifier_symbol(
    name: str, amp: Any, prefix: str, description: str
) -> dict[str, Any]:
    """Create a triangle amplifier symbol from AmplifierSymbol geometry.

    Per part: the body (triangle or block) FIRST, then the pins, then the
    +/- marks, because Altium draws in insertion order and a solid body
    added later paints over the pins (see lib_create_ic_symbol)."""
    bridge = get_bridge()
    created = await bridge.send_command_async(
        "library.create_symbol",
        {
            "name": name,
            "designator_prefix": prefix,
            "description": description,
            "part_count": str(amp.part_count),
        },
    )
    steps: list[dict[str, Any]] = []
    total_pins = 0
    for part in amp.parts:
        res: dict[str, Any] = {"part": part["part"]}
        for poly in part["polygons"]:
            verts = ",".join(str(v) for pt in poly["points"] for v in pt)
            res["triangle"] = await bridge.send_command_async(
                "library.add_symbol_polygon",
                {
                    "vertices": verts,
                    "fill_color": poly["fill_color"],
                    "owner_part_id": poly["owner_part_id"],
                },
            )
        for r in part["rectangles"]:
            res["block"] = await bridge.send_command_async(
                "library.add_symbol_rectangle",
                {
                    "x1": r["x1"],
                    "y1": r["y1"],
                    "x2": r["x2"],
                    "y2": r["y2"],
                    "fill_color": r["fill_color"],
                    "border_color": 0,
                    "owner_part_id": r["owner_part_id"],
                },
            )
        payload, _ = _pins_payload(part["pins"])
        res["pins"] = await bridge.send_command_async("library.add_pins", {"pins": payload})
        total_pins += len(part["pins"])
        if part["texts"]:
            ops = [
                ";".join(
                    [
                        f"text={t['text']}",
                        f"x={t['x']}",
                        f"y={t['y']}",
                        f"font_size={t['font_size']}",
                        f"owner_part_id={t['owner_part_id']}",
                    ]
                )
                for t in part["texts"]
            ]
            res["marks"] = await bridge.send_command_async(
                "library.add_symbol_text", {"texts": "~~".join(ops)}
            )
        steps.append(res)
    check = await _pin_check(bridge, name, [p for part in amp.parts for p in part["pins"]])
    return {
        "symbol": name,
        "body": "amplifier",
        "parts": amp.part_count,
        "pins": total_pins,
        "create": created,
        "steps": steps,
        **check,
    }


#: Line-size code for symbol glyph lines: Altium's TSize, 0 smallest,
#: 1 small (its default), 2 medium, 3 large. Not mils.
SYMBOL_LINE_WIDTH = 1

#: Outline colour of a discrete glyph's body (resistor, fuse, crystal), as
#: Altium's BGR integer: the same blue its symbol lines default to, so a
#: resistor box does not come out black beside blue capacitor plates.
SYMBOL_LINE_COLOR = 0xFF0000


#: Every key lib_set_label_formats encodes into an op.
_LABEL_OP_KEYS = frozenset(
    {
        "target",
        "font_id",
        "color",
        "is_hidden",
        "orientation",
        "justification",
        "x",
        "y",
        "text",
    }
)


async def _footprint_3d_body(
    bridge: Any, step: Any, spec: Any, model: Any, fp_name: str, mode: str, lib_path: str = ""
) -> dict[str, Any]:
    """The 3D body of a footprint built from a package drawing.

    First choice a STEP model designed from the same drawing
    (design.models3d), linked to the footprint; the fallback an extruded
    body of the package outline from its standoff to its height. Returns
    ``{kind, note, ...}`` where kind is step, extruded or none.
    """
    from ...design import models3d

    if mode == "none":
        return {"kind": "none", "note": "3D body: none, as asked"}
    why_not_step = ""
    if mode in ("auto", "step"):
        import logging
        import time as _time

        log = logging.getLogger(__name__)
        t0 = _time.monotonic()
        plan = models3d.plan_model(spec, model)
        if plan is None:
            why_not_step = (
                f"the {spec.family} family is not modelled yet "
                f"(modelled: {', '.join(models3d.MODELLED_FAMILIES)})"
                if spec.family not in models3d.MODELLED_FAMILIES
                else "the package gives too few dimensions for its shape"
            )
        else:
            safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in fp_name)
            # Beside the library, as lib_create_3d_model writes them.
            folder = (
                Path(lib_path).parent / "3D"
                if lib_path and Path(lib_path).is_absolute()
                else get_config().workspace_dir / "models"
            )
            path = folder / f"{safe}.step"
            t1 = _time.monotonic()
            wrote = models3d.write_step(plan, path, name=fp_name)
            # The first model in a server once took 146 s here and none
            # outside it could be made slow; the log says which step.
            log.info(
                "3D model %s: plan %.1f s, write %.1f s (%s)",
                fp_name,
                t1 - t0,
                _time.monotonic() - t1,
                wrote.get("writer") or "none",
            )
            if wrote["ok"]:
                linked = await step(
                    "model_3d",
                    bridge.send_command_async(
                        "library.link_3d_model",
                        {
                            "component_name": fp_name,
                            "model_path": wrote["path"],
                            "offset_x": 0,
                            "offset_y": 0,
                            "offset_z": 0,
                            "rotation_x": 0,
                            "rotation_y": 0,
                            "rotation_z": 0,
                        },
                    ),
                )
                if linked is not None:
                    note = (
                        f"3D body: STEP model from the drawing, written with "
                        f"{wrote['writer']} to {wrote['path']} and linked"
                    )
                    if plan.assumed:
                        note += "; not in the drawing, so assumed: " + "; ".join(plan.assumed)
                    return {
                        "kind": "step",
                        "path": wrote["path"],
                        "writer": wrote["writer"],
                        "assumed": plan.assumed,
                        "sources": plan.sources,
                        "note": note,
                    }
                why_not_step = "the STEP model was written but Altium did not link it"
            else:
                why_not_step = wrote.get("reason") or "no STEP writer worked"
        if mode == "step":
            return {"kind": "none", "note": f"3D body: none, {why_not_step}"}

    from ...preferences import basic_3d_models_allowed

    if not basic_3d_models_allowed():
        reason = f" because {why_not_step}" if why_not_step else ""
        return {
            "kind": "none",
            "note": (
                "3D body: none. No STEP model was built"
                + reason
                + ", and the extruded box this would fall back to is "
                "a basic 3D model, which the Config tab does not "
                "allow. Tell the user and ask: build the model from "
                "the datasheet drawing with lib_create_3d_model, or, "
                'if they want a basic model, they set "Basic 3D '
                'models" to Allowed on the Config tab and this is '
                'run again with model_3d "extruded".'
            ),
        }

    b = model.body
    if b.z1 <= b.z0 or b.x1 <= b.x0 or b.y1 <= b.y0:
        return {
            "kind": "none",
            "note": "3D body: none, the package gives no "
            "body size and height" + (f" ({why_not_step})" if why_not_step else ""),
        }
    payload = (
        f"points={b.x0},{b.y0}/{b.x1},{b.y0}/{b.x1},{b.y1}/{b.x0},{b.y1}"
        f";overall_height={b.z1};standoff_height={max(b.z0, 0.0)}"
        f";identifier={payload_safe(fp_name)}"
    )
    reply = await step(
        "model_3d",
        bridge.send_command_async(
            "library.add_footprint_bodies",
            _with_units({"bodies": payload, "footprint_name": fp_name}, "mm"),
        ),
    )
    ok = isinstance(reply, dict) and int(reply.get("added") or 0) == 1
    reason = f" because {why_not_step}" if why_not_step else ""
    if not ok:
        return {
            "kind": "none",
            "note": f"3D body: none, the extruded fallback was not added{reason}",
        }
    return {
        "kind": "extruded",
        "note": "3D body: an extruded box of the package "
        f"outline and height, the fallback{reason}; lib_create_3d_model "
        "replaces it with a STEP model built from the drawing",
    }


def _stacked_pins(pins: list[Any]) -> list[list[str]]:
    """Pins given at the same point, same rotation and same part: each
    group's designators, in order. Empty when every pin has its own place."""
    at: dict[tuple, list[str]] = {}
    for p in pins or []:
        if not isinstance(p, dict) or "x" not in p or "y" not in p:
            continue
        key = (
            round(float(p["x"]), 3),
            round(float(p["y"]), 3),
            int(p.get("rotation", 0) or 0) % 360,
            p.get("owner_part_id", p.get("part")),
        )
        at.setdefault(key, []).append(str(p.get("designator", "")))
    return [names for names in at.values() if len(names) > 1]


async def _footprint_lands(bridge: Any, footprint: str, library: str = "") -> list[dict]:
    """The footprint's lands as ``{name, x, y, w, h, shape, rotation}`` in
    mm, read from the library; empty when they cannot be read."""
    if not footprint.strip():
        return []
    params: dict[str, Any] = {"footprint_name": footprint}
    if library:
        params["library_path"] = library
    try:
        reply = await bridge.send_command_async("library.get_pad_geometry", params, timeout=60.0)
    except Exception:  # noqa: BLE001 - no lands to check against; the model is still built
        return []
    reply = reply.get("result", reply) if isinstance(reply, dict) else {}
    out = []
    for p in (reply or {}).get("pads") or []:
        try:
            out.append(
                {
                    "name": str(p.get("name", "")),
                    "x": float(p["x_mm"]),
                    "y": float(p["y_mm"]),
                    "w": float(p["w_mm"]),
                    "h": float(p["h_mm"]),
                    "shape": str(p.get("shape", "")),
                    "rotation": float(p.get("rotation") or 0),
                }
            )
        except (KeyError, TypeError, ValueError):
            continue
    return out


async def _only_open_pcblib(bridge: Any) -> str:
    """The open .PcbLib to write when another document has focus: its path
    when exactly one is open and the focused document is not a PcbLib,
    else empty (the focused library is used, or the call says none is)."""
    try:
        active = await bridge.send_command_async("application.get_active_document", {})
        focused = str(active.get("file_path") or "") if isinstance(active, dict) else ""
        if focused.lower().endswith(".pcblib"):
            return ""
        docs = await bridge.send_command_async("application.get_open_documents", {})
        docs = docs if isinstance(docs, list) else (docs or {}).get("documents") or []
        libs = sorted(
            {
                str(d.get("file_path") or "")
                for d in docs
                if str(d.get("file_path") or "").lower().endswith(".pcblib")
            }
        )
        return libs[0] if len(libs) == 1 else ""
    except Exception:  # noqa: BLE001 - fall back to the focused library, as before
        return ""


#: Above this many pads the footprint reply summarises them.
_PAD_LIST_LIMIT = 64


def _pad_summary(pads: Any) -> dict:
    """Counts by size and shape, the centre extents and the first and last
    names; lib_get_pad_geometry lists every pad."""
    from collections import Counter

    sizes = Counter((round(p.width, 4), round(p.height, 4), p.shape) for p in pads)
    xs = [p.x for p in pads]
    ys = [p.y for p in pads]
    return {
        "count": len(pads),
        "sizes": [
            {"width": w, "height": h, "shape": sh, "count": n}
            for (w, h, sh), n in sorted(sizes.items())
        ],
        "x_range": [round(min(xs), 4), round(max(xs), 4)],
        "y_range": [round(min(ys), 4), round(max(ys), 4)],
        "first": pads[0].number,
        "last": pads[-1].number,
        "listed_by": "lib_get_pad_geometry",
    }


async def _unfocused_schlib(bridge: Any) -> str:
    """The only open .SchLib when another document has focus, else empty
    (a focused SchLib, or two open, are left to the caller)."""
    try:
        active = await bridge.send_command_async("application.get_active_document", {})
        focused = str(active.get("file_path") or "") if isinstance(active, dict) else ""
        if focused.lower().endswith(".schlib"):
            return ""
        docs = await bridge.send_command_async("application.get_open_documents", {})
        docs = docs if isinstance(docs, list) else (docs or {}).get("documents") or []
        libs = sorted(
            {
                str(d.get("file_path") or "")
                for d in docs
                if str(d.get("file_path") or "").lower().endswith(".schlib")
            }
        )
        return libs[0] if len(libs) == 1 else ""
    except Exception:  # noqa: BLE001 - the focused document stays; the tool reports what it finds there
        return ""


async def _bring_schlib_forward(bridge: Any) -> None:
    """Focus the only open .SchLib when another document has focus."""
    path = await _unfocused_schlib(bridge)
    if path:
        await _focus_document(bridge, path)


async def _pin_table_gate(
    datasheet: Any, pins: list[dict[str, Any]]
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """``(refusal, note)`` for a symbol's pins against the datasheet pin
    table: the refusal when they differ or cannot be checked, else the
    note the result carries (the check, or why it did not run)."""
    from ...design.pin_table import check_pin_table, numbered_only
    from ...preferences import check_on, check_skipped

    if not check_on("symbol_pins"):
        return None, {"unchecked": check_skipped("symbol_pins")}
    if not pins or numbered_only(pins):
        return None, {
            "pin_table": {"ok": True, "note": ("pins named by number only: nothing to compare")}
        }
    from ...design.pin_table import IMPORTED

    imported = str((datasheet or {}).get("imported", "")) if isinstance(datasheet, dict) else ""
    if imported and IMPORTED.get(imported, 0) >= len(pins):
        return None, {
            "pin_table": {"ok": True, "note": ("pins read from the library being imported")}
        }
    table = await asyncio.to_thread(check_pin_table, datasheet, pins)
    if not table["ok"]:
        return {
            "ok": False,
            "check": "symbol_pins",
            "if_the_user_insists": if_the_user_insists("symbol_pins"),
            "pin_table": table,
            "reason": table["reason"],
        }, {}
    return None, {"pin_table": {k: table[k] for k in ("ok", "pages", "found")}}


async def _create_symbol(bridge: Any, params: dict[str, Any]) -> Any:
    """create_symbol, made in the only open SchLib while it is still behind
    and that library then brought forward on it: focused first, it showed
    its last symbol until the new one existed."""
    path = await _unfocused_schlib(bridge)
    if not path:
        return await bridge.send_command_async("library.create_symbol", params)
    created = await bridge.send_command_async(
        "library.create_symbol", {**params, "library_path": path}
    )
    await _focus_document(bridge, path)
    return created


async def _pin_check(bridge: Any, name: str, pins: list[dict[str, Any]]) -> dict[str, Any]:
    """Read the named symbol's pins back and compare their designators
    with the ones sent, so a reply says the pins are on THIS symbol, not
    only that the symbol exists (#263)."""
    want = sorted(str(p.get("designator", "")) for p in pins if p)
    try:
        reply = await bridge.send_command_async("library.get_pin_list", {"component_name": name})
    except Exception as exc:  # noqa: BLE001 - the check reports, it never fails the tool
        return {"pins_verified": None, "pins_check": f"not read: {exc}"}
    listed = reply.get("pins") if isinstance(reply, dict) else None
    if not isinstance(listed, list):
        return {"pins_verified": None, "pins_check": "no pin list came back"}
    got = sorted(str(p.get("designator", "")) for p in listed if isinstance(p, dict))
    out: dict[str, Any] = {
        "pins_expected": len(want),
        "pins_found": len(got),
        "pins_verified": got == want,
    }
    if got != want:
        missing, extra = list(want), []
        for d in got:
            if d in missing:
                missing.remove(d)
            else:
                extra.append(d)
        out.update(ok=False, missing_pins=missing, extra_pins=extra)
    return out


async def _show_new_symbol(bridge: Any) -> str:
    """Fit the symbol just drawn in view, clear of the editor's toolbar
    (obj_zoom's fit, which steps out once in a SchLib); never fatal."""
    try:
        await bridge.send_command_async("generic.zoom", {"action": "fit"})
        await bridge.send_command_async(
            "generic.run_process", {"process": "Sch:Zoom", "params": "Action=ZoomOut"}
        )
        return "fitted"
    except Exception as e:  # noqa: BLE001 - the symbol stands; only the view is left as it was
        return f"not fitted: {e}"


async def _fit_footprint_2d(bridge: Any, fp_name: str) -> dict:
    """Frame ``fp_name`` in 2D; a report, never fatal."""
    from ...bridge.exceptions import AltiumError

    try:
        await bridge.send_command_async(
            "generic.switch_view", {"mode": "2d", "footprint_name": fp_name, "fit": "true"}
        )
        return {"ok": True}
    except AltiumError as exc:  # the footprint is built either way; only the view is missed
        return {"ok": False, "reason": str(exc)}


async def _unfocused_pcblib(bridge: Any, library_path: str) -> str:
    """The PcbLib a footprint goes to when it is open but NOT in front:
    ``library_path``, else the only open one. Empty when it already has
    focus or none resolves."""
    try:
        active = await bridge.send_command_async("application.get_active_document", {})
        focused = str(active.get("file_path") or "") if isinstance(active, dict) else ""
        if focused.lower().endswith(".pcblib") and (
            not library_path or same_file(focused, library_path)
        ):
            return ""
        if library_path:
            return library_path
        return await _only_open_pcblib(bridge)
    except Exception:  # noqa: BLE001 - the focused library is used, as before
        return ""


async def _focus_document(bridge: Any, path: str) -> None:
    """Focus ``path`` unless it already has focus; never fatal."""
    if not path:
        return
    try:
        active = await bridge.send_command_async("application.get_active_document", {})
        focused = str(active.get("file_path") or "") if isinstance(active, dict) else ""
        if focused.lower() != path.lower():
            await bridge.send_command_async("application.set_active_document", {"file_path": path})
    except Exception:  # noqa: BLE001 - the write that follows reports the focus it finds
        return


async def _show_new_footprint(bridge: Any, lib_path: str, fp_name: str) -> dict:
    """Bring ``lib_path`` forward on ``fp_name`` in 2D; a report, never fatal."""
    from ...bridge.exceptions import AltiumError

    try:
        active = await bridge.send_command_async("application.get_active_document", {})
        focused = str(active.get("file_path") or "") if isinstance(active, dict) else ""
        if lib_path and focused.lower() != lib_path.lower():
            await bridge.send_command_async(
                "application.set_active_document", {"file_path": lib_path}
            )
        await bridge.send_command_async(
            "generic.switch_view", {"mode": "2d", "footprint_name": fp_name}
        )
        return {"ok": True}
    except AltiumError as exc:  # the footprint is built either way; only the view is missed
        return {"ok": False, "reason": str(exc)}


async def _show_one_part(bridge: Any, name: str) -> int | None:
    """Make the editor draw ONE part of a multi-part symbol just built.

    Pins and bodies added to the symbol on screen are drawn on the part on
    screen until the editor rebuilds its view, so every part showed on top
    of the others (the data is right; only the drawing overlaps). Selecting
    another symbol and then this one rebuilds the view on part 1. A library
    holding only this symbol has nothing to switch to, so the view steps to
    part 2 instead, which also rebuilds it. Returns the part shown, or None
    when neither could be done.
    """
    others: list[str] = []
    try:
        active = await bridge.send_command_async("application.get_active_document", {})
        path = str(active.get("file_path") or "") if isinstance(active, dict) else ""
        listed = await bridge.send_command_async(
            "library.get_components", {"library_path": path} if path else {}
        )
        others = [
            str(c.get("name") or c.get("lib_reference") or "")
            for c in (listed.get("components") or [])
            if isinstance(listed, dict)
        ]
        others = [o for o in others if o and o != name]
    except Exception:  # noqa: BLE001 - the view is cosmetic; the symbol is already built
        others = []
    try:
        if others:
            await bridge.send_command_async("library.set_current_component", {"name": others[0]})
            await bridge.send_command_async("library.set_current_component", {"name": name})
            return 1
        await bridge.send_command_async(
            "generic.run_process", {"process": "SCH:NextComponentPart", "params": ""}
        )
        return 2
    except Exception:  # noqa: BLE001 - the symbol is built; only the view stays unrefreshed
        return None


async def _courtyard_layer(bridge) -> tuple[str, str]:
    """The focused library's courtyard layer, by kind or name, and a note
    when there is none and Mechanical1 is used."""
    from ...design.landpattern.emit import LayerRoleError, resolve_altium_layers

    try:
        mech = await bridge.send_command_async("library.get_mech_layers", {})
        # Only the courtyard is wanted here; the assembly role is named so
        # its lookup cannot refuse the call.
        layers = resolve_altium_layers((mech or {}).get("layers") or [], assembly_layer="-")
        return str(layers["courtyard"]["layer"]), ""
    except LayerRoleError as e:
        return "", (f"{e} The courtyard went on Mechanical1; pass courtyard_layer to choose.")
    except Exception as e:  # noqa: BLE001 - the footprint is still made
        return "", (
            f"the library's mechanical layers could not be read "
            f"({e}); the courtyard went on Mechanical1"
        )


def register_library_tools(mcp):
    """Register library tools with the MCP server.

    The tools live in this package's modules, one per subject.
    """
    from . import footprints, maintenance, models, sources, symbols

    symbols.register(mcp)
    footprints.register(mcp)
    models.register(mcp)
    sources.register(mcp)
    maintenance.register(mcp)
