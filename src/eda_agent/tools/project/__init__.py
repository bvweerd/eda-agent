# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Project management tools for Altium Designer MCP Server."""

import re
from pathlib import PureWindowsPath
from typing import Any

from ...ui import change_order


def _rows(result: Any, key: str) -> list:
    if isinstance(result, dict):
        inner = result.get("result", result)
        if isinstance(inner, dict):
            rows = inner.get(key)
            return rows if isinstance(rows, list) else []
    return []


def _removal_params(args: dict) -> dict[str, str] | None:
    """proj_remove_document's bridge parameters for one list item; None
    when the item keeps its removal unsaved, which runs on its own."""
    if args.get("save_project") is False or not args.get("document_path"):
        return None
    params = {"document_path": args["document_path"]}
    if args.get("project_path"):
        params["project_path"] = args["project_path"]
    return params


async def _pair_names(bridge) -> set:
    try:
        pairs = await bridge.send_command_async("pcb.get_differential_pairs", {}, timeout=30.0)
    except Exception:  # noqa: BLE001 - no board yet
        return set()
    return {
        str(p.get("name")) for p in _rows(pairs, "pairs") if isinstance(p, dict) and p.get("name")
    }


def _record_change_order(result, driven) -> list[str]:
    """Put what was done to the change order on the reply, with the lines
    that failed and the raw rows moved out of the way; the failed lines."""
    if not isinstance(result, dict) or driven is None:
        return []
    failed = change_order.failed_lines(driven)
    rows = driven.pop("read", None)
    filtered = driven.pop("read_filtered", None)
    if filtered:
        driven["failed_lines"] = failed
        driven["failed_lines_note"] = (
            "read from the dialog by OCR with Only Show Errors ticked: the "
            "rows that fit in the dialog, a long line sometimes split in "
            "two, names with 0/O and 1/l slips"
        )
    elif rows is not None:
        driven["failed_lines"] = None
        driven["failed_lines_note"] = (
            "Only Show Errors could not be ticked, so which lines failed was not read"
        )
    result["change_order"] = driven
    return failed


async def _footprint_source(bridge, designator: str) -> dict:
    """Where Altium looks for a part's current footprint: the library each
    of its datafiles names and the path it resolves to ('' when none)."""
    try:
        reply = await bridge.send_command_async(
            "project.component_models", {"designator": designator, "limit": "1"}, timeout=180.0
        )
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return {"footprint_source_error": str(exc)}
    for part in _rows(reply, "parts"):
        models = part.get("models") if isinstance(part, dict) else None
        for model in models or []:
            if (
                isinstance(model, dict)
                and model.get("current")
                and str(model.get("type", "")).upper() == "PCBLIB"
            ):
                if model.get("integrated"):
                    return {"footprint_source": [{"integrated": True}]}
                return {
                    "footprint_source": [
                        {"library": f.get("library", ""), "found_at": f.get("found_at", "")}
                        for f in model.get("datafiles") or []
                        if isinstance(f, dict)
                    ]
                }
    return {}


def _signal(name: str) -> str:
    """An entry or port name as it connects: Repeat(X) is X, case aside."""
    m = re.fullmatch(r"\s*repeat\s*\(\s*([^,()]+?)\s*\)\s*", name or "", re.IGNORECASE)
    return (m.group(1) if m else (name or "")).strip().upper()


def _direction(io: str) -> str:
    """input, output or '' for anything that does not conflict."""
    io = (io or "").strip().lower()
    return io if io in ("input", "output") else ""


def _channel_copy(sym: dict, siblings: list) -> bool:
    """A compiled channel of a Repeat() symbol after the first: Altium
    gives it only the Repeat() entries, the first channel carries all."""
    names = {str(e.get("name", "")) for e in sym.get("entries") or []}
    if not names or any(_signal(n) == n.strip().upper() for n in names):
        return False
    return any(
        s is not sym
        and str(s.get("file", "")).lower() == str(sym.get("file", "")).lower()
        and names < {str(e.get("name", "")) for e in s.get("entries") or []}
        for s in siblings
    )


def _harness_member_of(sig: str, other: dict) -> bool:
    """A harness member and its harness on the other side match.

    The compiled entries of a signal harness come one per member,
    HARNESS.MEMBER, while the child sheet may offer the harness port
    alone, and the other way round.
    """
    if "." in sig and sig.split(".", 1)[0] in other:
        return True
    return any(k.startswith(sig + ".") for k in other)


def _place_key(path: str, x: Any, y: Any) -> tuple | None:
    """A sheet entry's place: its sheet's file name and x / y in mils."""
    try:
        return (PureWindowsPath(str(path)).name.lower(), round(float(x), 1), round(float(y), 1))
    except (TypeError, ValueError):
        return None


def _own_names(placed: list, field: str) -> dict:
    """Schematic objects read with obj_query (``_doc``, ``field``,
    Location.X, Location.Y) by place."""
    names = {}
    for row in placed:
        if isinstance(row, dict) and row.get(field):
            key = _place_key(row.get("_doc", ""), row.get("Location.X"), row.get("Location.Y"))
            if key:
                names[key] = str(row[field])
    return names


def name_entries(sheets: list, placed: list) -> int:
    """Give each compiled sheet entry its own name from the sheet.

    A compiled entry carries no name of its own: Altium hands it the
    name of the net at it, so an entry SYS wired to V_SYS read as V_SYS
    and was matched against the child's ports by that. ``placed`` are
    the schematic entries (``_doc``, Name, Location.X, Location.Y); an
    entry at the same place on the same sheet takes that Name, and its
    ``net`` keeps the net's. Returns how many entries were named.
    """
    names = _own_names(placed, "Name")
    named = 0
    for sheet in sheets:
        if not isinstance(sheet, dict):
            continue
        for sym in sheet.get("sheet_symbols") or []:
            for entry in (sym.get("entries") or []) if isinstance(sym, dict) else []:
                key = _place_key(sheet.get("file", ""), entry.get("x"), entry.get("y"))
                own = names.get(key) if key else None
                if own:
                    entry["name"] = own
                    named += 1
    return named


# The net items whose compiled text is the net's name rather than the
# object's own: the schematic type and the member holding its text.
OWN_TEXT = {"power_objects": ("ePowerObject", "Text"), "sheet_entries": ("eSheetEntry", "Name")}


def own_texts(nets: list, key: str, placed: list) -> int:
    """Put each net item's own text from the sheet in its ``text``.

    The compiled power object and sheet entry carry the net's name, so
    a +3V3_AON power port on a net a 3V3_UF label names read 3V3_UF, and
    a port that disagrees with its net could not be seen. An item at the
    same place on the same sheet as one of ``placed`` takes its text;
    the net's name stays in the net's ``net``. Returns how many changed.
    """
    names = _own_names(placed, OWN_TEXT[key][1])
    changed = 0
    for net in nets:
        for item in (net.get(key) or []) if isinstance(net, dict) else []:
            if not isinstance(item, dict):
                continue
            place = _place_key(item.get("sheet", ""), item.get("x"), item.get("y"))
            own = names.get(place) if place else None
            if own is not None and own != item.get("text"):
                item["text"] = own
                changed += 1
    return changed


def hierarchy_problems(sheets: list, top: str = "") -> list[dict]:
    """What does not join up in a compiled hierarchy: dangling symbols,
    entries and ports without a partner, opposite directions, orphans."""
    by_file = {str(s.get("file", "")).lower(): s for s in sheets if isinstance(s, dict)}
    problems: list[dict] = []
    for sheet in by_file.values():
        name = sheet.get("file", "")
        if not sheet.get("parents") and name.lower() != top.lower():
            problems.append({"kind": "orphan_sheet", "sheet": name})
        symbols = sheet.get("sheet_symbols") or []
        for sym in symbols:
            if _channel_copy(sym, symbols):
                continue
            where = {
                "sheet": name,
                "sheet_symbol": sym.get("sheet_name", ""),
                "file": sym.get("file", ""),
            }
            child = by_file.get(str(sym.get("file", "")).lower())
            if child is None or sym.get("child_sheets") == 0:
                problems.append({"kind": "missing_child", **where})
                continue
            ports = {_signal(p.get("name", "")): p for p in child.get("ports") or []}
            entries = {_signal(e.get("name", "")): e for e in sym.get("entries") or []}
            for sig in sorted(set(entries) - set(ports)):
                if _harness_member_of(sig, ports):
                    continue
                problems.append({"kind": "entry_without_port", "name": sig, **where})
            for sig in sorted(set(ports) - set(entries)):
                if _harness_member_of(sig, entries):
                    continue
                problems.append({"kind": "port_without_entry", "name": sig, **where})
            for sig in sorted(set(entries) & set(ports)):
                a = _direction(entries[sig].get("io", ""))
                b = _direction(ports[sig].get("io", ""))
                if a and b and a != b:
                    problems.append(
                        {
                            "kind": "direction_conflict",
                            "name": sig,
                            "entry_io": a,
                            "port_io": b,
                            **where,
                        }
                    )
    return problems


async def _after_sync(bridge, pairs_before: set, failed: list[str] = ()) -> dict:
    """What a schematic-to-board sync left undone, read from both sides."""
    bom = await bridge.send_command_async("project.get_bom", {"limit": "100000"})
    board = await bridge.send_command_async("pcb.get_components", {})
    sch = {
        str(c.get("designator")): str(c.get("footprint") or "")
        for c in _rows(bom, "components")
        if isinstance(c, dict)
    }
    pcb = {
        str(c.get("designator")): str(c.get("footprint") or "")
        for c in _rows(board, "components")
        if isinstance(c, dict)
    }
    mismatch = [
        {"designator": d, "schematic": fp, "board": pcb[d]}
        for d, fp in sorted(sch.items())
        if d in pcb and fp and pcb[d] and fp.lower() != pcb[d].lower()
    ]
    for row in mismatch:
        line = change_order.failure_for(row["schematic"], list(failed), row["designator"])
        if line:
            row["eco_line"] = line
            if change_order.says_not_found(line):
                row.update(await _footprint_source(bridge, row["designator"]))
    missing = sorted(d for d in sch if d not in pcb)
    removed = sorted(pairs_before - await _pair_names(bridge))
    out: dict[str, Any] = {
        "footprint_mismatch": mismatch,
        "missing_on_board": missing,
        "diff_pairs_removed": removed,
    }
    problems = []
    on_both = sorted(d for d in sch if d in pcb)
    if on_both:
        from ...core.eco_verify import verify_eco

        pins = await bridge.send_command_async(
            "project.get_connectivity_batch", {"designators": "~~".join(on_both)}
        )
        pads = await bridge.send_command_async("pcb.get_pad_properties", {})
        nets = verify_eco(_rows(pins, "components"), _rows(pads, "pads"))
        out["pad_nets"] = nets
        if nets["unbound_count"] or nets["mismatched_count"]:
            problems.append(
                f"{nets['unbound_count']} pad(s) have no net and "
                f"{nets['mismatched_count']} carry another net than their pin "
                f"(pad_nets lists them; pcb_bind_pad_nets repairs unbound ones)"
            )
    if mismatch:
        explained = sum(1 for row in mismatch if row.get("eco_line"))
        unresolved = sorted(
            {
                f["library"]
                for row in mismatch
                for f in row.get("footprint_source") or []
                if f.get("library") and not f.get("found_at")
            }
        )
        problems.append(
            f"{len(mismatch)} part(s) kept a footprint the schematic no longer "
            f"uses"
            + (
                f"; for {explained} the change order says why "
                f"(eco_line), typically a footprint it found in no "
                f"library it searches"
                if explained
                else ""
            )
            + (
                f"; Altium finds no library named {', '.join(unresolved)} "
                f"(footprint_source): install it (lib_install_library) or "
                f"relink the part"
                if unresolved
                else ""
            )
        )
    if missing:
        problems.append(f"{len(missing)} schematic part(s) are not on the board")
    if removed:
        problems.append(
            f"the sync removed {len(removed)} board-only "
            f"differential pair(s); define them in the schematic "
            f"(DifferentialPair directive) to keep them"
        )
    if problems:
        out["warning"] = "; ".join(problems)
    return out


#: Altium's "no colour set" for a net (bit 29), measured on AD 26.11.
_NO_NET_COLOR = 536870912


#: The net identifier scope in Altium's own order (TFlattenMode).
_HIERARCHY_MODES = ("automatic", "flat", "hierarchical", "global", "strict_hierarchical")

#: Project-wide class generation flags (Project Options > Class Generation).
_CLASS_GEN_PROJECT = (
    "comp_class_manual",
    "comp_class_manual_room",
    "net_class_auto_bus",
    "net_class_auto_comp",
    "net_class_auto_named_harness",
    "net_class_manual",
    "net_class_separate_bus_sections",
)
#: Per-sheet class generation flags; net_class_auto_scope apart.
_CLASS_GEN_SHEET = ("comp_class_auto", "comp_class_auto_room", "generate_class_cluster")
#: Altium's NetClassAutoScope, in order: 0, 1, 2.
_NET_CLASS_SCOPES = ("none", "local", "all")


#: The STEP exporter settings a script can write, as the bridge names them.
STEP_OPTIONS = {
    "folded": bool,
    "fold_rate": int,
    "component_option": int,
    "models_option": int,
    "holes_option": int,
    "copper_option": int,
    "mechanical_pad_holes": bool,
    "electrical_pad_holes": bool,
    "free_pad_holes": bool,
    "barrels_only": bool,
    "cover_layer": bool,
    "component_suffix_type": int,
    "component_suffix": str,
}


def _dir_stamps(folder: str) -> dict[str, float]:
    """Every file under ``folder`` with its modification time."""
    import os

    out: dict[str, float] = {}
    for root, _dirs, files in os.walk(folder):
        for f in files:
            path = os.path.join(root, f)
            try:
                out[path] = os.path.getmtime(path)
            except OSError:
                pass
    return out


def _step_option_params(options: dict | None) -> dict[str, str]:
    """STEP exporter settings as bridge parameters; raises on an unknown one."""
    out: dict[str, str] = {}
    for name, value in (options or {}).items():
        kind = STEP_OPTIONS.get(name)
        if kind is None:
            raise ValueError(f"unknown STEP option {name!r}; known: {sorted(STEP_OPTIONS)}")
        if kind is bool:
            out[name] = "true" if value else "false"
        elif kind is int:
            out[name] = str(int(value))
        else:
            out[name] = str(value)
            out["set_component_suffix"] = "true"
    return out


def _netlist_nodes(pins: list) -> tuple[list[tuple[str, str, str, str]], int]:
    """(component, pin, pin_name, net) rows for a netlist file, and how many
    "?" rows were dropped.

    project.get_nets lists a multi-part component once per placed part,
    and the other parts' pins come back on the net "?". Such a row is
    dropped when the same pin is on a real net; a pin seen only as "?"
    stays under "?". Repeated rows are written once.
    """
    rows: list[tuple[str, str, str, str]] = []
    for p in pins:
        row = tuple(str(p.get(k, "")).strip() for k in ("component", "pin", "pin_name", "net"))
        if row[0] and row[1] and row[3]:
            rows.append(row)
    named = {(c, p) for c, p, _n, net in rows if net != "?"}
    nodes, seen, dropped = [], set(), 0
    for row in rows:
        if row[3] == "?" and (row[0], row[1]) in named:
            dropped += 1
        elif row not in seen:
            seen.add(row)
            nodes.append(row)
    return nodes, dropped


def register_project_tools(mcp):
    """Register project tools with the MCP server.

    The tools live in this package's modules, one per subject.
    """
    from . import documents, inspection, outputs, parameters, sync, variants

    documents.register(mcp)
    parameters.register(mcp)
    inspection.register(mcp)
    outputs.register(mcp)
    sync.register(mcp)
    variants.register(mcp)
