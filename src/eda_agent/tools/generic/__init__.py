# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Generic primitive tools for Altium Designer MCP Server.

These primitives provide a thin, generic interface to Altium objects.
All intelligence lives in the Python/MCP side, the DelphiScript is just
a pass-through layer for object iteration, property access, and process execution.
"""

import difflib
import re
from typing import Any

from ...bridge import get_bridge
from ...lengths import BOARD_LENGTH_PROPERTIES, board_type
from ...scope import to_wire as scope_to_wire
from ...units import MILS_PER_MM, MM_PER_MIL, format_length

#: Every key ``sch_place_components`` reads from a placement dict.
#:
#: A KEY OUTSIDE THIS SET IS A CALLER MISTAKE AND MUST NOT BE IGNORED.
#: Dropping it silently is how a single typo became hours of debugging in
#: the field on 2026-09-21: ``source_library`` was passed instead of
#: ``library_path``, the field went missing, the Pascal received an empty
#: library path, and LoadComponentFromLibrary returned Nil -- reported as
#: ``LOAD_FAILED``, which names the LIBRARY. Four spellings of the path,
#: two sheets, an extracted .SchLib and the native Place Part dialog were
#: all tried against an error whose real cause was the key name, because
#: nothing anywhere said the field had not arrived.
#:
#: The tool's own arguments are already protected: an unknown top-level
#: argument is rejected by the schema. Only the contents of these dicts
#: were unchecked.
PLACEMENT_KEYS = frozenset(
    {
        "library_path",
        "lib_reference",
        "x",
        "y",
        "rotation",
        "designator",
        "footprint",
        "part_id",
    }
)


#: The keys a managed placement dict is read for.
MANAGED_PLACEMENT_KEYS = frozenset(
    {
        "design_item_id",
        "part_id",
        "x",
        "y",
        "rotation",
        "designator",
    }
)


def unknown_placement_keys(
    placements: list[dict[str, Any]],
    valid: frozenset[str] = PLACEMENT_KEYS,
) -> dict[str, str | None]:
    """``{unrecognised_key: nearest_valid_key_or_None}``.

    The suggestion matters more than the rejection: ``source_library``
    resolves to ``library_path`` and ``lib_ref`` to ``lib_reference``,
    which are exactly the two mistakes that have actually been made.
    """
    found: dict[str, str | None] = {}
    for item in placements:
        if not isinstance(item, dict):
            continue
        for key in item:
            if key in valid or key in found:
                continue
            near = difflib.get_close_matches(str(key), sorted(valid), n=1, cutoff=0.5)
            found[key] = near[0] if near else None
    return found


def _unknown_keys_refusal(
    placements: list[dict[str, Any]], valid: frozenset[str], consequence: str
) -> dict[str, Any] | None:
    """The reply for placement dicts with keys nothing reads, or None."""
    unknown = unknown_placement_keys(placements, valid)
    if not unknown:
        return None
    described = [
        f"{key!r}" + (f" (did you mean {near!r}?)" if near else "")
        for key, near in sorted(unknown.items())
    ]
    return {
        "error": "UNKNOWN_PLACEMENT_KEYS",
        "reason": (
            "placement dicts carry keys this tool does not read, and acting "
            f"on the rest would {consequence}: " + ", ".join(described)
        ),
        "valid_keys": sorted(valid),
        "placed": 0,
        "failed": 0,
        "total": len(placements),
    }


async def _focus_sheet(bridge: Any, document_path: str | None) -> dict[str, Any] | None:
    """Make ``document_path`` the active sheet; the reply if that failed.

    Placement lands on the active schematic, and a sheet just created is
    not focused, so without this the parts can land on another open one.
    """
    if not document_path:
        return None
    focus = await bridge.send_command_async(
        "application.set_active_document", {"file_path": document_path}
    )
    if isinstance(focus, dict) and not focus.get("success", True):
        return {
            "error": "FOCUS_FAILED",
            "reason": f"could not focus {document_path} before placement; "
            "aborting to avoid placing on the wrong sheet",
            "focus_result": focus,
            "placed": 0,
        }
    return None


#: How many components in one call count as "drawing a sheet" rather than
#: editing one. Four is the smallest group that is unmistakably a layout:
#: an IC with three passives around it.
_MANUAL_LAYOUT_BULK = 4

#: How many components already on the sheet still count as empty. Not zero,
#: because a sheet often carries a connector or a mounting hole placed
#: before the real work starts, and refusing there would be wrong.
_MANUAL_LAYOUT_EMPTY = 2


async def _refuse_manual_sheet_layout(
    bridge,
    n_placements: int,
    document_path: "str | None",
    allow_manual_layout: bool,
) -> "dict[str, Any] | None":
    """Refuse a bulk placement that is really a schematic being hand-drawn.

    An LLM asked to draw a schematic reaches for this tool and places
    parts one call at a time, then wires them segment by segment, which
    produces a netlist-correct sheet that reads like nothing a person
    would draw. sch_draw_template draws a planned block with the pin ends
    worked out and the wiring checked, so the refusal names it. Returns
    the refusal payload, or None to let the placement proceed.

    DOES NOT BLOCK THE TEMPLATE TOOL. ``sch_draw_template`` sends
    ``generic.place_sch_components_from_library`` directly, not through
    this tool, so the gate cannot cut off the path it is pointing at.

    Only fires on a BULK placement into an EMPTY sheet: adding parts to a
    sheet that already has work on it is ordinary editing, and one or two
    parts is never a layout. The count costs a round trip, so it is only
    asked for when the bulk threshold is already met.

    Fails OPEN. If the count cannot be read the placement goes ahead: a
    gate that blocks real work because an unrelated bridge call failed
    would be worse than the drawing it is trying to prevent.
    """
    if allow_manual_layout or n_placements < _MANUAL_LAYOUT_BULK:
        return None
    scope = f"doc:{document_path}" if document_path else "active_doc"
    try:
        counted = await bridge.send_command_async(
            "generic.get_object_count",
            {"object_type": "eSchComponent", "scope": scope_to_wire(scope), "filter": ""},
        )
    except Exception:  # noqa: BLE001 - fail open
        return None
    if not isinstance(counted, dict):
        return None
    existing = counted.get("count")
    if not isinstance(existing, int) or existing > _MANUAL_LAYOUT_EMPTY:
        return None
    return {
        "error": (
            f"refused: this places {n_placements} components onto a sheet "
            f"that has {existing}, which is a schematic being drawn by "
            f"hand, part by part. Draw a sheet from a template instead: "
            f"plan every part, wire, port and label on the grid, check it "
            f"with sch_preview_template and draw it with "
            f"sch_draw_template, which works out the pin ends and refuses "
            f"a short before wiring. To place these parts on their own "
            f"anyway, pass allow_manual_layout=true."
        ),
        "refused": True,
        "placed": 0,
        "use_instead": "sch_draw_template",
        "existing_components": existing,
    }


def typed_line_breaks(text: str, typed_breaks: bool = True) -> str:
    """A text frame's text with each typed backslash-n made a newline.

    A caller that cannot send a newline types the two characters instead.
    Only a text holding no real newline is converted: one that already has
    newlines was written with them, and its backslash-n is text (a path
    such as C:\\new\\board, a regex). The script stores backslash-n as sent.
    """
    if not typed_breaks or "\n" in text or "\r" in text:
        return text
    return text.replace("\\n", "\n")


_FILTER_NAME = re.compile(r"[A-Za-z0-9_.]+")
# Name, operator, value. The operator is the first = ! < > or ~ (names hold
# none), as the script's FilterOpPos reads it; a lone '!' is no operator.
_FILTER_COND = re.compile(r"([^=!<>~]*)(!=|!~|<=|>=|=|<|>|~)(.*)", re.DOTALL)


def _names(value: Any) -> Any:
    """A list of property names as the wire takes it: comma-separated."""
    if isinstance(value, (list, tuple)):
        return ",".join(str(v).strip() for v in value)
    return value


def _assignments(value: Any) -> Any:
    """Property assignments as the wire takes them: ``Name=Value`` pairs
    joined by ``|``. A dict or a list of pairs is accepted too. Names go
    to Altium as written: UseTTFonts on board text is written by the
    script, which reads each text's kind."""

    def text(v: Any) -> str:
        return ("true" if v else "false") if isinstance(v, bool) else str(v)

    if isinstance(value, dict):
        value = "|".join(f"{k}={text(v)}" for k, v in value.items())
    elif isinstance(value, (list, tuple)):
        value = "|".join(str(v) for v in value)
    return value


def _literal_wildcard_note(filt: str) -> str:
    """A note for a filter whose ``=`` value holds * or ?: that matches
    the text as written. A pattern is written with ``~``."""
    for cond in str(filt or "").split("|"):
        m = re.match(r"\s*([A-Za-z0-9_.]+)\s*=\s*(.*)$", cond)
        if m and re.search(r"[*?]", m.group(2)):
            return (
                f"{m.group(1)}={m.group(2)} matches that text exactly; "
                f"for a pattern write {m.group(1)}~{m.group(2)}"
            )
    return ""


def _mm_properties(properties: str, object_type: str) -> tuple[str, dict[str, tuple[str, bool]]]:
    """A board property asked for with _mm (X_mm, Width_mm) is the mil
    property read in millimetres. Returns the names to ask Altium for and,
    for each _mm name, its property and whether that was asked for too."""
    if not board_type(object_type):
        return properties, {}
    names = [n.strip() for n in str(properties).split(",") if n.strip()]
    plain = {n.lower() for n in names if not n.lower().endswith("_mm")}
    wanted: list[str] = []
    in_mm: dict[str, tuple[str, bool]] = {}
    for n in names:
        if n.lower().endswith("_mm") and len(n) > 3:
            stem = n[:-3]
            in_mm[n] = (stem, stem.lower() in plain)
            n = stem
        if n.lower() not in {w.lower() for w in wanted}:
            wanted.append(n)
    return ",".join(wanted), in_mm


def _mm_values(result: dict, in_mm: dict[str, tuple[str, bool]]) -> None:
    """Each object's _mm properties from its mil values, to 10 nm."""
    for obj in result.get("objects") or []:
        if not isinstance(obj, dict):
            continue
        for name, (stem, keep) in in_mm.items():
            value = obj.get(stem)
            try:
                obj[name] = round(float(value) * MM_PER_MIL, 5)
            except (TypeError, ValueError):
                obj[name] = value
            if not keep:
                obj.pop(stem, None)


#: A board length named with its unit in a set: Y_mm, Width_mils.
_LENGTH_WITH_UNIT = re.compile(r"^(?P<stem>.+)_(?P<unit>mm|mils|mil)$", re.IGNORECASE)
_BOARD_LENGTHS = {name.lower(): name for name in BOARD_LENGTH_PROPERTIES}


def _set_in_mils(set_str: str, object_type: str) -> tuple[str, str]:
    """``set_str`` with each board length named with its unit (Y_mm=44.55,
    Width_mils=10) written by Altium's own name, in mils (Y=1753.937008),
    as obj_query reads it (#444); and why it cannot be, or ''. A plain
    name and a schematic set go as given."""
    if not board_type(object_type):
        return set_str, ""
    out, seen = [], set()
    for part in str(set_str).split("|"):
        name, eq, value = part.partition("=")
        m = _LENGTH_WITH_UNIT.match(name.strip()) if eq else None
        prop = _BOARD_LENGTHS.get((m.group("stem") if m else name.strip()).lower())
        if m and prop is None:
            return set_str, (
                f"{name.strip()}: {m.group('stem')} is not a board length "
                f"Altium takes in mils; give it by its own name"
            )
        if m:
            try:
                mils = float(value.strip())
                if m.group("unit").lower() == "mm":
                    mils *= MILS_PER_MM
                part = f"{prop}={format_length(mils)}"
            except ValueError:
                return set_str, f"{name.strip()}={value.strip()} is not a number"
        if prop is not None:
            if prop in seen:
                return set_str, f"{prop} is given twice"
            seen.add(prop)
        out.append(part)
    return "|".join(out), ""


def _merge_items(items: Any, shared: dict[str, Any]) -> Any:
    """The items of a list call with the arguments given beside them;
    an item's own value wins. A refusal dict when items is not a list of
    dicts."""
    if not isinstance(items, list) or not items:
        return {"ok": False, "reason": "items must be a non-empty list of argument dicts"}
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            return {
                "ok": False,
                "reason": f"items[{i}] is not a dict of arguments; nothing was sent",
            }
    return [{**shared, **item} for item in items]


def filter_problem(filt: str) -> str:
    """The first condition of ``filt`` that is not Name<op>Value, or ''.

    A filter is conditions joined by ``|`` and nothing else, each Name=Value,
    Name!=Value, a numeric Name<Value, >, <=, >=, or a wildcard Name~pattern /
    Name!~pattern (* any run, ? one character, case ignored). The script used to skip
    a condition it could not parse, which emptied the filter: obj_delete
    given an Altium query expression removed every track on a board and
    reported success. The script now refuses such a filter too; this says
    so before anything is sent.
    """
    for cond in str(filt or "").split("|"):
        if not cond.strip():
            continue
        m = _FILTER_COND.fullmatch(cond)
        if not m or not _FILTER_NAME.fullmatch(m.group(1)):
            return cond
    return ""


def bad_filter(cond: str, **extra: Any) -> dict[str, Any]:
    """The refusal for a filter condition that is not Name=Value."""
    hint = ""
    if _FILTER_NAME.fullmatch(cond.strip()):
        hint = f" For a true/false property write {cond.strip()}=true."
    return {
        "error": f'Filter condition "{cond}" is not Name=Value. A filter is '
        "Name=Value conditions joined by |, each matched exactly, "
        "a number property as a number "
        "(also Name!=Value, Name<Value, >, <=, >= on numbers, and "
        "Name~pattern / Name!~pattern with * and ? wildcards); Altium "
        "query expressions (OnLayer(...), Or, And) and bare names are "
        f"not understood.{hint} Nothing was sent.",
        **extra,
    }


def _mark_erc_page(result: Any) -> Any:
    """Say plainly when an ERC list is only part of the violations.

    The list used to stop at 100 with nothing on the reply to say so: 240
    violations came back as violation_count 240 and 100 entries. A script
    from before 2026.10.21 sends no ``returned`` and ignores ``offset``,
    so the page is worked out here from what it did send.
    """
    if not isinstance(result, dict) or "violation_count" not in result:
        return result
    items = result.get("violations")
    if not isinstance(items, list):
        return result
    if "returned" not in result:
        result["returned"] = len(items)
        result["truncated"] = len(items) < int(result["violation_count"] or 0)
    if result.get("truncated"):
        result["warning"] = (
            f"{result['returned']} of {result['violation_count']} violations "
            "returned. Pass limit=0 for all of them, or offset=next_offset "
            "for the next page."
        )
    return result


#: What a sheet left unsaved and open can still get wrong.
_STALE_UNTIL_REOPENED = (
    "Until this sheet is saved, closed and opened again, a compile or ERC "
    "can still judge it by what it held before."
)

#: The reply of a tool told not to save and reopen.
_NOT_REOPENED = {
    "done": False,
    "saved": False,
    "reason": "reopen=False",
    "until_reopened": _STALE_UNTIL_REOPENED,
}


async def _reopen_sheet(bridge) -> dict[str, Any]:
    """Save, close and reopen the active sheet, and bring it back to front.

    A sheet that was not written is left open as it is: a save Altium
    declined reads ``saved`` false, and closing then would lose the work.
    (With the Saving switch off the save command is refused, which ends
    here the same way.)

    MEASURED on AD 26.11: after a sheet size change the ERC still judged
    the sheet against its old frame ("Off sheet Net Label PROBE at
    6000mil,9500mil" on an A3 sheet that had been A4), through saves and
    forced recompiles, until the document was closed and opened again.
    A demo run then switched the check off to get a clean ERC.
    """
    from ...bridge.exceptions import AltiumError

    try:
        active = await bridge.send_command_async("application.get_active_document", {})
        path = str((active or {}).get("file_path") or "") if isinstance(active, dict) else ""
        if not path.lower().endswith(".schdoc"):
            return {"done": False, "reason": "the active document is not a saved sheet"}
        saved = await bridge.send_command_async(
            "application.save_document", {"file_path": path}, timeout=60
        )
        if isinstance(saved, dict) and saved.get("saved") is False:
            return {
                "done": False,
                "file_path": path,
                "saved": False,
                "reason": str(saved.get("reason") or "the sheet was not written"),
                "until_reopened": _STALE_UNTIL_REOPENED,
            }
        await bridge.send_command_async(
            "application.close_document", {"file_path": path}, timeout=60
        )
        await bridge.send_command_async(
            "application.run_process",
            {
                "process_name": "WorkspaceManager:OpenObject",
                "parameters": f"ObjectKind=Document|FileName={path}",
            },
        )
        await bridge.send_command_async("application.set_active_document", {"file_path": path})
        return {
            "done": True,
            "file_path": path,
            "saved": True,
            "why": "Altium's ERC keeps a sheet's old frame until it is reopened",
        }
    except AltiumError as exc:
        return {"done": False, "reason": str(exc)}


#: Schematic editor preferences: argument name to Altium's.
_SCH_EDITOR_OPTIONS = {
    "snap_to_electrical_grid": "SnapToHotSpot",
    "electrical_grid_distance": "HotSpotGridDistance",
    "drag_orthogonal": "MaintainOrthogonal",
    "components_cut_wires": "ComponentsCutWires",
    "optimize_wires": "OptimizePolylines",
    "single_slash_negation": "SingleSlashNegation",
    "convert_special_strings": "ConvertSpecialStrings",
    "mark_manual_parameters": "MarkManualParameters",
    "show_pin_direction": "ShowPinDirection",
    "auto_zoom": "AutoZoom",
    "click_clears_selection": "ClickClearsSelection",
    "double_click_runs_inspector": "DoubleClickRunsInspector",
    "undo_levels": "UndoRedoStackSize",
    "pin_name_margin": "PinNameMargin",
    "pin_number_margin": "PinNumberMargin",
    "multi_part_naming": "MultiPartNamingMethod",
    "increment_primary": "StringIncA",
    "increment_secondary": "StringIncB",
    "power_ground_name": "DefaultPowerGndName",
    "signal_ground_name": "DefaultSignalGndName",
    "earth_name": "DefaultEarthName",
    "expand_designators": "ExpandComponentDesignators",
    "expand_net_labels": "ExpandNetLabelsText",
    "expand_ports": "ExpandPortsName",
    "expand_sheet_number": "ExpandSheetNumber",
    "expand_document_number": "ExpandDocumentNumber",
    "watermark_read_only_sheets": "WatermarkReadOnlySheet",
    "always_drag": "AlwaysDrag",
    "use_printer_fonts": "DisplayPrinterFonts",
    "default_template": "DefaultTemplateFileName",
    "increment_drops_leading_zero": "StringIncRemoveLeadingZero",
    "ctrl_double_click_goes_down": "CtrlDbleClickGoesDown",
    "confirm_selection_memory_clear": "ConfirmSelectionMemoryClear",
    "allow_device_sheet_editing": "AllowDeviceSheetEditing",
    "watermark_device_sheets": "WatermarkDeviceSheet",
    "dot_grid": "VisibleGridStyle",
    "cutter_grid_multiple": "CutterGridSizeMultiple",
    "cutter_fixed_length": "CutterFixedLength",
    "physical_view_dim_level": "PhysicalViewDimLevel",
}

#: The schematic options given in mils (Altium keeps 10000 to the mil).
_SCH_MARGINS = ("pin_name_margin", "pin_number_margin", "cutter_fixed_length")

#: Measured on AD 26.11: on a port both read
#: back at once, then the saved and reopened sheet had OverrideDisplayString
#: empty and HarnessColor at its default; AutoSize kept.
_PORT_FIELDS_DO_NOT_SAVE = (
    "OverrideDisplayString and HarnessColor read back on the port now, but do "
    "not survive saving and reopening the sheet (AD 26.11). AutoSize does."
)

#: Measured 2026-11-06 on a SchLib symbol and on a sheet.
_PARAMETER_LOCK_DOES_NOT_SAVE = (
    "GraphicallyLocked reads back on the parameter now, but does not survive "
    "saving and reopening the document (AD 26.11). ShowName and Autoposition "
    "do."
)


async def _send_rule_aware(tool: str, object_types: list[str], params: dict[str, Any], run) -> Any:
    """Run a generic write (``run()``); one that touches design rules logs
    what it changed, the same as the rule tools, so a DRC can list it."""
    from ...export.drc_rules import is_rule_type, logged_rule_edit

    if not any(is_rule_type(t) for t in object_types):
        return await run()
    return await logged_rule_edit(get_bridge(), tool, params, run)


def _hex_to_bgr(colour: str) -> int | None:
    """ "#RRGGBB" as Altium's packed blue-green-red integer; None if malformed."""
    hexpart = colour.strip().lstrip("#")
    if len(hexpart) != 6 or any(c not in "0123456789abcdefABCDEF" for c in hexpart):
        return None
    r_, g_, b_ = (int(hexpart[i : i + 2], 16) for i in (0, 2, 4))
    return r_ | (g_ << 8) | (b_ << 16)


def _bgr_to_hex(bgr: Any) -> Any:
    """Altium's packed blue-green-red integer as "#RRGGBB"; else unchanged."""
    if not isinstance(bgr, int) or isinstance(bgr, bool) or not 0 <= bgr <= 0xFFFFFF:
        return bgr
    return f"#{bgr & 0xFF:02X}{(bgr >> 8) & 0xFF:02X}{(bgr >> 16) & 0xFF:02X}"


def _cursor_to_view_centre() -> bool:
    """Put Altium's 3D cursor on the middle of its view, where the 2D fit
    put the footprint. True when the view was found and told.

    In 3D, Zoom All frames the footprint together with Altium's 3D cursor,
    which follows the mouse: with the mouse elsewhere the fit took in empty
    space and a footprint came out a few pixels wide. A mouse move is
    posted to the view itself, so the user's pointer, the window order and
    the foreground are left alone; nothing is sent with UI automation off.
    """
    import ctypes
    from ctypes import wintypes

    from ...ui import menu, windows
    from ..uiauto import _altium_pid

    pid, problem = _altium_pid()
    if problem is not None or not windows.automation_enabled():
        return False
    frame = menu.frame(pid)
    if frame is None:
        return False
    user32 = ctypes.windll.user32
    found: list[tuple[int, int]] = []
    callback = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd, _):
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, name, 64)
        if name.value == "View_Graphical" and user32.IsWindowVisible(hwnd):
            rect = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rect))
            found.append((rect.right * rect.bottom, hwnd))
        return True

    user32.EnumChildWindows(frame.hwnd, callback(visit), 0)
    if not found:
        return False
    view = max(found)[1]
    rect = wintypes.RECT()
    user32.GetClientRect(view, ctypes.byref(rect))
    x, y = rect.right // 2, rect.bottom // 2
    for dx in (0, 1):  # a move, as Altium sees one
        user32.PostMessageW(view, 0x0200, 0, ((y & 0xFFFF) << 16) | ((x + dx) & 0xFFFF))
    return True


# A Rule parameter's fields are joined by '|'. Altium swaps '|' and U+00A6
# in the value on save and load (measured on AD 25: a value written with
# U+00A6 reads back with '|' after a reopen), so neither may appear inside
# a field. Escaped so the source stays ASCII.
RULE_FIELD_SEPARATOR = "|"
FILE_FIELD_SEPARATOR = "\u00a6"


def rule_text(rule: Any, label: str) -> tuple[str, str]:
    """A Rule parameter's value from its fields, e.g. {"RULEKIND":
    "Clearance", "GAP": "10mil"}: names upper-cased, ``KEY=VALUE`` joined
    by '|'. Returns (value, error); on an error the value is empty."""
    if not isinstance(rule, dict) or not rule:
        return "", f"{label} must be a non-empty object"
    keys = [str(k).strip().upper() for k in rule]
    if "RULEKIND" not in keys:
        return "", (f"{label} needs RULEKIND, e.g. Length, MatchedLengths, Clearance or SupplyNets")
    if len(set(keys)) != len(keys):
        return "", f"{label} names a field twice"
    parts = []
    for key, (_, val) in zip(keys, rule.items(), strict=True):
        val = str(val)
        if (
            not key
            or any(c in key for c in "=|" + FILE_FIELD_SEPARATOR)
            or any(c in val for c in "|" + FILE_FIELD_SEPARATOR)
        ):
            return "", (
                f"{label} {key!r}: a field name "
                "must be non-empty without '=', and neither may "
                "hold '|' or U+00A6, which separate the fields"
            )
        parts.append(f"{key}={val}")
    return RULE_FIELD_SEPARATOR.join(parts), ""


def rule_fields(value: Any) -> dict[str, str]:
    """The fields of a rule record (``KEY=VALUE`` joined by '|', or by
    U+00A6 as a saved file holds them); empty when it is not one."""
    text = str(value or "").replace(FILE_FIELD_SEPARATOR, RULE_FIELD_SEPARATOR)
    fields: dict[str, str] = {}
    for part in text.split(RULE_FIELD_SEPARATOR):
        key, eq, val = part.partition("=")
        if eq and key.strip():
            fields[key.strip().upper()] = val
    return fields if "RULEKIND" in fields else {}


def _rule_row(row: Any) -> None:
    """A sheet rule parameter gets its parsed ``rule_fields``."""
    if not isinstance(row, dict):
        return
    fields = rule_fields(row.get("value"))
    if fields and (row.get("rule") or str(row.get("name", "")).lower() == "rule"):
        row["rule_fields"] = fields


def _add_rule_fields(reply: Any) -> None:
    """Each sheet rule in a parameter list gets its ``rule_fields``, and
    each parameter its ``index`` when an older script sent none."""
    rows = reply.get("parameters") if isinstance(reply, dict) else None
    if not isinstance(rows, list):
        return
    for i, row in enumerate(rows):
        if isinstance(row, dict):
            row.setdefault("index", i)
            _rule_row(row)


def directive_parameter_fields(
    parameter_list: list[dict[str, Any]] | None,
    name: str | None,
) -> tuple[dict[str, str], str]:
    """The request fields for a directive's parameters given as a list:
    ``param_count`` and ``param_name_<i>``, ``param_value_<i>``,
    ``param_hidden_<i>``, plus ``set_name``. Indexed fields carry a value
    that holds '=' or '|' and a name that repeats. Returns (fields, error);
    on an error the fields are empty and nothing is to be sent."""
    fields: dict[str, str] = {}
    if name is not None:
        name = str(name).strip()
        if not name:
            return {}, "name, when given, must not be empty"
        fields["set_name"] = name
    if parameter_list is None:
        return fields, ""
    if not isinstance(parameter_list, list) or not parameter_list:
        return {}, "parameter_list must be a non-empty list"
    if len(parameter_list) > 64:
        return {}, "parameter_list holds at most 64 parameters"
    for i, item in enumerate(parameter_list):
        if not isinstance(item, dict):
            return {}, f"parameter_list[{i}] must be an object"
        rule = item.get("rule")
        pname = str(item.get("name", "Rule" if rule is not None else "")).strip()
        if not pname:
            return {}, f"parameter_list[{i}] needs a name"
        if rule is not None:
            if "value" in item:
                return {}, f"parameter_list[{i}]: give value or rule, not both"
            value, error = rule_text(rule, f"parameter_list[{i}].rule")
            if error:
                return {}, error
        else:
            value = str(item.get("value", ""))
        fields[f"param_name_{i}"] = pname
        fields[f"param_value_{i}"] = value
        if item.get("hidden"):
            fields[f"param_hidden_{i}"] = "true"
    fields["param_count"] = str(len(parameter_list))
    return fields, ""


#: What a server template does to the sheet's parameters, in the order of
#: Altium's TTemplateUpdateAction (0 to 3).
TEMPLATE_PARAMETER_ACTIONS = ("none", "add_new", "override_all", "auto")

_TEMPLATE_GUID = re.compile(r"[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}")


def template_guid(value: Any) -> str | None:
    """A vault or revision GUID as Altium writes it (8-4-4-4-12 hex digits,
    upper case, no braces), or None when ``value`` is not one. Case and
    braces round it are forgiven; nothing else reaches the server call."""
    text = str(value or "").strip().upper()
    if len(text) >= 2 and text[0] == "{" and text[-1] == "}":
        text = text[1:-1]
    return text if _TEMPLATE_GUID.fullmatch(text) else None


_READONLY_PCB_PROPS = frozenset(
    {
        "Poured",
        "PourIndex",
        "ObjectId",
        "Descriptor",
        "DetailString",
        "DRCError",
        "UniqueID",
        "UniqueId",
        "IsElectricalPrim",
        "InComponent",
        "Component",
        "InPolygon",
        "IsRedundant",
        "TopShapeName",
        "IsTestpoint_Top",
        "IsTestpoint_Bottom",
        "IsAssyTestpoint_Top",
        "IsAssyTestpoint_Bottom",
        "BoundsLeft",
        "BoundsBottom",
        "BoundsRight",
        "BoundsTop",
        "Identifier",
    }
)

_PCB_OBJECT_TYPES = frozenset(
    {
        "etrackobject",
        "track",
        "epadobject",
        "pad",
        "eviaobject",
        "via",
        "earcobject",
        "arc",
        "efillobject",
        "fill",
        "epolyobject",
        "poly",
        "polygon",
        "eregionobject",
        "region",
        "etextobject",
        "pcbtext",
        "ecomponentobject",
        "component",
        "ecomponentbodyobject",
        "componentbody",
        "edimensionobject",
        "dimension",
        "eroomobject",
        "room",
    }
)


def _readonly_pcb_modify(object_type: str, assignments: str) -> str:
    """Refuse known read-only PCB properties before any batch item mutates."""
    if object_type.strip().lower() not in _PCB_OBJECT_TYPES:
        return ""
    for a in assignments.split("|"):
        prop = a.partition("=")[0].strip()
        if prop in _READONLY_PCB_PROPS:
            if prop == "Poured":
                return "Poured is read-only on polygons; use pcb_repour_polygons instead"
            return f"{prop} is read-only on PCB objects and cannot be modified"
    return ""


def _modify_preflight_failure(operations: list, index: int, reason: str) -> dict:
    return {
        "success": False,
        "ok": False,
        "error": "UNSUPPORTED_PROPERTY",
        "reason": reason,
        "stage": "preflight",
        "partial": False,
        "rollback_performed": False,
        "operations_processed": 0,
        "operations_failed": 1,
        "operations_skipped": len(operations) - 1,
        "total_matched": 0,
        "results": [
            {
                "index": i,
                "status": "failed" if i == index else "skipped",
                "committed": False,
                "matched": 0,
                "note": reason if i == index else "batch_preflight_failed",
            }
            for i in range(len(operations))
        ],
    }


def register_generic_tools(mcp):
    """Register generic primitive tools with the MCP server.

    The tools live in this package's modules, one per subject.
    """
    from . import components, drawing, erc, harness, objects, sheets

    objects.register(mcp)
    harness.register(mcp)
    drawing.register(mcp)
    components.register(mcp)
    erc.register(mcp)
    sheets.register(mcp)


# Schematic power ports, net labels, and free text are placed via the
# dedicated handlers place_power_port / place_net_label / place_note.


#: Power port styles the bridge draws (Utils.pas IsPowerPortStyle).
POWER_PORT_STYLES = ("circle", "arrow", "bar", "wave", "gnd_power", "gnd_signal", "gnd_earth")

#: Sheet sizes generic.set_sheet_size can set (the OrCAD set it cannot).
_SHEET_STYLES_SETTABLE = frozenset(
    {"A4", "A3", "A2", "A1", "A0", "A", "B", "C", "D", "E", "LETTER", "LEGAL", "TABLOID"}
)


def _outside_sheet_report(frame: dict, Box, fit_report, limit: int) -> dict:
    """Outside-the-sheet verdict from a generic.get_sheet_frame reply.

    The title block is the template's graphics in the bottom-right quarter of
    the frame; without a template, Altium's standard block is assumed when
    the title block is on."""
    fx, fy = float(frame["frame_x"]), float(frame["frame_y"])
    boxes = []
    for o in frame.get("objects") or []:
        x1, y1, x2, y2 = o["bbox"]
        kind = str(o.get("type", ""))
        if kind == "parameter":  # a document field, never drawn at 0,0
            continue
        boxes.append(
            Box(kind, o.get("label", ""), min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
        )
    title = None
    corner = [
        b
        for b in frame.get("template_boxes") or []
        if min(b[0], b[2]) > fx / 2 and max(b[1], b[3]) < fy / 2
    ]
    if corner:
        tx1 = min(min(b[0], b[2]) for b in corner)
        ty2 = max(max(b[1], b[3]) for b in corner)
        title = (fx - tx1, ty2)
    elif frame.get("title_block_on", True):
        from eda_agent.design.sheet_fit import DEFAULT_TITLE_BLOCK

        title = DEFAULT_TITLE_BLOCK
    style_names = [
        "A4",
        "A3",
        "A2",
        "A1",
        "A0",
        "A",
        "B",
        "C",
        "D",
        "E",
        "LETTER",
        "LEGAL",
        "TABLOID",
        "ORCADA",
        "ORCADB",
        "ORCADC",
        "ORCADD",
        "ORCADE",
    ]
    style = int(frame.get("sheet_style", 0) or 0)
    size = (
        "CUSTOM"
        if frame.get("use_custom")
        else (style_names[style] if 0 <= style < len(style_names) else "CUSTOM")
    )
    report = fit_report(boxes, size, frame=(fx, fy), title_block=title)
    report["outside"] = report["outside"][:limit]
    if report.get("verdict") == "enlarge" and frame.get("template"):
        from eda_agent.design.sheet_fit import template_for_size

        report["to_template"] = template_for_size(frame["template"], report["to_size"])
        if not report["to_template"]:
            report["template_note"] = (
                f"no {report['to_size']} template of the same family was "
                f"found beside {frame['template']}"
            )
    return {
        "ok": True,
        "file_path": frame.get("file_path", ""),
        "template": frame.get("template", ""),
        "objects": len(boxes),
        "title_block": list(title) if title else None,
        "truncated": bool(frame.get("truncated")),
        **report,
    }
