# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""EasyEDA Pro tools, reached through the editor extension.

Every tool here is a thin wrapper over one command the extension
answers, which is the same shape the KiCad tools take over their bridge.
The thinness is deliberate: the editor owns the operation, and anything
this layer computed itself would be a second opinion competing with the
tool the user is actually looking at.

FAILURE SHAPE. These follow the bridge-backed convention already in use:
a call that cannot reach the editor comes back as
``{"ok": False, "unavailable": ..., "reason": ...}`` rather than
raising, so a caller can tell "start the extension" from "the editor
refused that". ``reason`` carries the same text, because every other
refusal on this backend uses that key and a caller should not have to
know which kind of failure it is before it can read why.

MATURITY. None of these has run against a live EasyEDA Pro. They are
registered so the backend is usable and so the command contract is
checked, and every response carries ``verified_live`` from the bridge
rather than implying a working link. That flag flips when someone runs
it against the real editor, not before.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
import threading
from typing import Any, Optional

__all__ = ["register_easyeda_tools"]

#: EasyEDA's schematic canvas counts in units of 0.01 inch, so one unit
#: is TEN mils, while its PCB canvas counts in mils, one to one. Their
#: own guidance calls mixing the two the most common mistake made
#: against this API, and it is the quiet kind: a schematic laid out in
#: mils and sent unconverted lands ten times too far out, which looks
#: like a layout bug rather than a unit bug.
#:
#: Every coordinate in this module is in MILS, matching the rest of this
#: project, and the conversion happens here at the boundary rather than
#: in each tool. One constant, one place to correct if EasyEDA ever
#: changes it.
MILS_PER_SCHEMATIC_UNIT = 10.0


def _sch(value: float) -> float:
    """Convert one mil measurement to EasyEDA schematic units."""
    return value / MILS_PER_SCHEMATIC_UNIT


def _point_to_segment(px: float, py: float,
                      x1: float, y1: float,
                      x2: float, y2: float) -> float:
    """Distance from a point to a line SEGMENT, not to its infinite line.

    The clamp is the whole point. Projecting onto the unclamped line
    makes a point beyond an endpoint look closer to that edge than it
    is, which invents violations off the board and can mask the corner
    it is really near.

    Module-level so the audits share one copy. Two audits measuring
    distance to a board edge slightly differently would disagree about
    the same board, and the disagreement would look like a real finding.
    """
    dx, dy = x2 - x1, y2 - y1
    if dx == 0 and dy == 0:
        return ((px - x1) ** 2 + (py - y1) ** 2) ** 0.5
    t = ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    nx, ny = x1 + t * dx, y1 + t * dy
    return ((px - nx) ** 2 + (py - ny) ** 2) ** 0.5


def _edges_from(segments: list) -> list[tuple[float, float, float, float]]:
    """Outline segments as (x1, y1, x2, y2), skipping unusable ones."""
    edges = []
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        try:
            edges.append((float(seg["startX"]), float(seg["startY"]),
                          float(seg["endX"]), float(seg["endY"])))
        except (KeyError, TypeError, ValueError):
            continue
    return edges


#: Set to a dict for the duration of ONE aggregated review, so the
#: eighteen audits share their reads instead of each fetching the same
#: board. Four of them read pcb.lines alone; on a live board that is
#: 813 segments fetched four times.
#:
#: None outside a review, which is the important half: a cache that
#: outlived its review would answer a later call with an older board,
#: and an audit reporting yesterday's geometry is worse than a slow
#: one. Only parameterless reads are cached, so nothing has to reason
#: about argument equality, and only successful replies, so a transient
#: refusal is not remembered as the answer.
#:
#: Per thread: each tool runs in a worker thread of its own (see
#: register_easyeda_tools), so a review's cache belongs to the thread
#: running that review and another tool called meanwhile never reads it.
_CACHE = threading.local()


def _read_cache() -> "dict | None":
    return getattr(_CACHE, "reads", None)


def _set_read_cache(cache: "dict | None") -> None:
    _CACHE.reads = cache


def _call(command: str, params: dict | None = None,
          timeout: float = 30.0) -> dict[str, Any]:
    """Run one editor command, reporting unreachability as data.

    Raising would be wrong here: "no editor is connected" is an ordinary
    state on a machine where EasyEDA simply is not open, and an agent
    reading the result should be able to act on it rather than catch it.
    """
    from ...bridge.easyeda_bridge import (
        EasyEdaNotReachableError,
        get_easyeda_bridge,
    )

    cache = _read_cache()
    cacheable = cache is not None and not params
    if cacheable and command in cache:
        return cache[command]

    bridge = get_easyeda_bridge()
    try:
        reply = bridge.send_editor_command(
            command, params or {}, timeout=timeout)
    except EasyEdaNotReachableError as exc:
        # Both keys, on purpose.
        #
        # `unavailable` is the older convention and carries a real
        # distinction this module is built on: never reached the editor
        # versus the editor said no. `reason` is what every other
        # refusal on this backend uses, and what the envelope contract
        # asserts is present whenever ok is false.
        #
        # They contradicted each other for 107 tools, and the contract
        # test could not see it because it drives a bridge that answers
        # everything, so the unreachable path never ran. A caller
        # reading `reason` got None from those tools and a sentence
        # from the other 32, which is the one thing a uniform envelope
        # exists to prevent. Carrying both keeps the distinction and
        # makes the explanation readable the same way everywhere.
        return {"ok": False, "unavailable": str(exc), "reason": str(exc),
                "command": command}

    if "error" in reply:
        # The command reached the editor and the editor said no. A
        # different answer from never arriving, and kept distinct.
        return {"ok": False, "reason": reply["error"], "command": command}

    result = reply.get("result")
    out: dict[str, Any] = {"ok": True, "command": command}
    if isinstance(result, dict):
        out.update(result)
    else:
        out["result"] = result

    # A CREATE THAT CREATED NOTHING IS A FAILURE.
    #
    # Twenty one handlers end `return { created: primitive || null }`,
    # which is honest: null means the editor's create call handed back
    # nothing. But the envelope was still ok, so a caller placing a via
    # or a wire got `{"ok": true, "created": null}` and every one of
    # those tools reported success for having drawn nothing.
    #
    # Checked here rather than at twenty two call sites, because this
    # is a property of the reply envelope, the same as verified_live.
    # Only when the key is PRESENT: a reply that never mentions
    # `created` is a read, and absence must not be read as failure.
    if "created" in out and out["created"] is None:
        return {
            "ok": False,
            "reason": (
                f"{command} reported nothing created. The editor accepted "
                f"the call and returned no object, so nothing was drawn. "
                f"This is not a partial result to retry blindly: check "
                f"the arguments, and whether the target document is the "
                f"one you meant."),
            "command": command,
            "created": None,
        }

    # THE SAME RULE FOR THE OTHER STATUS FIELDS.
    #
    # A handler that answers `saved: false` or `opened: false` has told
    # the truth, and the envelope then wrapped it in ok: true. A save
    # the editor declined was reported as a save.
    #
    # Named explicitly rather than matched on "any false boolean",
    # because two fields nearby are DATA and not verdicts: `ready` sits
    # beside `opened` and distinguishes opened-but-not-yet-readable,
    # which is a state worth reporting rather than a failure, and
    # `reachable` in system.capabilities describes each probed class.
    #
    # Handlers that set their own `ok` need nothing here: result is
    # merged over the envelope, so their false already wins.
    for field in ("saved", "opened", "activated", "closed"):
        if out.get(field) is False:
            return {
                "ok": False,
                "reason": str(out.get("failed")
                              or f"{command} reported {field}: false, so "
                                 f"the operation did not take effect"),
                "command": command,
                field: False,
            }
    # Per COMMAND where the bridge can say, because after one good
    # session the global flag is true forever and would launder the
    # forty-five unverified commands with the twenty verified ones. The
    # attribute fallback keeps the test fakes working: they declare a
    # plain verified_live and know nothing about the record.
    per_command = getattr(bridge, "verified_live_for", None)
    out["verified_live"] = (per_command(command) if callable(per_command)
                            else bridge.verified_live)
    if cacheable:
        cache[command] = out
    return out


#: Method-name prefixes that mean existing content stops existing.
#:
#: The extension carries the same list, and this is the second copy on
#: purpose. The extension's guard only protects editors running a build
#: that has it, and an older one is exactly the situation where a
#: caller reaches for the generic shim. Refusing here means the
#: protection does not depend on when the user last re-imported.
_DESTRUCTIVE_PREFIX = ("delete", "remove", "clear", "destroy", "reset",
                       "overwrite")

#: Methods that replace content wholesale without a name that says so.
#:
#: Named individually rather than by widening the prefixes: `set` and
#: `import` cover dozens of harmless calls, and a guard that fires on
#: setVisible teaches a caller to pass confirm reflexively, which is
#: worse than no guard. Found by enumerating all 675 methods the
#: runtime exposes and reading the ones that imply replacement.
_DESTRUCTIVE_EXACT = frozenset({
    "setNetlist",                 # replaces the whole connectivity
    "importAutoRouteSesFile",     # replaces all routing
    "importAutoRouteJsonFile",
    "importAutoLayoutJsonFile",   # replaces all PLACEMENT
    # The automatic engines. Each discards existing work and replaces
    # it wholesale, and none carries a destructive-sounding verb.
    #
    # pcb_Document.autoRouting was guarded ONLY at the tool level, by
    # easyeda_auto_route. The generic shim reaches the same method and
    # did not check it, so the documented guarantee that auto-routing
    # requires confirmation was true of one route in and not the other.
    "autoRouting",                # discards routing, re-routes the board
    "autoLayout",                 # rearranges a whole schematic or board
    "restoreDefault",             # resets the editor's own settings
    # Repoint or rename an existing constraint. These do not read as
    # destructive from the name, which is why the prefix list misses
    # them, but the effect is: moving a differential pair onto another
    # net silently re-scopes whatever is already routed under it, and a
    # rename orphans every rule that referenced the old name. Verified
    # present in reference/easyeda-api-skill PCB_Drc.md before listing,
    # since a guard on a method that does not exist protects nothing.
    "modifyDifferentialPairPositiveNet",
    "modifyDifferentialPairNegativeNet",
    "modifyDifferentialPairName",
    "modifyNetClassName",
    "modifyEqualLengthNetGroupName",
})


def _as_list(value, field: str):
    """A list, or a refusal. Never a string treated as a sequence.

    ``list("[1,2]")`` is ``['[', '1', ',', '2', ']']``, and a caller that
    sends JSON as a string is common enough that this is not a hypothetical:
    passing ``args='["0402"]'`` to easyeda_invoke handed the editor EIGHT
    single-character arguments. It did not fail cleanly either. The extra
    arguments hit the never-answering overload of the method and HUNG the
    connection for the whole timeout, so the symptom was a dead editor
    rather than a bad argument.

    Returns the list, or a dict describing the refusal.
    """
    import json as _json

    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = _json.loads(text)
        except ValueError:
            return {"ok": False, "reason": (
                f"{field} was a string that is not JSON: {value!r}. Pass a "
                f"list, or a JSON array as text")}
        if not isinstance(parsed, list):
            return {"ok": False, "reason": (
                f"{field} parsed as {type(parsed).__name__}, not a list. "
                f"Pass a list, or a JSON array as text")}
        return parsed
    return {"ok": False, "reason": (
        f"{field} must be a list, and was {type(value).__name__}")}


def _points(value, field: str, minimum: int, allow_segments: bool = False):
    """A list of numeric ``[x, y]`` pairs, or a refusal.

    The single-shape writers took the caller's points straight into
    ``for p in points`` with nothing checked, which fails three ways and
    none of them cleanly:

    * a JSON STRING iterates as characters, so ``p[0]`` is the character
      and ``p[1]`` raises IndexError, surfacing as a traceback rather
      than a reason;
    * an EMPTY list draws a wire with no path, which the editor accepts;
    * a wire whose points are all the same is zero length, invisible,
      and connects nothing while still counting as a wire.

    The bulk variants already validated their input. Only the
    one-at-a-time versions did not, which is the reverse of what one
    would guess.
    """
    items = _as_list(value, field)
    if isinstance(items, dict):
        return items
    # AN ENTRY IS A WHOLE POLYLINE, not necessarily one segment. The
    # official WIRE format documents `dots` as a list of polylines, each
    # a continuous flat run X1 Y1 X2 Y2 X3 Y3 ..., and its own example
    # carries a six-number entry:
    #
    #   "dots": [[310, 550, 400, 550, 400, 460], [480, 460, 400, 460]]
    #
    # Accepting only 2 and 4 rejected any wire with a bend expressed as
    # one entry, including geometry read straight back out of a live
    # sheet. The earlier measurement that entries are four numbers was
    # correct and was the two-point case, not the rule.
    #
    # So: pairs stay exactly two, and a segment run must be even and at
    # least four. An odd count is still refused, since a dangling
    # coordinate means the caller has lost track of the shape.
    out = []
    for index, point in enumerate(items):
        if isinstance(point, str) or not isinstance(point, (list, tuple)):
            return {"ok": False, "reason": (
                f"{field}[{index}] must be an [x, y] pair, and is a "
                f"{type(point).__name__}")}
        width = len(point)
        ok_width = (width == 2) or (
            allow_segments and width >= 4 and width % 2 == 0)
        if not ok_width:
            expected = ("an [x, y] pair, or a flat run of coordinates "
                        "x1 y1 x2 y2 ... with an even count of at least 4"
                        if allow_segments else "an [x, y] pair")
            return {"ok": False, "reason": (
                f"{field}[{index}] has {width} value(s); {expected}")}
        try:
            out.append([float(n) for n in point])
        except (TypeError, ValueError):
            return {"ok": False, "reason": (
                f"{field}[{index}] is not numeric: {point!r}")}

    # Pair form and run form cannot be mixed, but two runs of DIFFERENT
    # lengths are perfectly normal: one bent wire and one straight one.
    # Comparing raw widths would have rejected that.
    pair_form = all(len(p) == 2 for p in out)
    run_form = all(len(p) >= 4 for p in out)
    if not pair_form and not run_form:
        return {"ok": False, "reason": (
            f"{field} mixes [x, y] pairs and flat coordinate runs; "
            f"use one form or the other")}

    # The minimum counts POINTS, and one run already carries at least
    # two of them. Applying the pair-form minimum to runs would reject a
    # single-segment wire, which is the commonest wire there is.
    needed = 1 if run_form else minimum
    if len(out) < needed:
        noun = "polylines" if run_form else "points"
        return {"ok": False, "reason": (
            f"{field} needs at least {needed} {noun} and got {len(out)}")}

    # Zero length: every pair identical, or every segment's two ends
    # identical. Both draw something invisible that connects nothing.
    if pair_form and len(set(map(tuple, out))) == 1:
        return {"ok": False, "reason": (
            f"every point in {field} is the same, so this has zero length "
            f"and would draw something invisible that connects nothing")}
    # A run is degenerate when every coordinate pair within it is the
    # same point, checked across the whole run rather than only its two
    # ends: a three-point run could otherwise start and finish
    # elsewhere while collapsing in the middle.
    def _degenerate(run):
        pts = {(run[i], run[i + 1]) for i in range(0, len(run), 2)}
        return len(pts) == 1
    if run_form and all(_degenerate(p) for p in out):
        return {"ok": False, "reason": (
            f"every polyline in {field} collapses to a single point, so "
            f"this has zero length and connects nothing")}
    return out


def _search_params(query: str, library_uuid: str,
                   page: int = 1, items_of_page: int = 0) -> dict:
    """Parameters for a library search, omitting what was not asked for.

    ``library_uuid`` is the editor's second search argument, measured:
    the system uuid returns the same matches and the personal, project
    and favorite uuids return none for a term only the system library
    holds. Sending an empty one would scope the search to a library
    that does not exist, so it is left out entirely rather than passed
    through blank.
    """
    params: dict = {"query": str(query or "")}
    if str(library_uuid or "").strip():
        params["library_uuid"] = str(library_uuid).strip()
    # Paging is sent only when asked for, so the editor's own default
    # page size stays the default rather than being pinned here.
    if int(page or 1) > 1:
        params["page"] = int(page)
    if int(items_of_page or 0) > 0:
        params["items_of_page"] = int(items_of_page)
    return params


def _destructive_refusal(class_name, method, confirm) -> "dict | None":
    """Refuse a destructive call that was not confirmed, or None."""
    name = str(method or "")
    lowered = name.lower()
    risky = (any(lowered.startswith(p) for p in _DESTRUCTIVE_PREFIX)
             or name in _DESTRUCTIVE_EXACT)
    if not risky or confirm:
        return None
    return {
        "ok": False,
        "reason": (
            f"{class_name}.{name} looks destructive and confirm was not "
            f"given. Pass confirm=true if that is intended. Checked here "
            f"as well as in the extension, because an editor running an "
            f"older build has no guard of its own."),
        "class_name": class_name,
        "method": name,
    }


_LOCAL_BUILD: "list[str | None]" = []


def _local_extension_build() -> "str | None":
    """The build id this tree's extension source would stamp.

    Computed with the BUILDER's own hash rather than a second copy of
    it: two implementations of one hash drift, and the failure is
    invisible because every install then looks stale. Cached because
    it reads a file and cannot change within a process.
    """
    if _LOCAL_BUILD:
        return _LOCAL_BUILD[0]

    import pathlib
    import sys

    result = None
    try:
        root = pathlib.Path(__file__).resolve().parents[3]
        ext = root / "extensions" / "easyeda"
        source = ext / "main.js"
        if source.exists():
            sys.path.insert(0, str(ext))
            from build import build_id  # type: ignore[import]

            result = build_id(source.read_text(encoding="utf-8"))
    except Exception:                              # noqa: BLE001
        # An installed wheel has no extensions/ directory. Not knowing
        # is reported as None, never as a mismatch.
        result = None
    _LOCAL_BUILD.append(result)
    return result


def _schematic_parts() -> dict[str, Any]:
    """Every schematic part with its PARAMETERS, best source first.

    Two sources carry component parameters and they are not equal.
    ``sch.netlist`` returns a dict keyed by unique id whose ``props``
    hold RESOLVED values: a live board reported ``Designator`` as
    ``U1``, ``Manufacturer`` as ``TDK`` and ``ComponentLink1URL`` as a
    real manufacturer PDF. ``sch.components`` returned, for the one
    part sampled, unresolved templates: a designator of ``*2`` and a
    link of ``=HelpURL``.

    An audit reading templates reports documented parts as
    undocumented, so the netlist is preferred and the component list
    is the fallback. Which one answered is reported, because a result
    means different things depending on the source and a reader should
    not have to guess.

    Returns {ok, source, parts: [{designator, params}]} or the failing
    reply from whichever source was tried.
    """
    netlist = _call("sch.netlist", timeout=60.0)
    if netlist.get("ok"):
        raw = netlist.get("netlist")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError):
                raw = None
        if isinstance(raw, dict) and raw:
            parts = []
            for entry in raw.values():
                if not isinstance(entry, dict):
                    continue
                props = entry.get("props")
                if not isinstance(props, dict):
                    continue
                parts.append({
                    "designator": str(props.get("Designator") or "").strip(),
                    "params": props,
                    # The library DEVICE, which is what "the same part"
                    # means when grouping. Measured in the netlist's
                    # props alongside Symbol and Footprint.
                    "library_uuid": str(props.get("Device") or "").strip(),
                })
            if parts:
                return {"ok": True, "source": "sch.netlist",
                        "verified_live": netlist.get("verified_live"),
                        "parts": parts}

    components = _call("sch.components", timeout=60.0)
    if not components.get("ok"):
        return components
    parts = []
    for item in components.get("components") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("componentType") or "").strip().lower()
        if kind and kind != "part":
            continue          # a sheet is not a component
        props = item.get("otherProperty")
        component = item.get("component")
        parts.append({
            "designator": str(item.get("designator") or "").strip(),
            "params": props if isinstance(props, dict) else {},
            "library_uuid": str(
                (component or {}).get("uuid") or "").strip(),
        })
    return {"ok": True, "source": "sch.components",
            "verified_live": components.get("verified_live"),
            "parts": parts}


def _is_ground_net(net_name: str) -> bool:
    """Ground specifically, not the whole power class.

    ``_is_power_or_ground_net`` answers a different question and would
    put a rail and a ground in the same bucket, which is exactly the
    distinction the orientation check turns on: grounds point one way
    and rails the other.
    """
    if not net_name:
        return False
    upper = net_name.upper()
    return upper in ("GND", "GROUND", "VSS", "AGND", "DGND", "PGND",
                     "EGND", "SGND", "EARTH") or "GND" in upper


def _is_power_or_ground_net(net_name: str) -> bool:
    """Mirror of IsPowerOrGroundNetName in Audit.pas, kept in step so
    the signal-via audit flags the same boards on both backends.

    Heuristic only: plain ground vocabulary, any name containing GND,
    and the V/+/- rail prefixes where the second character is a digit
    or one of C/D/E/B/S (VCC, VDD, VEE, VBAT, VSS, +3V3, -12V). VOUT
    and VIDEO are deliberately signal nets: O and I are outside the
    rail class.
    """
    if not net_name:
        return False
    upper = net_name.upper()
    if upper in ("GND", "GROUND", "VSS", "AGND", "DGND", "PGND",
                 "EGND", "SGND"):
        return True
    if "GND" in upper:
        return True
    if (len(upper) >= 2 and upper[0] in "V+-"
            and (upper[1].isdigit() or upper[1] in "CDEBS")):
        return True
    return False


#: EasyEDA pad shape (the runtime value in a pad's ``pad`` tuple, or the
#: enum member name the extension accepts) -> the shape words the
#: land-pattern audit compares, which are Altium's. An oval is Altium's
#: round with unequal sizes; a regular polygon of eight sides is the
#: octagon. Values from EPCB_PrimitivePadShapeType in the official
#: reference: ELLIPSE, OVAL (member OBLONG), RECT (RECTANGLE), NGON
#: (REGULAR_POLYGON), POLYGON (POLYLINE_COMPLEX_POLYGON).
_PAD_SHAPE_AS_AUDIT = {
    "ELLIPSE": "round", "OVAL": "round", "OBLONG": "round",
    "RECT": "rectangular", "RECTANGLE": "rectangular",
}


def _polygon_extent(source) -> tuple[float, float]:
    """Width and height of a complex-polygon pad's source array.

    The source is flat: numbers and command letters (``x, y, "L", x, y``),
    possibly nested one level for several rings. Arc commands carry an
    angle among the numbers, so this is an estimate from every number
    pair after each letter, good for the axis-aligned outlines pads use.
    """
    flat: list = []

    def walk(v):
        if isinstance(v, (list, tuple)):
            for item in v:
                walk(item)
        else:
            flat.append(v)

    walk(source)
    nums: list[float] = []
    for v in flat:
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            nums.append(float(v))
    xs, ys = nums[0::2], nums[1::2]
    if not xs or not ys:
        return 0.0, 0.0
    return max(xs) - min(xs), max(ys) - min(ys)


def _easyeda_pad_rows(raw: list) -> list[dict[str, Any]]:
    """Pads read from the editor, as the land-pattern audit's mm rows.

    The measured shape of a pad (``extensions/easyeda/verified.json``,
    ``pcb.pads``): ``padNumber``, ``x``, ``y``, ``rotation``, ``pad`` as a
    tuple ``[shape, w, h(, corner radius)]``, ``hole`` as ``[type, d]`` or
    ``[SLOT, d, length]`` or null, and ``solderMaskAndPasteMaskExpansion``.
    Lengths are mils, the PCB canvas unit, converted here; the expansions
    are read in the same unit, which has not been measured separately.

    Four things this used to get wrong, each of which made a correct
    footprint read as wrong or a wrong one as right: the hole tuple was
    passed whole to a number conversion and read as 0; the shape names
    (RECT, ELLIPSE) never matched the audit's words; the rotation was
    dropped, so a turned pad compared its sizes the wrong way round; and
    a regular polygon's SIDE COUNT was read as its height. Paste and mask
    expansion were not read at all, so the thermal paste check could not
    see a windowed pad.
    """
    from eda_agent.units import MM_PER_MIL

    def mm(value) -> float:
        try:
            return float(value) * MM_PER_MIL
        except (TypeError, ValueError):
            return 0.0

    rows: list[dict[str, Any]] = []
    for pad in raw or []:
        if not isinstance(pad, dict):
            continue
        spec = pad.get("pad")
        shape_raw, width, height, radius = "", 0.0, 0.0, 0.0
        if isinstance(spec, (list, tuple)) and spec:
            shape_raw = str(spec[0] or "").upper()
            if shape_raw in ("NGON", "REGULAR_POLYGON"):
                # [NGON, diameter, sides]: the second number is a count.
                width = height = spec[1] if len(spec) > 1 else 0.0
            elif shape_raw in ("POLYGON", "POLYLINE_COMPLEX_POLYGON"):
                width, height = _polygon_extent(spec[1:])
            elif len(spec) > 2:
                width, height = spec[1], spec[2]
                if len(spec) > 3:
                    radius = spec[3]
            elif len(spec) == 2:
                width = height = spec[1]
        if shape_raw in ("NGON", "REGULAR_POLYGON"):
            sides = spec[2] if isinstance(spec, (list, tuple)) and len(spec) > 2 else 0
            shape = "octagonal" if sides == 8 else f"polygon{sides}"
        elif shape_raw in ("RECT", "RECTANGLE"):
            try:
                rounded = float(radius or 0.0) > 0
            except (TypeError, ValueError):
                rounded = False
            shape = "roundrectangle" if rounded else "rectangular"
        else:
            shape = _PAD_SHAPE_AS_AUDIT.get(shape_raw, shape_raw.lower())

        hole = pad.get("hole")
        hole_d, hole_len, hole_type = 0.0, 0.0, "round"
        if isinstance(hole, (list, tuple)) and len(hole) > 1:
            hole_d = mm(hole[1])
            if str(hole[0]).upper() == "SLOT" and len(hole) > 2:
                hole_type = "slot"
                hole_len = mm(hole[2])
        elif isinstance(hole, (int, float)) and not isinstance(hole, bool):
            hole_d = mm(hole)

        exp = pad.get("solderMaskAndPasteMaskExpansion")
        paste_src, paste_mm, mask_src, mask_mm = "rule", 0.0, "rule", 0.0
        if isinstance(exp, dict):
            if exp.get("topPasteMask") is not None:
                paste_src, paste_mm = "manual", mm(exp.get("topPasteMask"))
            if exp.get("topSolderMask") is not None:
                mask_src, mask_mm = "manual", mm(exp.get("topSolderMask"))

        try:
            rotation = float(pad.get("rotation") or 0.0)
        except (TypeError, ValueError):
            rotation = 0.0
        rows.append({
            "name": str(pad.get("padNumber") or pad.get("number") or ""),
            "x_mm": mm(pad.get("x")),
            "y_mm": mm(pad.get("y")),
            "w_mm": mm(width),
            "h_mm": mm(height),
            "shape": shape,
            "rotation": rotation,
            "hole_mm": hole_d,
            "hole_w_mm": hole_len,
            "hole_type": hole_type,
            "plated": pad.get("metallization", True) is not False,
            "paste_expansion_mm": paste_mm,
            "paste_expansion_source": paste_src,
            "mask_expansion_mm": mask_mm,
            "mask_expansion_source": mask_src,
        })
    return rows


class _OffLoop:
    """The server, with tool() registering each async tool off its loop.

    Every EasyEDA tool talks to the editor through _call, which blocks on
    the socket for up to its timeout (and a few wait with time.sleep).
    Run on the server's event loop, one slow editor reply froze every
    other request, the server's own pings and cancellations included.
    Each registered tool now runs in a worker thread with an event loop
    of its own; the bridge keeps the editor's requests in turn.

    The function handed back is the tool itself, unwrapped, so a tool
    that awaits other tools (the reviews and the snapshot) runs them in
    its own thread rather than starting a thread for each.
    """

    def __init__(self, mcp):
        self._mcp = mcp

    def __getattr__(self, name):
        return getattr(self._mcp, name)

    def tool(self, *args, **kwargs):
        register = self._mcp.tool(*args, **kwargs)

        def decorate(fn):
            if not inspect.iscoroutinefunction(fn):
                return register(fn)

            @functools.wraps(fn)
            async def off_loop(*a, **k):
                return await asyncio.to_thread(asyncio.run, fn(*a, **k))

            register(off_loop)
            return fn
        return decorate


# Helpers and tables the tools share; lifted out of the register function.

def _checker_result(reply: dict, what: str,
                    cls: str) -> dict[str, Any]:
    """A check that did not produce a report is a FAILURE, not a pass.

    Two layers, deliberately.

    The extension answers ``ran: false`` with a reason when the
    checker hands it something it cannot enumerate. Passing that
    through as ``ok`` put the worst sentence in a review in front of
    a reader: zero violations, from a check that reported none.

    The second layer is here because the first only exists in
    extension builds that carry the fix, and an editor running an
    older one still says ``ran: true``. So a reported CLEAN result
    is confirmed by asking the checker again through the reflective
    shim and looking at its raw answer.

    The measurement behind it was that the schematic checker returns
    the boolean ``false``, which is a status and not an empty
    violation list. That was true, and the cause was the call rather
    than the editor: ``check`` is overloaded on its third argument,
    and the zero-argument form asks for the boolean. Both the
    handler and this re-check now request the array form, so a
    boolean arriving here means an editor genuinely answering with
    a status, which is still not a clean bill of health.

    Only a clean result is re-checked. Violations that came back
    populated are self-evidently a real report.
    """
    if not reply.get("ok"):
        return reply
    if reply.get("ran") is not True:
        return {
            "ok": False,
            "reason": str(reply.get("failed")
                          or f"the {what} check did not run"),
            "ran": False,
            "verified_live": reply.get("verified_live"),
        }
    if reply.get("violation_count"):
        return reply

    # THE SAME ARGUMENTS THE HANDLER USES, or this proves nothing.
    # check() is overloaded on its third argument: false returns a
    # boolean, true returns an array. Sending [] selects the boolean
    # overload, so this re-check would ALWAYS see a boolean and
    # always overturn a genuinely clean board. That was masked while
    # the handler also sent no arguments, because the run never got
    # this far; correcting the handler exposed it.
    raw = _call("system.invoke",
                {"class_name": cls, "method": "check",
                 "args": [True, False, True]},
                timeout=120.0)
    if not raw.get("ok"):
        # The shim could not be reached, so the clean result stands
        # unconfirmed rather than being overturned on no evidence.
        reply["confirmation"] = (
            f"could not re-read the {what} result to confirm it: "
            f"{raw.get('reason')}")
        return reply
    value = raw.get("value")
    if isinstance(value, bool):
        return {
            "ok": False,
            "reason": (
                f"the {what} checker answered with the boolean "
                f"{str(value).lower()} rather than a report, so no "
                f"violation list exists. This is NOT a clean result: "
                f"nothing was enumerated. Run the check from the "
                f"editor's own interface to see its findings."),
            "ran": False,
            "raw_answer": value,
            "verified_live": reply.get("verified_live"),
        }
    reply["confirmed_report_type"] = type(value).__name__
    return reply

def _schematic_scope() -> dict[str, Any]:
    """Which schematic was read, and how many were not.

    sch_Netlist.getNetlist is scoped to the open schematic, so
    every count a review prints describes that document rather than
    the project. Reporting the numbers without that context gives a
    reader a figure that answers a smaller question than the one
    they asked.

    Best effort by design. If the project cannot be enumerated the
    review still runs and says so, rather than implying full
    coverage.
    """
    listing = _call("system.invoke", {
        "class_name": "dmt_Schematic",
        "method": "getAllSchematicsInfo", "args": [],
    }, timeout=30.0)
    rows = (listing.get("value") or []) if listing.get("ok") else []
    if not isinstance(rows, list) or not rows:
        return {"scope_unknown": (
            "the project's schematics could not be listed, so "
            "whether this covers the whole design is unknown")}
    pages = sum(len(r.get("page") or []) for r in rows
                if isinstance(r, dict))
    out: dict[str, Any] = {
        "schematics_in_project": len(rows),
        "pages_in_project": pages,
    }
    # What the netlist covers depends on WHICH schematic is open,
    # and the first version of this warning got it wrong.
    #
    # Measured on a live hierarchical project: the top schematic's
    # page holds 5 sheet symbols and its netlist has 111 parts, so
    # that netlist is FLATTENED across the hierarchy. A sub-block
    # opened on its own gave 45 parts, and the same designators
    # (IC1 with 7 loose pins of 61, IC3 with 3 of 12) appear in
    # both, which is what proves the containment rather than the
    # two merely being different sizes.
    #
    # So "the others were not examined" is false when the top
    # schematic is open, and a warning that cries missing coverage
    # on a complete review is one a reader learns to skip. The
    # numbers are reported and the ambiguity is named, without
    # asserting which case this is: nothing in the reply
    # distinguishes a top schematic from a block.
    if len(rows) > 1:
        out["scope_note"] = (
            f"the project has {len(rows)} schematics across "
            f"{pages} pages. A TOP schematic's netlist is flattened "
            f"and already covers the blocks below it; a block "
            f"opened on its own covers only itself. Compare "
            f"parts_in_netlist against the whole design to tell "
            f"which this is")
    return out

def _suffix_from_magic(data: bytes) -> Optional[str]:
    """The extension a file's own first bytes imply, or None.

    Needed because the editor does not always report a media type:
    the schematic BOM arrives with an empty mime and is a genuine
    xlsx, so anything relying on the mime alone writes a spreadsheet
    under a name no application will open.

    Only formats whose signature is unambiguous. Guessing at a text
    format from its first bytes would be a different exercise, and a
    wrong extension is worse than none.
    """
    if not data:
        return None
    if data[:4] == b"%PDF":
        return ".pdf"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:2] == b"PK":
        # Both a zip and an Office file start PK. The Office
        # container names its content types near the front, which is
        # what separates a BOM from a gerber archive.
        head = data[:4096]
        if b"[Content_Types].xml" in head:
            if b"workbook.xml" in head or b"xl/" in head:
                return ".xlsx"
            return ".xlsx"
        return ".zip"
    return None

def _save_export(reply: dict, save_to: str) -> dict[str, Any]:
    """Turn a packed export reply into a file on disk.

    The editor's manufacture exports return file DATA (a Blob). The
    extension packs it as base64 because JSON.stringify(blob) is {},
    which is why every export used to arrive empty. This half writes
    the bytes where the caller asked.

    ``save_to`` is required: a gerber zip is megabytes, and handing
    that back as base64 through the tool reply serves nobody.
    """
    import base64
    import pathlib as _pathlib

    if not reply.get("ok"):
        return reply
    packed = reply.get("file")
    if packed is None:
        return {"ok": False, "reason": (
            "the editor returned no file. For schematic exports this "
            "usually means the schematic tab is not active; for PCB "
            "exports, that the board is not the focused document."),
            "verified_live": reply.get("verified_live")}
    if not str(save_to).strip():
        size = packed.get("size") if isinstance(packed, dict) else None
        return {"ok": False, "reason": (
            f"save_to is required: the export is a whole file"
            f"{f' ({size} bytes)' if size else ''} and belongs on "
            f"disk, not in a tool reply.")}
    if not isinstance(packed, dict):
        return {"ok": False, "reason": (
            f"the editor answered with {type(packed).__name__} where "
            f"file data was expected")}

    target = _pathlib.Path(save_to)
    kind = packed.get("kind")

    # Decode first, because the CONTENT is the only reliable guide
    # to what this file is. Measured: the schematic BOM arrives with
    # an EMPTY mime and is a real xlsx, so a media-type lookup alone
    # decides nothing and a caller gets a spreadsheet under a name
    # no application will open.
    data = None
    if kind == "base64":
        data = base64.b64decode(str(packed.get("base64") or ""))
    elif kind != "text":
        return {"ok": False, "reason": (
            f"unrecognised packed-file kind {kind!r}; the extension "
            f"and this tool disagree about the envelope")}

    detected = _suffix_for_mime(packed.get("mime"))
    if detected is None and data is not None:
        detected = _suffix_from_magic(data)

    # Only fills a suffix that is MISSING. A caller who named one
    # gets exactly the path they asked for, and a disagreement is
    # reported rather than corrected: renaming someone's chosen path
    # out from under them is worse than telling them.
    suffix_note = None
    if detected:
        if not target.suffix:
            target = target.with_suffix(detected)
        elif target.suffix.lower() != detected.lower():
            suffix_note = (
                f"saved as {target.suffix} because that is what was "
                f"asked for, but the contents are {detected}")

    target.parent.mkdir(parents=True, exist_ok=True)
    if data is not None:
        target.write_bytes(data)
    elif kind == "text":
        target.write_text(str(packed.get("text") or ""),
                          encoding="utf-8")
    else:
        return {"ok": False, "reason": (
            f"unrecognised packed-file kind {kind!r}; the extension "
            f"and this tool disagree about the envelope")}

    saved = {
        "ok": True,
        "verified_live": reply.get("verified_live"),
        "path": str(target),
        "size": target.stat().st_size,
        "mime": packed.get("mime"),
        "suggested_name": packed.get("name"),
    }
    if suffix_note:
        saved["suffix_note"] = suffix_note
    return saved

#: What goes into a fabrication package, and whether the package is
#: worth sending without it.
#:
#: REQUIRED means a fab house cannot build from what is left. The
#: gerbers are the board and the pick-and-place and BOM are the
#: assembly; a folder holding two of those three is not a partial
#: package, it is a package that will come back with questions.
#:
#: Drill data is NOT a separate entry: EasyEDA's gerber export
#: returns a zip that contains it, unlike Altium where NC drill is
#: its own OutJob container. Listing it separately would invent an
#: export that does not exist and report it missing on every run.
_FAB_PARTS = (
    ("gerber", "export.gerber", "gerber.zip", True, 180.0),
    ("pick_and_place", "export.pick_and_place", "pick_and_place.csv",
     True, 120.0),
    ("bom", "export.bom", "bom.csv", True, 120.0),
    # Useful to a fab house and not fatal to omit: a netlist for
    # electrical test, and the board's own summary.
    ("ipcd356", "export.ipcd356", "ipc-d-356.ipc", False, 120.0),
    ("pcb_info", "export.pcb_info", "pcb_info.txt", False, 60.0),
)

#: Extras that are a deliberate choice rather than an oversight.
_FAB_OPTIONAL = {
    "pdf": ("export.pdf", "drawing.pdf", 180.0),
    "step": ("export.3d", "board-3d.step", 180.0),
    "dxf": ("export.dxf", "outline.dxf", 120.0),
    "ipc2581": ("export.ipc2581", "ipc2581.xml", 180.0),
}

#: File extension for a reported media type.
#:
#: The editor decides the format and the caller cannot know it in
#: advance: the BOM and the pick-and-place both come back as xlsx
#: workbooks, not the csv their names suggest. Writing them under a
#: guessed extension hands a fab house a spreadsheet called .csv,
#: which either fails to open or is parsed as text and read wrongly.
_MIME_SUFFIX = {
    "application/vnd.openxmlformats-officedocument."
    "spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-excel": ".xls",
    "application/zip": ".zip",
    "application/pdf": ".pdf",
    "application/json": ".json",
    "text/csv": ".csv",
    "image/svg+xml": ".svg",
    "image/png": ".png",
}

def _suffix_for_mime(mime) -> Optional[str]:
    """The extension a reported media type implies, or None.

    Generic types are deliberately absent from the table. A 3D
    model is reported as text/plain, and renaming board-3d.step to
    board-3d.txt on that basis would replace a correct name with a
    useless one. A rename only happens when the media type is
    specific enough to be worth more than the caller's own choice.
    """
    base = str(mime or "").split(";")[0].strip().lower()
    return _MIME_SUFFIX.get(base)

def _bom_flag(props: dict):
    """Whether a netlist part belongs on the BOM.

    The board reports addIntoBom as a boolean; the schematic
    netlist spells it "Add into BOM" with the string "yes" or "no",
    measured on a live design. Anything else returns None, which
    the caller treats as "did not say" and INCLUDES, because
    absence is not an instruction to leave a part off a purchase
    order.
    """
    value = props.get("Add into BOM")
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    if text in ("yes", "true", "1"):
        return True
    if text in ("no", "false", "0"):
        return False
    return None

# ---- checkpoints -------------------------------------------------
#
# The Altium side snapshots the project DIRECTORY, because it has
# one it can reach. This backend does not: the extension is
# sandboxed and the server has no path in common with it. What it
# does have is the whole open document as a string, so a checkpoint
# here is that string, written to the workspace.
#
# The limit that follows is worth stating rather than discovering: it
# captures ONE document, the open one, not the project.

def _checkpoint_dir():
    from ...config import get_config

    path = get_config().workspace_dir / "easyeda_checkpoints"
    path.mkdir(parents=True, exist_ok=True)
    return path

#: Layers whose text is read from the BOTTOM of the board, so it has
#: to be mirrored to come out the right way round.
_BOTTOM_TEXT_LAYERS = frozenset({
    "BOTTOM", "BOTTOM_SILKSCREEN", "BOTTOM_ASSEMBLY",
    "BOTTOM_SOLDER_MASK", "BOTTOM_PASTE_MASK",
})

#: Layer names that put text on the TOP of the board.
#:
#: Needed as its own set rather than "everything that is not
#: bottom", and that distinction is the whole bug this pair exists
#: to fix.
#:
#: PCB reads come back with a NUMERIC layer. A live component
#: reported layer 2, and two board-outline checks in this file
#: already accept "11" beside "BOARD_OUTLINE" because somebody hit
#: this once and fixed it in one place. Everywhere else,
#: str(2).upper() is "2", which matches no name.
#:
#: For the mirrored-text audit that was not a missed check, it was
#: an INVERTED one. Anything unrecognised fell through to "this is a
#: top layer", so unmirrored bottom silkscreen (the defect the audit
#: exists for, a silkscreen respin) read as clean, and correctly
#: mirrored bottom text was reported as wrong.
#:
#: The numeric codes are deliberately NOT listed. Which integer
#: means which layer is unmeasured, and a guess here decides whether
#: a board ships with reversed silkscreen. An unrecognised layer is
#: reported UNCHECKED instead, which is true, visible, and cannot
#: mislead in either direction.
_TOP_TEXT_LAYERS = frozenset({
    "TOP", "TOP_SILKSCREEN", "TOP_ASSEMBLY",
    "TOP_SOLDER_MASK", "TOP_PASTE_MASK",
})

def _layer_table() -> dict[str, dict]:
    """id -> {name, type}, straight from the editor.

    Every row carries a type, and that is the field to read: exact
    where a name is a heuristic, and stable where a name is
    whatever an inner layer was renamed to.

    The measured vocabulary, which the classifiers below are built
    from:

      TOP, BOTTOM              outer copper
      SIGNAL                   inner copper. THIRTY-TWO of them on
                               this board, named things like
                               "Int1 (GND)" and "Inner7"
      MULTI                    reaches every layer
      TOP_SILK, BOT_SILK       note BOT_, not BOTTOM_
      TOP_SOLDER_MASK, BOT_SOLDER_MASK
      TOP_PASTE_MASK, BOT_PASTE_MASK
      TOP_ASSEMBLY, BOT_ASSEMBLY
      TOP_STIFFENER, BOTTOM_STIFFENER
      OUTLINE, DOCUMENT, MECHANICAL, HOLE, DRILL_DRAWING,
      COMPONENT_SHAPE, COMPONENT_MARKING, COMPONENT_MODEL,
      PIN_SOLDERING, PIN_FLOATING, 3D_SHELL_*, SUBSTRATE,
      CUSTOM, OTHER

    Names cannot substitute. Inner copper is named freely, so a
    layer called "Int1 (GND)" starts with neither TOP nor BOTTOM and
    no name rule will place it. A router that cannot see inner
    copper routes straight through it.
    """
    reply = _call("pcb.layers", timeout=30.0)
    if not reply.get("ok"):
        return {}
    out: dict[str, dict] = {}
    rows = reply.get("layers")
    if isinstance(rows, dict):
        rows = [dict(v, id=k) if isinstance(v, dict) else
                {"id": k, "name": v} for k, v in rows.items()]
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        key = None
        for field in ("id", "layerId", "number", "index"):
            value = row.get(field)
            if isinstance(value, (int, str)) and str(value).strip():
                key = str(value).strip()
                break
        if not key:
            continue
        name = ""
        for field in ("name", "layerName", "title"):
            value = row.get(field)
            if isinstance(value, str) and value.strip():
                name = value.strip().upper().replace(" ", "_")
                break
        out[key] = {"name": name,
                    "type": str(row.get("type") or "").upper()}
    return out

#: Layer types that carry copper. Everything else is artwork.
#:
#: SIGNAL is the one that matters and the one a name-based rule
#: misses: inner layers are named freely, so only the type says
#: they are copper. MULTI spans every layer, which is what a
#: through-hole pad sits on.
_COPPER_TYPES = frozenset({"TOP", "BOTTOM", "SIGNAL", "MULTI"})

def _side_of_layer(raw: Any, table: dict) -> Optional[str]:
    """"top", "bottom", or None when it is not established.

    None is a real answer and the important one. Anything that
    cannot be placed on a side must not fall through to a default,
    because the default silently becomes the verdict.

    Note BOT_SILK: the measured types abbreviate bottom to BOT on
    the artwork layers and spell it out on BOTTOM and
    BOTTOM_STIFFENER. Both spellings are handled, which a single
    startswith("BOTTOM") did not.
    """
    entry = table.get(str(raw or "").strip()) or {}
    kind = entry.get("type") or ""

    # The TYPE is authoritative when the editor gave one. Falling
    # through to the name after a type has already answered is how
    # a layer whose type says CUSTOM but whose name happens to
    # begin "Bottom" gets filed as bottom copper artwork. The
    # editor knows what its layers are; the name is whatever
    # somebody typed.
    if kind:
        if kind.startswith("BOT"):
            return "bottom"
        if kind.startswith("TOP"):
            return "top"
        return None

    # No type: either an older build or a raw layer value with no
    # entry in the table at all. Now the name is the only evidence
    # there is.
    name = entry.get("name") or str(raw or "").upper().replace(" ", "_")
    if name in _BOTTOM_TEXT_LAYERS:
        return "bottom"
    if name in _TOP_TEXT_LAYERS:
        return "top"
    if name.startswith("BOT"):
        return "bottom"
    if name.startswith("TOP"):
        return "top"
    return None

def _is_copper(raw: Any, table: dict) -> Optional[bool]:
    """Whether a layer carries copper. None when unknown.

    Kept apart from the side on purpose. BOT_SILK is a bottom layer
    and is not copper, and one function answering both questions
    fills a router's obstacle map with silkscreen.
    """
    entry = table.get(str(raw or "").strip())
    if not entry:
        return None
    kind = entry.get("type") or ""
    if kind in _COPPER_TYPES:
        return True
    if kind:
        return False
    return None

#: How many points each dimension type takes. They are not
#: interchangeable and the meaning of each point differs per type.
_DIMENSION_POINTS = {"LENGTH": 4, "RADIUS": 3, "ANGLE": 3}

# ---- bulk edits --------------------------------------------------
#
# One round trip instead of one per component. Renumbering forty
# parts through the single-component tool is forty requests over a
# socket; the loop runs inside the editor instead.

def _bulk_changes(changes: list[dict[str, Any]]) -> str:
    """Reject a malformed batch before any of it is applied.

    Checked up front on purpose: finding the bad entry halfway
    leaves the design part-edited, which is the state hardest to
    reason about afterwards.
    """
    for index, change in enumerate(changes):
        if not isinstance(change, dict):
            return f"entry {index} is not an object"
        if not str(change.get("primitive_id") or "").strip():
            return f"entry {index} has no primitive_id"
        properties = change.get("changes")
        if not isinstance(properties, dict) or not properties:
            return (f"entry {index} names no properties to change; an "
                    f"empty change reports success while doing nothing")
    return ""

#: symbol_gen speaks the discipline's vocabulary; the editor speaks
#: its own. Anything unrecognised becomes UNDEFINED rather than
#: guessing: a wrong pin type is not a drawing fault, it is an ERC
#: result that looks authoritative and is not.
_PIN_TYPE_FROM_DISCIPLINE = {
    "input": "IN", "in": "IN",
    "output": "OUT", "out": "OUT",
    "bidirectional": "BI", "io": "BI", "bi": "BI",
    "power": "POWER", "ground": "GROUND",
    "passive": "PASSIVE",
    "hiz": "HIZ", "tristate": "HIZ",
    "open_collector": "OPEN_COLLECTOR",
    "open_emitter": "OPEN_EMITTER",
    "terminator": "TERMINATOR",
}

#: The passive glyphs whose geometry is rectangles and polygons
#: only. Everything else in symbol_gen needs open line segments, and
#: EasyEDA's schematic API has no line primitive to draw them with.
#: Measured from generate_passive_symbol rather than listed by hand:
#: see the guard in tests/test_easyeda_tools.py.
_DRAWABLE_PASSIVES = ("resistor", "inductor")

#: footprint_gen names layers the way Altium does. EasyEDA knows
#: neither name, and has no mechanical layer at all, so the
#: courtyard goes on the documentation layer.
_FOOTPRINT_LAYER_TO_EASYEDA = {
    "TopOverlay": "TOP_SILKSCREEN",
    "BottomOverlay": "BOTTOM_SILKSCREEN",
    "Mechanical1": "DOCUMENT",
}

#: footprint_gen asks for a roundrect. EasyEDA has no such shape
#: name; a rectangle plus a corner radius is the same thing, and the
#: extents match either way.
_FOOTPRINT_SHAPE_TO_EASYEDA = {
    "roundrect": "RECTANGLE",
    "rect": "RECTANGLE",
    "rectangle": "RECTANGLE",
    "round": "ELLIPSE",
    "circle": "ELLIPSE",
    "ellipse": "ELLIPSE",
    "oval": "OBLONG",
    "oblong": "OBLONG",
}

#: Readback tolerance for the package footprint, mils. EasyEDA's stored
#: precision has not been measured, so this is a stated assumption: a
#: tenth of a mil (2.54 um), far below any land pattern tolerance.
_READBACK_TOL_MILS = 0.1

#: The spellings a pin or pad number has been seen under. Tried in
#: order. EasyEDA's published reference lists methods rather than
#: the shape of what they return, so a single guessed key would
#: report every part as unreadable.
_NUMBER_KEYS = ("number", "pinNumber", "padNumber", "designator",
                "name")

#: How an alignment word maps onto what actually happens. Stated
#: once: the tool validates against these keys and the docstring
#: lists them, so a new mode cannot be accepted and undocumented.
_ALIGNMENTS = ("left", "right", "top", "bottom", "center_x", "center_y")

async def _components_by_designator(wanted: "list[str] | None"):
    """Positions of the named components, plus what could not be read.

    ``wanted`` of None means every component on the board, which is
    what the snap tool asks for. A list means only those.

    Field names are read defensively for the usual reason: EasyEDA's
    published reference lists methods, not the shape of what they
    return.
    """
    reply = _call("pcb.components", timeout=60.0)
    if not reply.get("ok"):
        return reply, {}, [], 0

    by_designator: dict[str, dict[str, Any]] = {}
    unreadable = 0
    for item in reply.get("components") or []:
        if not isinstance(item, dict):
            continue
        designator = ""
        for key in ("designator", "name", "reference", "refDes"):
            found = item.get(key)
            if isinstance(found, str) and found.strip():
                designator = found.strip()
                break
        if wanted is not None and designator not in wanted:
            continue
        if not designator:
            # No readable designator. Nothing to report it under,
            # and nothing to match a caller's list against.
            unreadable += 1
            continue
        x, y = item.get("x"), item.get("y")
        identifier = item.get("primitiveId") or item.get("uuid")
        if not isinstance(x, (int, float)) or not isinstance(
                y, (int, float)) or not identifier:
            # Position or identity unreadable. Moving it would mean
            # computing a target from a position nobody read.
            unreadable += 1
            continue
        by_designator[designator] = {
            "primitive_id": identifier, "x": float(x), "y": float(y)}

    missing = (sorted(set(wanted) - set(by_designator))
               if wanted is not None else [])
    return reply, by_designator, missing, unreadable

#: Whole-string matches, after trimming and lowercasing. Deliberately
#: not a substring test: a resistor legitimately valued "1k" would
#: match a substring rule for "1", and a part named "NAND" contains
#: "na". Every entry here is a word somebody typed MEANING to come
#: back to it.
_PLACEHOLDER_VALUES = frozenset({
    "tbd", "tba", "todo", "fixme", "xxx", "xx",
    "?", "??", "???", "-", "--",
    "placeholder", "filler", "ask", "unknown",
    "n/a", "na", "none", "null", "value", "changeme",
})

def _netlist_entries():
    """The netlist as (designator, props, pins) rows, or a failure.

    Returns (rows, error). Every schematic audit needs the same
    three things, and the netlist is the only schematic read that
    supplies pins at all.
    """
    reply = _call("sch.netlist", timeout=60.0)
    if not reply.get("ok"):
        return None, reply
    raw = reply.get("netlist")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError) as exc:
            return None, {"ok": False,
                          "reason": f"the netlist did not parse: {exc}"}
    if not isinstance(raw, dict) or not raw:
        return None, {"ok": False, "reason": (
            "the netlist is empty, so nothing was checked. That is "
            "not the same as a schematic with no problems")}
    rows = []
    for unique_id, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        props = entry.get("props") if isinstance(entry.get("props"),
                                                 dict) else {}
        pins = entry.get("pins") if isinstance(entry.get("pins"),
                                               dict) else {}
        rows.append((str(props.get("Designator") or "").strip(),
                     props, pins, str(unique_id)))
    return rows, reply

def _looks_small(value: str) -> bool:
    """Whether a capacitor value is high-frequency decoupling.

    Anything at or below 1uF counts. The distinction that matters
    is bulk against local: a 22uF electrolytic and a 100nF ceramic
    on the same rail do different jobs, and a rail carrying only
    the former is missing the one that handles switching edges.
    """
    text = str(value or "").strip().lower().replace(" ", "")
    if not text:
        return False
    import re as _re

    match = _re.match(r"^([0-9]*\.?[0-9]+)\s*([pnumµ]?)f?$", text)
    if not match:
        return False
    try:
        number = float(match.group(1))
    except ValueError:
        return False
    scale = {"p": 1e-12, "n": 1e-9, "u": 1e-6,
             "µ": 1e-6, "m": 1e-3, "": 1.0}
    return number * scale.get(match.group(2), 1.0) <= 1.0e-6

#: Net names that carry a supply rather than a signal.
#:
#: Matched on the name because the netlist gives pin numbers and no
#: pin function, so there is no way to ask a part which of its pins
#: is a supply. A rail that follows none of these conventions is
#: reported as unrecognised rather than silently treated as signal.
_GROUND_PATTERN = ("GND", "VSS", "AGND", "DGND", "PGND", "EARTH")

_SUPPLY_PREFIX = ("+", "VCC", "VDD", "VBAT", "VSYS", "VBUS", "VIN",
                  "VDDA", "AVDD", "VDDIO", "3V3", "5V", "1V8")

def _is_ground(net: str) -> bool:
    upper = net.upper().strip()
    return any(upper == g or upper.startswith(g + "_")
               or upper.endswith("_" + g) for g in _GROUND_PATTERN)

def _is_supply(net: str) -> bool:
    upper = net.upper().strip().lstrip("\\")
    if _is_ground(upper):
        return False
    return any(upper.startswith(s) for s in _SUPPLY_PREFIX)

def _base_net(net: str) -> str:
    """A net name with its hierarchy prefix removed.

    A flattened netlist reports a block's local net as
    ``$1I81\\I2C_SCL``. The prefix identifies the sheet instance and
    says nothing about what the net carries, so every check that
    reasons about a name has to look past it.
    """
    text = str(net or "").strip()
    return text.rsplit("\\", 1)[-1] if "\\" in text else text

#: Signal names that require a pull-up to idle high.
#:
#: Open-drain buses hold the line low and rely on a resistor to
#: return it. With no pull-up the bus never releases and the
#: transaction fails outright, which makes this one of the few
#: schematic faults that is unambiguous rather than a judgement.
_OPEN_DRAIN_SIGNALS = ("SCL", "SDA", "SMBCLK", "SMBDAT")

#: Maximum SDA and SCL rise time per bus mode, in nanoseconds.
#:
#: UM10204 Rev 6 Table 10. The bus capacitance ceiling in the same
#: table is 400pF for Standard and Fast modes and 550pF for Fast
#: mode Plus.
_I2C_RISE_NS = {100: 1000.0, 400: 300.0, 1000: 120.0}

_I2C_CB_MAX_PF = {100: 400.0, 400: 400.0, 1000: 550.0}

#: The 30 to 70 percent RC rise, from UM10204 Rev 6 section 7.1.
#:
#: With thresholds at 0.3 and 0.7 of the rail the charge time works
#: out at 0.8473 RC, which is what turns a rise time limit into a
#: resistance limit: Rp(max) = tr / (0.8473 Cb).
_I2C_RC_FACTOR = 0.8473

def _resistance_ohms(value: str) -> "float | None":
    """Ohms from a printed resistor value, including RKM notation."""
    import re as _re

    text = str(value or "").strip().upper().replace(" ", "")
    text = text.removesuffix("OHM").removesuffix("OHMS")
    text = text.rstrip("ΩR") if text.endswith("Ω") else text
    if not text:
        return None
    scale = {"R": 1.0, "K": 1e3, "M": 1e6, "G": 1e9}
    # RKM puts the multiplier where the decimal point goes, so 4K7
    # is 4700 and 2R2 is 2.2. It exists precisely because a printed
    # decimal point gets lost, and it turns up on real schematics.
    match = _re.match(r"^(\d+)([RKMG])(\d+)$", text)
    if match:
        return float(f"{match.group(1)}.{match.group(3)}") * scale[
            match.group(2)]
    match = _re.match(r"^(\d*\.?\d+)([RKMG]?)$", text)
    if match:
        try:
            return float(match.group(1)) * scale.get(match.group(2), 1.0)
        except ValueError:
            return None
    return None

#: Nominal volts for rails whose name states the voltage.
#:
#: Only names that CARRY a number are converted. A rail called
#: +VSYS or +VBAT has a voltage set by the design, not by its name,
#: and inventing one would produce a confident wrong answer about
#: derating. Those are reported as unknown instead.
def _rail_volts(net: str) -> "float | None":
    import re as _re

    name = _base_net(net).upper().lstrip("+")
    match = _re.match(r"^(\d+)V(\d*)$", name)
    if match:
        whole, frac = match.group(1), match.group(2)
        return float(f"{whole}.{frac}") if frac else float(whole)
    match = _re.match(r"^V?(\d+)V(\d*)$", name)
    if match:
        whole, frac = match.group(1), match.group(2)
        return float(f"{whole}.{frac}") if frac else float(whole)
    if name in ("VUSB", "VBUS"):
        # Fixed by the USB specification rather than by this design.
        return 5.0
    return None

def _rated_volts(description: str) -> "float | None":
    """The voltage rating stated in a part description."""
    import re as _re

    for match in _re.finditer(r"(\d+(?:\.\d+)?)\s*V\b",
                              str(description or ""), _re.I):
        try:
            value = float(match.group(1))
        except ValueError:
            continue
        # A description states several voltages: an input range, an
        # output, a rating. The rating is the one that applies to a
        # capacitor, and on a passive description it is the only
        # voltage present, so the first is right for the parts this
        # check looks at.
        return value
    return None

#: Text that stands in for a value nobody filled in.
#:
#: Compared against the whole field rather than searched for, so a
#: resistor legitimately valued "0" or a part described as "NA
#: coating" is not swept up.
_PLACEHOLDER_WORDS = frozenset({
    "TBD", "TBC", "TODO", "XXX", "???", "?", "N/A", "NA", "NONE",
    "VALUE", "PARTNUMBER", "PART NUMBER", "MPN", "CHANGEME",
    "FIXME", "PLACEHOLDER", "UNKNOWN", "-",
    # A lone asterisk, found on five parts of a live board as the
    # whole Datasheet field. Safe to list because the comparison is
    # against the ENTIRE field: a description that merely contains
    # an asterisk is untouched.
    "*",
})

#: Fields a review reads, and whether a blank one is a defect.
#:
#: A blank Value is only wrong on a part whose value IS its
#: identity. A connector or a test point has no value and never
#: will, and reporting those buries the resistor that does.
_VALUE_BEARING = ("R", "C", "L", "FB")

# Captured at the END of registration, so it holds every audit
# defined above. Built from locals() rather than a written list:
# a list would go stale the first time an audit is added and
# nothing would say so, and silently reviewing 18 of 19 checks is
# exactly the failure this aggregator exists to avoid.
def _takes_no_required_argument(fn) -> bool:
    import inspect

    return all(p.default is not inspect.Parameter.empty
               for p in inspect.signature(fn).parameters.values())

#: Every audit the review can actually RUN.
#:
#: Built from locals rather than a written list, so a new audit
#: joins automatically; a written list goes stale the first time one
#: is added and nothing says so.
#:
#: Filtered on arguments for a real reason rather than tidiness.
#: easyeda_audit_footprint_vs_datasheet needs a land-pattern spec
#: transcribed from a datasheet, and it audits the open FOOTPRINT
#: rather than the board. Sweeping it in meant the review tried to
#: call it with nothing and the whole review failed. An audit the
#: review cannot supply input for is not a board check that went
#: missing; it is a different kind of tool.
#: Audits that examine a LIBRARY ITEM rather than the open design.
#:
#: The argument filter below catches most of these, because an
#: audit that needs input usually declares it required.
#: device_pin_parity does not: its arguments have defaults and it
#: refuses at RUN time, so it slipped into every review and failed
#: there, so it appears as a failure in every review. A review
#: that reports a failure it causes itself teaches a reader to
#: ignore failures.
#:
#: Not a board check that went missing. A different kind of tool,
#: pointed at a library device the caller names.
_LIBRARY_AUDITS = frozenset({"device_pin_parity"})

#: Audits whose data the editor does not expose, kept out of the
#: aggregate review and still callable on their own.
#:
#: mirrored_text needs board text. pcb_PrimitiveString and
#: pcb_PrimitiveAttribute both accept the call and never answer,
#: their getAllPrimitiveId fallback does the same, and
#: pcb_PrimitiveText does not exist in the runtime. There is no
#: fourth route, so including it costs every review the full
#: handler timeout and produces a failure that is not a defect in
#: the design or in this code.
#:
#: Listed in the reply as unavailable rather than dropped, so the
#: gap stays visible and can be retested if the editor gains the
#: read.
_UNAVAILABLE_AUDITS = frozenset({"mirrored_text"})

#: What a design review is JUDGED from, section by section.
#:
#: The audits say what is wrong. This says what the design IS, which
#: is the other half and the half a reviewer reads first: the
#: netlist, the parts, the rules, what is unrouted. The Altium side
#: has had `design_review_snapshot` for this all along; on EasyEDA
#: every piece existed and nothing bundled them, so a reviewer made
#: fifteen calls and had to know which ones exist.
#:
#: Values are (tool, timeout). The slow ones are off by default for
#: the same reason Altium's are: DRC and ERC and a BOM export can
#: each take a minute, and a reviewer wanting the cheap picture
#: should not pay for them.
def _unique_parts_from_netlist(netlist_reply):
    """Distinct manufacturer/part pairs, from the measured shape.

    `sch.netlist` is keyed by uid, each entry carrying a `props`
    dict whose part number is spelled `Partnumber`. All three names
    here are measured from a live board rather than guessed, which
    matters because a wrong field name does not fail: it reads
    nothing and reports a design with no parts in it.

    An unresolved template (`={Partnumber}`) is not a part number.
    Those appear in `sch.components` on a live board, and treating
    one as a real MPN would send a reviewer looking for a datasheet
    that cannot exist.
    """
    if not isinstance(netlist_reply, dict):
        return []
    entries = netlist_reply.get("netlist")
    if not isinstance(entries, dict):
        return []

    seen, parts = set(), []
    for entry in entries.values():
        props = (entry or {}).get("props") if isinstance(entry, dict) else None
        if not isinstance(props, dict):
            continue
        part = str(props.get("Partnumber") or "").strip()
        if not part or part.startswith("=") or "{" in part:
            continue
        maker = str(props.get("Manufacturer") or "").strip()
        key = (maker.lower(), part.lower())
        if key in seen:
            continue
        seen.add(key)
        parts.append({
            "manufacturer": maker,
            "part_number": part,
            "designators": str(props.get("Designator") or "").strip(),
        })
    return parts


def register_easyeda_tools(mcp):
    """Register the EasyEDA-native tools.

    The tools live in this package's modules, one per subject; the
    last, review, builds the registries that name tools from the rest.
    """
    from . import audits, board, exports, library, projects, reads, review, schematic

    mcp = _OffLoop(mcp)
    tools: dict = {}
    tools.update(audits.register(mcp))
    tools.update(library.register(mcp))
    tools.update(exports.register(mcp))
    tools.update(projects.register(mcp))
    tools.update(schematic.register(mcp))
    tools.update(reads.register(mcp))
    tools.update(board.register(mcp))
    review.register(mcp, tools)
