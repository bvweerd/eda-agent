# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""PCB-specific tools for Altium Designer MCP Server.

Provides high-level PCB operations: net classes, design rules, DRC,
component placement, trace lengths, layer stackup, board outline, etc.
"""

import json
import math
import re
from typing import Any

from ...bridge import get_bridge
from ...bridge.exceptions import AltiumCommandError
from ...layout import dimensions
from ...layout.stack_model import read_stack_model
from ...units import format_length

#: What pcb_place_components passes on for a part's designator ("name_")
#: and comment ("comment_") text.
_LABEL_FIELDS = ("shown", "layer", "height", "stroke", "angle", "mirror", "x", "y")

#: The dump and the apply pass of pcb_apply_geometry_map each walk every
#: free primitive of a board, tens of thousands on a large one.
_GEOMETRY_MAP_TIMEOUT = 1800.0


def _list_field(value: Any, what: str) -> str:
    """A name inside a comma / pipe separated list row: one holding either
    separator would shift every field after it, so it is refused."""
    text = str(value or "")
    if "," in text or "|" in text:
        raise ValueError(
            f"{what} {text!r} holds ',' or '|', which separate the list's fields and rows"
        )
    return text


def items_from_file(
    inline: list | None, file: str, key: str
) -> tuple[list | None, dict[str, Any] | None]:
    """The list a place tool works on: given inline or read from a JSON
    file, so hundreds of objects need not ride in the call.

    The file holds the list itself or an object with it under ``key``.
    Returns ``(items, None)``, or ``(None, refusal)`` when both, neither
    or an unreadable file was given.
    """
    if file and inline:
        return None, {"success": False, "error": f"give {key} or file, not both"}
    if not file:
        if inline is None:
            return None, {"success": False, "error": f"give {key} or file"}
        return list(inline), None
    from pathlib import Path

    try:
        data = json.loads(Path(file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, {"success": False, "error": f"could not read {file}: {e}"}
    if isinstance(data, dict):
        data = data.get(key)
    if not isinstance(data, list) or not all(isinstance(d, dict) for d in data):
        return None, {
            "success": False,
            "error": f"{file} must hold a list of {key}, or an object with that list under {key!r}",
        }
    return data, None


def _map_summary(reply: Any) -> Any:
    """A geometry-map reply cut down to its counts: per kind with entries,
    what matched and what did not (with a few samples when something did
    not), and the apply pass without its per-kind table."""
    if not isinstance(reply, dict) or "match" not in reply:
        return reply
    out = {
        k: reply[k] for k in ("board", "dry_run", "success", "error", "out_of_range") if k in reply
    }
    match = {}
    for kind, rep in reply["match"].items():
        if not isinstance(rep, dict) or not rep.get("entries"):
            continue
        row = {
            k: rep.get(k, 0) for k in ("entries", "matched", "unmatched", "ambiguous", "refused")
        }
        if rep.get("samples") and row["matched"] != row["entries"]:
            row["samples"] = rep["samples"][:5]
        match[kind] = row
    out["match"] = match
    if isinstance(reply.get("apply"), dict):
        out["apply"] = {k: v for k, v in reply["apply"].items() if k != "by_kind"}
    return out


#: pcb_physical_stack's dielectric_type numbers as the Layer Stack Manager
#: names them.
_DIELECTRIC_KIND = {1: "core", 2: "prepreg", 3: "solder_mask"}


def stack_manager_out_of_step(
    manager: dict[str, Any], physical: dict[str, Any]
) -> list[dict[str, Any]]:
    """Where the Layer Stack Manager's own model disagrees with the board.

    ``manager`` is a pcb.layer_stack_manager reply, ``physical`` a
    pcb.physical_stack reply. The manager keeps its own copy of the stack
    and a script write to the board's stack does not reach it, so the
    manager can go on showing old values. Each difference is one entry
    (layer, field, board, stack_manager); none means the two agree.
    Paste layers are the board's only (the manager has none).
    """
    out: list[dict[str, Any]] = []
    lsm = {l.get("name"): l for l in manager.get("layers") or []}
    board = {l.get("name"): l for l in physical.get("layers") or [] if l.get("kind") != "paste"}
    for name, b in board.items():
        m = lsm.get(name)
        if m is None:
            out.append(
                {"layer": name, "field": "layer", "board": b.get("kind"), "stack_manager": None}
            )
            continue
        # The manager gives an overlay no thickness (the board 0.25 mil):
        # only layers with a real thickness are compared.
        bt, mt = b.get("thickness_mils"), m.get("thickness_mils")
        if (
            b.get("kind") in ("copper", "dielectric", "solder_mask")
            and isinstance(bt, (int, float))
            and isinstance(mt, (int, float))
            and abs(bt - mt) > 0.01
        ):
            out.append({"layer": name, "field": "thickness_mils", "board": bt, "stack_manager": mt})
        if b.get("kind") in ("dielectric", "solder_mask"):
            try:
                mdk = float(m.get("dielectric_constant") or "nan")
            except ValueError:
                mdk = math.nan
            bdk = b.get("constant")
            if isinstance(bdk, (int, float)) and not abs(bdk - mdk) <= 1e-6:
                out.append(
                    {
                        "layer": name,
                        "field": "dielectric_constant",
                        "board": bdk,
                        "stack_manager": m.get("dielectric_constant"),
                    }
                )
            if (b.get("material") or "") != (m.get("material") or ""):
                out.append(
                    {
                        "layer": name,
                        "field": "material",
                        "board": b.get("material"),
                        "stack_manager": m.get("material"),
                    }
                )
            kind = _DIELECTRIC_KIND.get(b.get("dielectric_type"))
            if (
                kind in ("core", "prepreg")
                and m.get("type") in ("core", "prepreg")
                and kind != m.get("type")
            ):
                out.append(
                    {"layer": name, "field": "type", "board": kind, "stack_manager": m.get("type")}
                )
    for name, m in lsm.items():
        if name not in board:
            out.append(
                {"layer": name, "field": "layer", "board": None, "stack_manager": m.get("type")}
            )
    return out


async def _stack_model(bridge: Any) -> tuple[dict[str, Any] | None, str]:
    """Every layer stack of the board, from the Layer Stack Manager's model.

    Returns the parsed model (layout.stack_model.read_stack_model) and the
    raw XML, or None and why it could not be read (the manager is not
    readable below AD 22, or the reply carried no model).
    """
    try:
        reply = await bridge.send_command_async("pcb.layer_stack_manager", {"include_model": "xml"})
    except AltiumCommandError as exc:  # refused below AD 22
        return None, str(exc)
    xml = reply.get("model") if isinstance(reply, dict) else None
    if not xml:
        why = reply.get("error") or reply.get("message") if isinstance(reply, dict) else ""
        return None, str(why or "the Layer Stack Manager returned no model")
    try:
        return read_stack_model(xml), xml
    except (ValueError, SyntaxError) as exc:  # ET.ParseError is a SyntaxError
        return None, f"the Layer Stack Manager's model did not parse: {exc}"


#: The Layer Stack Manager's type ids for a core and a prepreg, and the
#: DIELTYPE number its records give each (pcb_physical_stack's numbers).
_LSM_DIELECTRIC_TYPE = {
    "core": ("{136C62EF-1FA6-4897-AE71-7E797B632B92}", "1"),
    "prepreg": ("{1A79611A-039D-4D40-A204-53C26C50F8B5}", "2"),
}


async def sync_stack_manager(bridge: Any, dry_run: bool = False) -> dict[str, Any]:
    """Write the board's stack values into the Layer Stack Manager's own copy.

    Shared by pcb_sync_stack_manager and the tools that change the board's
    stack, which run it after a change: a board without the manager's copy,
    or one already in step, reads in step and nothing is loaded. Where the
    script refuses the manager (below AD 22) the sync is skipped and says
    so: the board's own stack was written, and that write stands.
    """
    try:
        lsm = await bridge.send_command_async(
            "pcb.layer_stack_manager", {"include_model": "records"}
        )
    except AltiumCommandError as exc:
        if getattr(exc, "code", "") != "UNSUPPORTED_VERSION":
            raise
        return {"skipped": True, "in_step": None, "reason": str(exc)}
    if not isinstance(lsm, dict) or "layers" not in lsm:
        return lsm
    physical = await bridge.send_command_async("pcb.physical_stack", {})
    diff = stack_manager_out_of_step(lsm, physical)
    if not diff:
        return {"in_step": True, "changes": [], "dry_run": dry_run}
    differ = [d for d in diff if d.get("field") == "layer"]
    if differ:
        return {
            "ok": False,
            "in_step": False,
            "layers_differ": differ,
            "reason": (
                "the board and the Layer Stack Manager do not have "
                "the same layers; add or remove them in the Layer "
                "Stack Manager"
            ),
        }
    kinds = {l.get("name"): l.get("kind") for l in physical.get("layers") or []}
    model, changes = stack_model_edits(lsm.get("model") or "", diff, kinds)
    if dry_run or not changes:
        return {"in_step": False, "changes": changes, "dry_run": dry_run}
    applied = await bridge.send_command_async("pcb.load_stack_manager_model", {"model": model})
    if not isinstance(applied, dict) or applied.get("success") is False:
        return applied
    after = await bridge.send_command_async("pcb.layer_stack_manager", {})
    physical_after = await bridge.send_command_async("pcb.physical_stack", {})
    left = (
        stack_manager_out_of_step(after, physical_after)
        if isinstance(after, dict) and "layers" in after
        else None
    )
    # The apply writes the model into the board: the board's own stack
    # must read as it did before, or the resync changed the design.
    changed = board_stack_changes(physical, physical_after)
    return {
        "in_step": False,
        "changes": changes,
        "dry_run": False,
        "in_step_after": left == [] and not changed,
        "out_of_step_after": left,
        "board_changed": changed,
        "symmetric": applied.get("symmetric"),
        "symmetric_after": applied.get("symmetric_after"),
        "rules_relinked": applied.get("rules_relinked"),
        "profile_rules": applied.get("profile_rules"),
    }


def board_stack_changes(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Each layer value of the board's stack that differs between two
    pcb.physical_stack replies (layer, field, before, after)."""
    fields = ("kind", "thickness_mils", "constant", "material", "dielectric_type")
    old = {l.get("name"): l for l in before.get("layers") or []}
    new = {l.get("name"): l for l in after.get("layers") or []}
    out: list[dict[str, Any]] = []
    for name in list(old) + [n for n in new if n not in old]:
        a, b = old.get(name), new.get(name)
        if a is None or b is None:
            out.append(
                {
                    "layer": name,
                    "field": "layer",
                    "before": a and a.get("kind"),
                    "after": b and b.get("kind"),
                }
            )
            continue
        for field in fields:
            x, y = a.get(field), b.get(field)
            if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                if abs(x - y) <= 1e-6:
                    continue
            elif x == y:
                continue
            out.append({"layer": name, "field": field, "before": x, "after": y})
    return out


#: The Layer Stack Manager's copper weight to thickness: 1 oz reads 1.4 mil.
_MILS_PER_OZ = 1.4


def _record_number(value: Any) -> str:
    return f"{float(value):g}"


def stack_model_edits(
    model: str, out_of_step: list[dict[str, Any]], kinds: dict[str, str]
) -> tuple[str, list[dict[str, Any]]]:
    """Write the board's values into the Layer Stack Manager's model.

    ``model`` is the manager's model as |KEY=VALUE| records (its format 0),
    ``out_of_step`` what stack_manager_out_of_step found and ``kinds`` each
    layer's kind on the board (copper, dielectric, solder_mask). Each value
    is written to both records the manager keeps for it: the stack record
    (COPTHICK, DIELHEIGHT, DIELCONST, DIELMATERIAL, DIELTYPE) and its own
    ($LSM$...). A layer only one side has is not edited here. Returns the
    model and one change per value written (layer, field, value).
    """
    body = model.lstrip("\ufeff")
    recs = body.split("|")
    index: dict[str, str] = {}
    for rec in recs:
        key, _, value = rec.partition("=")
        if key.startswith("LAYER_V8_") and key.endswith("NAME") and "_{" not in key:
            index.setdefault(value, key[len("LAYER_V8_") : -len("NAME")])

    def put(n: str, key: str, value: str) -> None:
        full = f"LAYER_V8_{n}{key}"
        for i, rec in enumerate(recs):
            if rec.partition("=")[0] == full:
                recs[i] = f"{full}={value}"
                return
        # Not there yet: before the layer's per-stack records.
        at = next(
            (i for i, rec in enumerate(recs) if rec.startswith(f"LAYER_V8_{n}_{{")), len(recs)
        )
        recs.insert(at, f"{full}={value}")

    changes: list[dict[str, Any]] = []
    for diff in out_of_step:
        name, field, value = diff.get("layer"), diff.get("field"), diff.get("board")
        n = index.get(name)
        if n is None or field == "layer" or value is None:
            continue
        if field == "thickness_mils":
            copper = kinds.get(name) == "copper"
            text = _record_number(value) + "mil"
            put(n, "COPTHICK" if copper else "DIELHEIGHT", text)
            put(n, "$LSM$Thickness", text)
            if copper:
                # The manager derives a copper layer's thickness from its
                # weight on load: a stale weight puts the old thickness back.
                put(n, "$LSM$Weight", _record_number(float(value) / _MILS_PER_OZ) + "oz")
        elif field == "dielectric_constant":
            text = _record_number(value)
            put(n, "DIELCONST", text)
            put(n, "$LSM$DielectricConstant", text)
        elif field == "material":
            text = str(value)
            put(n, "DIELMATERIAL", text)
            put(n, "$LSM$Material", text)
        elif field == "type" and value in _LSM_DIELECTRIC_TYPE:
            type_id, number = _LSM_DIELECTRIC_TYPE[value]
            text = str(value)
            put(n, "TYPEID", type_id)
            put(n, "DIELTYPE", number)
        else:
            continue
        changes.append({"layer": name, "field": field, "value": text})
    if changes:
        # Loaded as symmetric, the manager mirrors one half of the stack
        # onto the other, over the values just written. It is loaded
        # non-symmetric; the load asks for symmetry back afterwards and
        # Altium keeps it only when the stack is.
        for i, rec in enumerate(recs):
            key, _, value = rec.partition("=")
            if (
                key.startswith("LAYERSUBSTACK_V8_")
                and key.endswith("SYMMETRIC")
                and value == "True"
            ):
                recs[i] = f"{key}=False"
    return "|".join(recs), changes


def _build_objective_report(
    place_comps: list,
    positions: dict[str, tuple],
    rotations: dict[str, float],
    place_nets: list,
    region_obj,
    grid_mils: float,
    clearance_mils: float,
) -> dict[str, Any]:
    """Score a proposed placement on the full multi-term objective.

    Pure Python; reuses the scorer in ``design.pcb_placement`` so both
    auto-placement cores report the same un-weighted term breakdown
    (wirelength, layer-change proxy, congestion, overlap, board-edge,
    decoupling proximity, connector banding, thermal) plus the weighted
    total, a legality flag, and the achieved utilization. Components all
    sit on the top side here, so the via term is structurally zero.
    """
    from ...design import pcb_placement as _construct

    rules = _construct.DesignRules(
        grid=float(grid_mils),
        component_clr=float(clearance_mils),
    )
    pos = {r: [float(c[0]), float(c[1])] for r, c in positions.items()}
    rot = {c.ref: float(rotations.get(c.ref, c.rotation)) for c in place_comps}
    sides = {c.ref: 1 for c in place_comps}
    report = _construct.score(
        place_comps,
        pos,
        rot,
        sides,
        place_nets,
        region_obj,
        rules,
        _construct.ObjectiveWeights(),
    )
    out = report.as_dict()
    out["weighted_total"] = round(report.weighted_total, 3)
    out["legal"] = bool(report.legal)
    out["utilization"] = round(report.utilization, 4)
    for key in list(out):
        if isinstance(out[key], float):
            out[key] = round(out[key], 3)
    return out


def _build_net_length_report(
    place_comps: list,
    positions: dict[str, tuple],
    rotations: dict[str, float],
    place_nets: list,
    critical: set,
    top: int = 8,
) -> dict[str, Any]:
    """Per-net physical bounding span (mils) of the proposed placement.

    Reuses ``design.pcb_placement.net_spans`` so the diagnostic matches the
    same pin geometry the scorer sees. Returns the ``top`` longest nets
    (the routing risk / candidates to mark critical) plus the achieved span
    of every net the caller already flagged critical.
    """
    from ...design import pcb_placement as _construct

    pos = {r: [float(c[0]), float(c[1])] for r, c in positions.items()}
    rot = {c.ref: float(rotations.get(c.ref, c.rotation)) for c in place_comps}
    sides = {c.ref: 1 for c in place_comps}
    spans = _construct.net_spans(place_comps, pos, rot, sides, place_nets)
    ordered = sorted(spans.items(), key=lambda kv: (-kv[1], kv[0]))
    report: dict[str, Any] = {
        "longest_nets": [{"net": n, "span_mils": round(v, 1)} for n, v in ordered[:top]],
    }
    if critical:
        report["critical_net_spans"] = {
            n: round(spans[n], 1) for n, _ in ordered if n.upper() in critical
        }
    return report


def _build_decoupling_report(
    place_comps: list,
    positions: dict[str, tuple],
    rotations: dict[str, float],
    place_nets: list,
) -> list:
    """Structural decoupling analysis of the proposed placement.

    Reuses ``design.pcb_placement.decoupling_report`` to surface which cap
    decouples which IC (found on the connectivity graph, never by name) and
    the achieved centre-to-power-pin distance in mils, worst first -- so the
    caller can confirm decaps landed tight against their ICs.
    """
    from ...design import pcb_placement as _construct

    pos = {r: [float(c[0]), float(c[1])] for r, c in positions.items()}
    rot = {c.ref: float(rotations.get(c.ref, c.rotation)) for c in place_comps}
    sides = {c.ref: 1 for c in place_comps}
    return _construct.decoupling_report(place_comps, pos, rot, sides, place_nets)


# A net touching more than this many parts is treated as a power/ground rail
# (routed as a plane/pour) and excluded from the SIGNAL ratsnest count, since
# its crossings do not become signal vias.
_RATSNEST_SIGNAL_FANOUT = 4


def _build_ratsnest_report(
    place_comps: list,
    positions: dict[str, tuple],
    rotations: dict[str, float],
    place_nets: list,
) -> dict[str, Any]:
    """Ratsnest crossing counts as a routability / via-pressure indicator.

    ``signal_crossings`` excludes high-fanout rails (planes carry no signal
    via) and is the figure that predicts routing difficulty; ``total_crossings``
    is the conservative all-net count (power assumed routed as traces).
    """
    from ...design import pcb_placement as _construct

    pos = {r: [float(c[0]), float(c[1])] for r, c in positions.items()}
    rot = {c.ref: float(rotations.get(c.ref, c.rotation)) for c in place_comps}
    sides = {c.ref: 1 for c in place_comps}
    return {
        "signal_crossings": _construct.ratsnest_crossings(
            place_comps, pos, rot, sides, place_nets, max_fanout=_RATSNEST_SIGNAL_FANOUT
        ),
        "total_crossings": _construct.ratsnest_crossings(place_comps, pos, rot, sides, place_nets),
        "signal_fanout_cap": _RATSNEST_SIGNAL_FANOUT,
    }


def _build_placement_summary(
    objective_report: dict[str, Any],
    ratsnest: dict[str, Any],
    decoupling: list,
    suggested_board: dict[str, Any] | None,
) -> str:
    """One-line, human/LLM-readable assessment of the placement, synthesising
    the detailed reports so a caller can judge quality at a glance."""
    parts: list[str] = []
    parts.append("legal" if objective_report.get("legal") else "ILLEGAL (courtyard overlap)")
    util = objective_report.get("utilization")
    if util is not None:
        parts.append(f"{round(float(util) * 100)}% board utilization")
    sx = ratsnest.get("signal_crossings")
    if sx is not None:
        tag = "routable" if sx <= 2 else "review routability"
        parts.append(f"{sx} signal-net ratsnest crossing(s) ({tag})")
    if decoupling:
        worst = max(d["distance_mils"] for d in decoupling)
        parts.append(
            f"{len(decoupling)} decap(s) detected, worst {worst:.0f} mils from its IC power pin"
        )
    if suggested_board:
        parts.append(
            f"suggested board {suggested_board['width']:.0f}x{suggested_board['height']:.0f} mils"
        )
    return "; ".join(parts) + "."


NETLIST_CSV_HEADER = ("component", "pin", "pin_name", "net")

# The fitted-classes pcb_filter_variant_components can select. Validated
# in Python because the Pascal cannot: PCB_FilterVariantComponents tests
# 'all_fitted', 'fitted_original' and 'alternate' in an If chain whose
# implicit else is not_fitted, so an unrecognised word silently selects
# the not-fitted parts. It then echoes the caller's own string back as
# "select", so the reply CONFIRMS the class that was not selected.
#
# A typo of "alternate" therefore selects the opposite class and says it
# did what was asked. Anything acting on that selection, a delete, a
# component class, a variant review, acts on the wrong components.
FILTER_VARIANT_SELECT = ("not_fitted", "fitted_original", "alternate", "all_fitted")


def parse_tabular_netlist(text: str) -> dict[str, Any]:
    """Parse the tabular netlist CSV that ``proj_export_netlist`` writes.

    One ``component,pin,pin_name,net`` row per pin-net node, header row
    first. Pure Python (no Altium round-trip), so the SCH->PCB bridge
    derivation is unit-testable offline.

    Returns ``{"ok": True, "nodes": [(component, pin, pin_name, net), ...],
    "skipped_rows": N}`` -- nodes in file order, rows with a missing
    component/pin/net or a wrong field count counted in ``skipped_rows`` --
    or ``{"ok": False, "reason": ...}`` when the text is empty or the
    header is not the tabular-netlist header.
    """
    import csv
    import io

    rows = [r for r in csv.reader(io.StringIO(text)) if r]
    if not rows:
        return {"ok": False, "reason": "empty netlist text"}
    header = tuple(c.strip().lower() for c in rows[0])
    if header != NETLIST_CSV_HEADER:
        return {
            "ok": False,
            "reason": (
                "not a tabular netlist (expected header "
                f"'{','.join(NETLIST_CSV_HEADER)}', got "
                f"'{','.join(rows[0])}'); export with "
                "proj_export_netlist(net_format='tabular')"
            ),
        }
    nodes: list[tuple[str, str, str, str]] = []
    skipped = 0
    for row in rows[1:]:
        if len(row) != 4:
            skipped += 1
            continue
        comp, pin, pin_name, net = (c.strip() for c in row)
        if not comp or not pin or not net:
            skipped += 1
            continue
        nodes.append((comp, pin, pin_name, net))
    return {"ok": True, "nodes": nodes, "skipped_rows": skipped}


def derive_netlist_build(
    nodes: list[tuple[str, str, str, str]],
) -> dict[str, Any]:
    """Derive the net-creation and pad-binding work lists from netlist nodes.

    Input: ``(component, pin, pin_name, net)`` tuples (the shape
    ``parse_tabular_netlist`` returns). Output dict:

    - ``nets``: distinct net names, sorted (deterministic input for
      ``pcb_create_nets_from_list``).
    - ``bindings``: one ``{"designator", "pin", "net"}`` dict per node,
      grouped by designator (the Pascal handler caches the component
      lookup per consecutive designator run). Duplicate
      (designator, pin) rows collapse to the first occurrence.
    - ``components``: distinct designators, sorted.
    """
    nets: set[str] = set()
    components: set[str] = set()
    seen_pads: set[tuple[str, str]] = set()
    by_comp: dict[str, list[dict[str, str]]] = {}
    for comp, pin, _pin_name, net in nodes:
        nets.add(net)
        components.add(comp)
        if (comp, pin) in seen_pads:
            continue
        seen_pads.add((comp, pin))
        by_comp.setdefault(comp, []).append({"designator": comp, "pin": pin, "net": net})
    bindings = [b for comp in sorted(by_comp) for b in by_comp[comp]]
    return {
        "nets": sorted(nets),
        "bindings": bindings,
        "components": sorted(components),
    }


def _encode_bindings_param(bindings: list[dict[str, Any]]) -> str:
    """Encode binding dicts into the ``~~``-op / ``;``-field wire grammar
    the Pascal ``NextBatchOp``/``GetBatchField`` helpers parse. Entries
    missing designator/pin/net are dropped (the caller reports counts)."""
    ops: list[str] = []
    for b in bindings:
        desig = str(b.get("designator", "")).strip()
        pin = str(b.get("pin", "")).strip()
        net = str(b.get("net", "")).strip()
        if not desig or not pin or not net:
            continue
        ops.append(f"designator={desig};pin={pin};net={net}")
    return "~~".join(ops)


#: The signature defaults of pcb_calc_termination's unit-suffixed
#: arguments, kept here so the alias handling can tell "the caller did
#: not pass this" from "the caller passed exactly the default". Without
#: that distinction a conflicting alias cannot be detected at all, and
#: the choice is between silently preferring one value and refusing
#: every call that supplies a terse spelling.
_TERMINATION_DEFAULTS = {
    "z0_ohms": 50.0,
    "dielectric_constant": 4.2,
    "driver_impedance_ohms": 0.0,
    "dielectric_height_mils": 0.0,
}


# ---------------------------------------------------------------------------
# Rule scope queries.
#
# A scope reaches Altium as Scope1Expression / Scope2Expression, assigned
# as a property: it is never written into script text, so there is nothing
# to escape. Altium's own query engine compiles it. Its precedence puts
# And, Or, Xor and Not ABOVE the comparisons (Query Language Reference
# TR0110, "Brackets and Order of Precedence"), so "IsPad AND HoleSize > 3"
# reads as "(IsPad AND HoleSize) > 3". Reported: that scope raised
# "; expected at Line:2, Char:76. Continue execution?" on every call, the
# rule was created anyway, and the Rules editor later said some rules had
# incorrect definitions. && and || bind after the comparisons.
# ---------------------------------------------------------------------------

_SCOPE_TOKEN = re.compile(r"'(?:''|[^'])*'|&&|\|\||<>|<=|>=|[=<>()]|[A-Za-z_][A-Za-z0-9_.]*|\S")
_SCOPE_LOGIC = {"and", "or", "xor", "not"}
_SCOPE_COMPARE = {"=", "<>", "<", ">", "<=", ">=", "like"}


def _scope_wraps(expr: str) -> list[tuple[int, int]]:
    """Spans of comparisons sharing a bracket level with And/Or/Xor/Not.

    Each span is one operand of the logical operator at that level, as
    ``(start, end)`` offsets into ``expr``. The And of ``Between a And b``
    is read as a logical And too, which changes nothing: neither side of
    it holds a comparison.
    """

    def level():
        return {
            "logic": False,
            "segments": [],
            "current": {"compare": False, "start": None, "end": None},
        }

    def extend(lev, start, end):
        seg = lev["current"]
        if seg["start"] is None:
            seg["start"] = start
        seg["end"] = end

    wraps: list[tuple[int, int]] = []

    def close(lev):
        segments = lev["segments"] + [lev["current"]]
        if lev["logic"] and any(s["compare"] for s in segments):
            wraps.extend(
                (s["start"], s["end"]) for s in segments if s["compare"] and s["start"] is not None
            )

    stack = [level()]
    for m in _SCOPE_TOKEN.finditer(expr):
        tok, start, end = m.group(0), m.start(), m.end()
        low = tok.lower()
        lev = stack[-1]
        if tok == "(":
            extend(lev, start, end)
            stack.append(level())
        elif tok == ")":
            if len(stack) > 1:
                close(stack.pop())
            extend(stack[-1], start, end)
        elif low in _SCOPE_LOGIC:
            lev["logic"] = True
            lev["segments"].append(lev["current"])
            lev["current"] = {"compare": False, "start": None, "end": None}
        else:
            if low in _SCOPE_COMPARE:
                lev["current"]["compare"] = True
            extend(lev, start, end)
    while stack:
        close(stack.pop())
    return wraps


def scope_problem(expr: str) -> tuple[str, str]:
    """``(reason, bracketed form)`` when Altium would misread a scope, else ('', '')."""
    text = str(expr or "")
    wraps = _scope_wraps(text)
    if not wraps:
        return "", ""
    inserts = sorted(
        [(s, "(") for s, _ in wraps] + [(e, ")") for _, e in wraps],
        key=lambda p: p[0],
        reverse=True,
    )
    fixed = text
    for pos, ch in inserts:
        fixed = fixed[:pos] + ch + fixed[pos:]
    return (
        f"The scope {text!r} has a comparison next to And, Or, Xor or Not "
        f"at the same bracket level. Altium's query language binds And, "
        f"Or, Xor and Not tighter than =, <>, <, >, <= and >=, so it reads "
        f"the comparison against the result of the And rather than as "
        f"written, and the engine raises a script error dialog that stops "
        f"the bridge. Write it as {fixed!r}, or join the terms with && or "
        f"||, which bind after comparisons. Nothing was sent."
    ), fixed


def _scope_refusal(expr: str, **extra: Any) -> dict[str, Any] | None:
    """The reply for a scope Altium would misread, or None to go ahead."""
    reason, fixed = scope_problem(expr)
    if not reason:
        return None
    return {
        "success": False,
        "error": "BAD_SCOPE",
        "reason": reason,
        "suggested_scope": fixed,
        **extra,
    }


#: A Matched Lengths rule's two modes. MEASURED (AD 25.8): the rule's four
#: check flags are one choice in Altium -- the two nets of each pair, or
#: the pairs, xSignals and other nets of the scope against each other.
#: Issue #381.
MATCH_MODES = ("group", "within_pair")

#: The relief angles a Polygon Connect rule takes, in degrees. Altium keeps
#: them as two enum values (45 is 0, 90 is 1).
RELIEF_ANGLES = (45, 90)

#: The object kinds of a Clearance rule's table, by the names the table
#: takes ("Track-SMDPad"). A bare hole has no primitive a script can hand
#: to Altium's GetClearance, so the Hole row is not reachable.
CLEARANCE_KINDS = ("Track", "Arc", "SMDPad", "THPad", "Via", "Fill", "Poly", "Region", "Text")


def clearance_table_spec(cells: dict[str, Any]) -> tuple[str, str]:
    """``{"Track-SMDPad": 4, "Text-*": 3.5}`` as the bridge's
    ``"Track-SMDPad=4;Text-*=3.5"``, and the reason when a cell is wrong."""
    if not isinstance(cells, dict) or not cells:
        return "", 'object_clearances_mils is a dict such as {"Track-SMDPad": 4}'
    by_name = {k.lower(): k for k in CLEARANCE_KINDS}
    parts = []
    for pair, value in cells.items():
        kinds = str(pair).split("-")
        if len(kinds) != 2:
            return "", f"object_clearances_mils key {pair!r} is two kinds, as 'Track-SMDPad'"
        names = []
        for kind in kinds:
            kind = kind.strip()
            if kind != "*" and kind.lower() not in by_name:
                return "", (
                    f"object_clearances_mils kind {kind!r} is one of "
                    + ", ".join(CLEARANCE_KINDS)
                    + " or '*'"
                )
            names.append("*" if kind == "*" else by_name[kind.lower()])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            return "", f"object_clearances_mils {pair!r} is a length in mils, 0 or more"
        parts.append(f"{names[0]}-{names[1]}={float(value):g}")
    return ";".join(parts), ""


def create_rule_params(
    name: str,
    rule_type: str = "clearance",
    value: float = 10,
    max_value: float | None = None,
    favored_value: float | None = None,
    max_uncoupled_length: float | None = None,
    scope: str = "",
    net_scope: str = "different_nets",
    allowed: bool | None = None,
    connect_style: str = "direct",
    match_mode: str | None = None,
) -> dict[str, Any]:
    """pcb.create_design_rule's request, or a refusal (which has no name).

    ``match_mode`` is a Matched Lengths rule's mode, "group" or
    "within_pair"; None keeps Altium's default (group)."""
    if scope:
        refusal = _scope_refusal(scope, created=False)
        if refusal:
            return refusal
    params: dict[str, Any] = {
        "name": name,
        "rule_type": rule_type,
        "value": str(value),
        "net_scope": net_scope,
    }
    if max_value is not None:
        params["max_value"] = str(max_value)
    if favored_value is not None:
        params["favored_value"] = str(favored_value)
    if max_uncoupled_length is not None:
        params["max_uncoupled_length"] = str(max_uncoupled_length)
    if scope:
        params["scope"] = scope
    if allowed is not None:
        params["allowed"] = "true" if allowed else "false"
    if rule_type in ("polygon_connect", "plane_connect"):
        params["connect_style"] = connect_style
    limit_keys = {
        "length": ("min_length_mils", "max_length_mils"),
        "signal_impedance": ("min_signal_impedance_ohms", "max_signal_impedance_ohms"),
        "flight_time_rising": ("max_flight_time_ns", None),
        "flight_time_falling": ("max_flight_time_ns", None),
    }.get(rule_type)
    if match_mode is not None and rule_type != "matched_lengths":
        return {"ok": False, "reason": "match_mode is for a matched_lengths rule"}
    if rule_type == "matched_lengths":
        if value <= 0:
            return {"ok": False, "reason": "matched_lengths takes a tolerance more than 0 mils"}
        params["matched_tolerance_mils"] = str(value)
        if match_mode is not None:
            if match_mode not in MATCH_MODES:
                return {
                    "ok": False,
                    "reason": "match_mode is " + " or ".join(repr(m) for m in MATCH_MODES),
                }
            params["matched_mode"] = match_mode
    if limit_keys:
        if value <= 0 and rule_type != "length":
            return {"ok": False, "reason": f"{rule_type} takes a value more than 0"}
        params[limit_keys[0]] = str(value)
        if limit_keys[1] and max_value is not None:
            params[limit_keys[1]] = str(max_value)
    return params


def source_pcblib(library: str) -> str | None:
    """The .PcbLib a footprint is loaded from. An integrated library is
    replaced by its source .PcbLib of the same name, found beside it or up
    to three folders above (an IntLib package builds into "Project Outputs
    for <name>"); None when there is none. Anything else is returned as
    given."""
    import os

    if not library.lower().endswith(".intlib"):
        return library
    stem = os.path.splitext(os.path.basename(library))[0].lower()
    folder = os.path.dirname(library)
    for _ in range(4):
        try:
            for name in os.listdir(folder):
                if name.lower() == stem + ".pcblib":
                    return os.path.join(folder, name)
        except OSError:
            pass
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return None


#: Altium's internal units per mil.
#: Design > Netlist > Update Free Primitives From Component Pads asks first.
#: MEASURED (AD 25.8): a box titled exactly "Confirm" with this text and
#: Yes / No, raised inside RunProcess, so the handler waits on it.
_FREE_NETS_TITLE = "Confirm"
_FREE_NETS_TEXT = "Update free-primitives nets"
_FREE_NETS_TIMEOUT = 600.0


def _is_free_nets_prompt(title: str, text: str) -> bool:
    """True only for the update's own Confirm box, by title AND text."""
    return (title or "").strip() == _FREE_NETS_TITLE and _FREE_NETS_TEXT in text


def _answer_free_nets_prompt(pid, done, state, poll: float = 0.1) -> None:
    """Press Yes on the update's Confirm box once it shows. Runs in a thread.

    Every dialog of the process is read; Yes is pressed only on one whose
    title is "Confirm" and whose text names the update. Any other dialog is
    left alone, and recorded in ``state["left"]``. Stops when ``done`` is
    set or after one press.
    """
    from ...ui import uia, windows

    passed = set()
    while not done.is_set():
        for dialog in windows.dialogs(pid):
            hwnd = dialog.hwnd
            if hwnd in passed:
                continue
            title = dialog.title or ""
            read = uia.describe_window(hwnd, depth=4, limit=100)
            names = [str(e.get("name", "")) for e in read.get("elements", [])]
            names += [
                str(getattr(c, "text", "") or "") for c in getattr(dialog, "controls", []) or []
            ]
            text = " ".join(names)
            if title.strip() == _FREE_NETS_TITLE and _FREE_NETS_TEXT not in text:
                # Altium draws this box's message in owner-drawn panels:
                # neither the controls nor UI Automation expose it, so it
                # is read the way the bridge reads a blocking dialog, by OCR.
                from ...ui import dialog_report

                try:
                    seen = dialog_report.describe_dialog(dialog)
                except Exception:  # noqa: BLE001 - unreadable: not known to be ours
                    seen = {}
                text += " " + " ".join(
                    str(t) for t in (seen.get("message") or []) + (seen.get("ocr_text") or [])
                )
            if not _is_free_nets_prompt(title, text):
                passed.add(hwnd)
                state["left"].append(title)
                continue
            pressed = uia.invoke(hwnd, "Yes")
            if not pressed.get("ok"):
                state["reason"] = "the Confirm box was found but Yes could not be pressed: " + str(
                    pressed.get("reason", "")
                )
                return
            state["answered"] = True
            windows.wait_for_close(hwnd, timeout=5.0)
            return
        done.wait(poll)


_COORDS_PER_MIL = 10000


def _outline_vertices(points: list) -> tuple[str, str]:
    """Encode outline vertices for pcb.set_board_shape: ``(text, problem)``.

    A vertex is ``[x, y]`` or a dict with ``x``, ``y`` and optionally
    ``arc_center`` and ``clockwise``; an arc runs from its vertex to the
    next one, so both must lie on its circle. Coordinates go in Altium's
    internal units so an arc's ends meet the neighbouring vertices
    exactly.
    """
    import math

    verts: list[tuple[float, float, tuple[float, float] | None, bool]] = []
    for i, p in enumerate(points):
        try:
            if isinstance(p, dict):
                c = p.get("arc_center")
                centre = (float(c[0]), float(c[1])) if c is not None else None
                verts.append(
                    (float(p["x"]), float(p["y"]), centre, bool(p.get("clockwise", False)))
                )
            else:
                verts.append((float(p[0]), float(p[1]), None, False))
        except (KeyError, IndexError, TypeError, ValueError):
            return "", f"vertex {i} is not [x, y] or {{x, y, arc_center}}"
    if len(verts) > 1 and verts[0][:2] == verts[-1][:2] and verts[-1][2] is None:
        verts = verts[:-1]
    if len(verts) < 3:
        return "", "a polygon needs three points or more"

    def coord(v: float) -> int:
        return int(round(v * _COORDS_PER_MIL))

    out = []
    for i, (x, y, centre, cw) in enumerate(verts):
        if centre is None:
            out.append(f"{coord(x)},{coord(y)}")
            continue
        nx, ny = verts[(i + 1) % len(verts)][:2]
        cx, cy = centre
        r = math.hypot(x - cx, y - cy)
        r_next = math.hypot(nx - cx, ny - cy)
        if r <= 0 or abs(r - r_next) > 1.0:
            return "", (
                f"vertex {i}: the arc's ends are {r:.1f} and "
                f"{r_next:.1f} mil from its centre; both must lie "
                f"on one circle"
            )
        a_start = math.degrees(math.atan2(y - cy, x - cx)) % 360
        a_end = math.degrees(math.atan2(ny - cy, nx - cx)) % 360
        # Altium draws an arc counter-clockwise from Angle1 to Angle2, both
        # in 0..360, and an Angle2 below Angle1 wraps through 0; an end at
        # 0 is written 360, as Altium writes a quarter ending there.
        a1, a2 = (a_end, a_start) if cw else (a_start, a_end)
        if abs(a2) < 1e-9:
            a2 = 360.0
        out.append(f"{coord(x)},{coord(y)},{coord(cx)},{coord(cy)},{coord(r)},{a1:.6f},{a2:.6f}")
    return ";".join(out), ""


def _outline_ring(outline: Any, step_deg: float = 5.0) -> list[tuple[float, float]]:
    """The board outline from pcb.get_board_outline as one polygon, in mils.

    An arc vertex runs about its centre from its own point to the next
    vertex: counter-clockwise when its point sits at angle1 (Altium draws
    arcs counter-clockwise from angle1 to angle2), clockwise when it sits
    at angle2. Arcs are cut into chords of at most ``step_deg``. Empty when
    the reply carries no usable outline.
    """
    import math

    if not isinstance(outline, dict):
        return []
    verts = outline.get("vertices") or []
    if len(verts) < 3:
        return []
    ring: list[tuple[float, float]] = []
    for i, v in enumerate(verts):
        try:
            x, y = float(v["x"]), float(v["y"])
        except (KeyError, TypeError, ValueError):
            return []
        ring.append((x, y))
        if v.get("kind") != "arc":
            continue
        nxt = verts[(i + 1) % len(verts)]
        cx, cy = float(v["cx"]), float(v["cy"])
        r = math.hypot(x - cx, y - cy)
        a_here = math.degrees(math.atan2(y - cy, x - cx)) % 360
        a1, a2 = float(v["angle1"]) % 360, float(v["angle2"]) % 360

        def near(a: float, b: float) -> bool:
            return abs((a - b + 180) % 360 - 180) < 1.0

        a_next = math.degrees(math.atan2(float(nxt["y"]) - cy, float(nxt["x"]) - cx)) % 360
        sweep = (a2 - a1) % 360 or 360.0
        ccw = near(a_here, a1) or not near(a_here, a2)
        if not ccw:
            sweep = -sweep
        if not (near(a_here + sweep, a_next)):
            # The vertices disagree with the angles: go the short way round.
            sweep = ((a_next - a_here + 180) % 360) - 180
        n = max(1, int(abs(sweep) // step_deg))
        for k in range(1, n):
            a = math.radians(a_here + sweep * k / n)
            ring.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return ring


def _grid_points(
    x1: float, y1: float, x2: float, y2: float, spacing: float
) -> list[tuple[int, int]]:
    """A ``spacing`` grid over the rectangle, corners in any order."""
    lo_x, hi_x = sorted((x1, x2))
    lo_y, hi_y = sorted((y1, y2))
    spacing = spacing if spacing > 0 else 50
    pts = []
    y = lo_y
    while y <= hi_y:
        x = lo_x
        while x <= hi_x:
            pts.append((int(round(x)), int(round(y))))
            x += spacing
        y += spacing
    return pts


def _inside_ring(p: tuple[float, float], ring: list[tuple[float, float]], margin: float) -> bool:
    """True when ``p`` lies inside the ring and ``margin`` or more from its edge."""
    import math

    x, y = p
    inside = False
    n = len(ring)
    nearest = math.inf
    for i in range(n):
        ax, ay = ring[i]
        bx, by = ring[(i + 1) % n]
        if (ay > y) != (by > y):
            cross = ax + (y - ay) * (bx - ax) / (by - ay)
            if x < cross:
                inside = not inside
        dx, dy = bx - ax, by - ay
        length2 = dx * dx + dy * dy
        t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / length2))
        nearest = min(nearest, math.hypot(x - ax - t * dx, y - ay - t * dy))
    return inside and nearest >= margin


def _layer_names(layer: str, layers: Any) -> list[str]:
    """The layer names asked for: ``layers`` (a list, or a JSON list sent
    as text, as a client sent it), else the single ``layer``."""
    import json

    if isinstance(layers, str):
        text = layers.strip()
        try:
            layers = (
                json.loads(text)
                if text.startswith("[")
                else [p for p in (q.strip() for q in text.split(",")) if p]
            )
        except ValueError:
            layers = [text]
    names = [str(n).strip() for n in (layers or []) if str(n).strip()]
    if not names and layer:
        names = [layer]
    return names


#: Altium's text anchors, in its own order (TTextAutoposition).
_TEXT_ANCHORS = (
    "manual",
    "top_left",
    "center_left",
    "bottom_left",
    "top_center",
    "center",
    "bottom_center",
    "top_right",
    "center_right",
    "bottom_right",
)


def _text_anchor(value: Any) -> int | None:
    """An anchor name or number to Altium's number, or None."""
    text = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    if text in _TEXT_ANCHORS:
        return _TEXT_ANCHORS.index(text)
    if text.isdigit() and int(text) < len(_TEXT_ANCHORS):
        return int(text)
    return None


#: Board editor display preferences: argument name to Altium's.
_PCB_VIEW_OPTIONS = {
    "show_pad_nets": "ShowPadNets",
    "show_pad_numbers": "ShowPadNumbers",
    "show_via_nets": "ShowViaNets",
    "show_test_points": "ShowTestPoints",
    "single_layer_mode": "SingleLayerMode",
    "show_special_strings": "DisplaySpecialStrings",
    "highlight_in_net_color": "UseNetColorForHighlight",
    "highlight_full": "HighlightFull",
    "highlight_whole_net": "ShowAllPrimitivesInHighlightedNets",
    "show_component_reference_point": "ShowComponentRefPoint",
    "plane_draw_mode": "PlaneDrawMode",
    "pad_types_display": "PadTypesDisplayMode",
    "from_tos_display": "FromTosDisplayMode",
    "layer_name_display": "LayerNameDisplayMode",
    "draft_track_threshold_mils": "DraftTrackThreshold",
    "show_invisible_objects": "ShowInvisibleObjects",
    "transparent_layers": "UseTransparent",
    "clean_redraw": "CleanRedraw",
    "redraw_layer_on_toggle": "RedrawLayerOnToggle",
    "text_as_box_below": "TextToRectSize",
    "pad_net_font": "PadViaFontName",
    "pad_net_min_font_size": "PadViaMinFontSize",
    "pad_net_font_color": "PadViaFontColor",
    "pad_net_font_background": "PadViaFontBkColor",
    "default_truetype_font": "DefaultTTFont",
    "board_area_color": "BoardAreaColor",
    "board_line_color": "BoardLineColor",
    "sheet_area_color": "SheetAreaColor",
    "sheet_line_color": "SheetLineColor",
}

#: Object kinds pcb_view_options draws full, draft or hidden: the script
#: takes each as the option ``DrawMode.<kind>``. Altium keeps one draw
#: mode per kind for the whole editor, not per board.
_PCB_DRAW_MODE_KINDS = (
    "arc",
    "fill",
    "pad",
    "polygon",
    "dimension",
    "text",
    "track",
    "via",
    "coordinate",
    "region",
    "body",
)
_PCB_DRAW_MODES = ("full", "draft", "hidden")
_DRAW_MODE_ARG = "draw_mode_"


def _draw_mode_values(draw_modes: Any) -> tuple[dict[str, str], dict[str, Any] | None]:
    """``draw_modes`` as run_options values (``draw_mode_<kind>``), or a
    refusal when it is not a dict of offered kinds to offered modes.
    Nothing is sent when a refusal comes back."""
    if draw_modes is None:
        return {}, None
    if not isinstance(draw_modes, dict):
        return {}, {"ok": False, "reason": "draw_modes is {kind: full, draft or hidden}"}
    values: dict[str, str] = {}
    for kind, mode in draw_modes.items():
        key = kind.strip().lower() if isinstance(kind, str) else kind
        if key not in _PCB_DRAW_MODE_KINDS:
            return {}, {
                "ok": False,
                "reason": (
                    f"draw_modes: {kind!r} is not a kind offered; the kinds are "
                    + ", ".join(_PCB_DRAW_MODE_KINDS)
                ),
            }
        word = mode.strip().lower() if isinstance(mode, str) else mode
        if word not in _PCB_DRAW_MODES:
            return {}, {
                "ok": False,
                "reason": (f"draw_modes: {kind} is full, draft or hidden, not {mode!r}"),
            }
        values[_DRAW_MODE_ARG + key] = word
    return values, None


def _draw_modes_out(reply: Any) -> Any:
    """Move the draw modes out of ``options`` into ``draw_modes`` (one per
    kind), and name them ``draw_modes.<kind>`` in ``not_applied`` and
    ``refused``."""
    if not isinstance(reply, dict):
        return reply
    options = reply.get("options")
    if isinstance(options, dict):
        reply["draw_modes"] = {
            kind: options.pop(_DRAW_MODE_ARG + kind, None) for kind in _PCB_DRAW_MODE_KINDS
        }
    for key in ("not_applied", "refused"):
        if isinstance(reply.get(key), list):
            reply[key] = [
                "draw_modes." + k[len(_DRAW_MODE_ARG) :]
                if isinstance(k, str) and k.startswith(_DRAW_MODE_ARG)
                else k
                for k in reply[key]
            ]
    return reply


#: The board display units pcb_board_options takes.
_DISPLAY_UNITS = ("mil", "mm", "toggle")

#: Board editor editing preferences: argument name to Altium's.
_PCB_EDIT_OPTIONS = {
    "rotation_step": "RotationStep",
    "undo_levels": "UndoRedoStackSize",
    "protect_locked": "ProtectLockedPrimitives",
    "select_only_visible": "OnlySelectVisible",
    "click_clears_selection": "ClickClearsSelection",
    "double_click_runs_inspector": "DoubleClickRunsInspector",
    "snap_to_centre": "SnapToCentre",
    "allow_duplicate_designators": "DuplicateDesignatorsAllowed",
    "auto_pan": "AutoPan",
    "drag_mode": "DragMode",
    "component_move": "ComponentMoveKind",
    "confirm_delete": "QuestionDelete",
    "confirm_global_edit": "QuestionGlobalChange",
    "confirm_drag": "QuestionDrag",
    "confirm_selection_memory_clear": "ConfirmSelectionMemoryClear",
    "shift_to_select": "MustHoldShiftToSelect",
    "global_edit_includes_arcs": "GlobalEditIncludeArcsWithTracks",
    "pick_nearest_component": "NearestComponent",
    "defaults_permanent": "DefaultPrimsPermanent",
    "check_board_on_load": "ValidateOnLoad",
    "netlist_remove_unconnected_parts": "DeleteUnconnectedComps",
    "netlist_remove_unconnected_objects": "DeleteUnconnectedPrims",
    "netlist_check_footprints": "CheckPatterns",
    "netlist_check_comments": "CheckComments",
    "auto_pan_mode": "AutoPanMode",
    "auto_pan_step": "AutoPanSmallStep",
    "auto_pan_big_step": "AutoPanLargeStep",
    "auto_pan_speed": "AutoPanSpeed",
    "pour_redraw_threshold": "PolygonThreshold",
    "online_drc": "DoOnlineDRC",
}


def _option_number_refusal(counts: dict[str, Any], colors: dict[str, Any]) -> dict[str, Any] | None:
    """A refusal for a whole number below 0 or a colour outside 0 to
    16777215 (Altium's colour number), else None."""
    for key, value in counts.items():
        if value is not None and value < 0:
            return {"ok": False, "reason": f"{key} is 0 or more"}
    for key, value in colors.items():
        if value is not None and not 0 <= value <= 0xFFFFFF:
            return {"ok": False, "reason": f"{key} is a colour from 0 to 16777215"}
    return None


#: Paste and paste-array preferences: argument name to Altium's.
_PCB_PASTE_OPTIONS = {
    "paste_same_net": "Paste_InSameNet",
    "paste_same_class": "Paste_InSameClass",
    "paste_same_layer": "Paste_OnSameLayer",
    "paste_same_designator": "Paste_HasSameDesignator",
    "repeat_count": "RepeatCountDefault",
    "repeat_increment": "RepeatInc",
    "repeat_circular": "RepeatCircular",
    "repeat_angle": "RepeatDegrees",
    "repeat_rotate": "RepeatRotateItem",
    "repeat_x_mils": "RepeatX",
    "repeat_y_mils": "RepeatY",
}

#: Board editor routing preferences: argument name to Altium's.
_PCB_ROUTE_OPTIONS = {
    "route_mode": "InteractiveRouteMode",
    "plow_through_pours": "PlowThroughPolygons",
    "auto_via": "AutoVia",
    "shove_depth": "PlaceShoveDepth",
    "lock_pre_routes": "LockPreRoutes",
    "delete_dead_ends": "DeleteDeadEnds",
    "smart_track_ends": "UseSmartTrackEnds",
}

#: The board's Gerber settings: argument name to Altium's.
_GERBER_OPTIONS = {
    "units": "GerberUnits",
    "decimals": "GerberDecs",
    "sort_output": "SortOutput",
    "software_arcs": "UseSoftwareArcs",
    "centre_on_film": "CenterPhotoPlots",
    "embed_apertures": "EmbedApertures",
    "panelize": "Panelize",
    "g54": "G54",
    "relief_shapes_allowed": "ReliefShapesAllowed",
    "flash_pads_only": "PadsFlashOnly",
    "flash_all_fills": "FlashAllFills",
    "plus_tolerance_mils": "PlusTol",
    "minus_tolerance_mils": "MinusTol",
    "film_x_mils": "FilmSizeX",
    "film_y_mils": "FilmSizeY",
    "border_mils": "BorderSize",
    "max_aperture_mils": "MaxAperSize",
}

#: The board's print settings: argument name to Altium's.
_PRINT_OPTIONS = {
    "scale": "Scale",
    "scale_to_fit_page": "ScaleToFitPage",
    "x_correction": "XCorrect",
    "y_correction": "YCorrect",
    "show_holes": "ShowHoles",
    "printer_fonts": "UsePrinterFonts",
    "software_arcs": "UseSoftwareArcs",
    "pad_nets": "PlotPadNets",
    "pad_numbers": "PlotPadNumbers",
    "border_mils": "cBorderSize",
    "composite_type": "CompositeType",
    "batch_type": "BatchType",
}

#: The Testpoint Style rule settings pcb_set_rule_properties takes, and
#: whether each is a switch (else a length in mils).
_TESTPOINT_SETTINGS = {
    "min_size_mils": False,
    "max_size_mils": False,
    "preferred_size_mils": False,
    "min_hole_mils": False,
    "max_hole_mils": False,
    "preferred_hole_mils": False,
    "grid_mils": False,
    "grid_tolerance_mils": False,
    "min_spacing_mils": False,
    "body_clearance_mils": False,
    "edge_clearance_mils": False,
    "under_component": True,
    "use_grid": True,
}


async def _teardrop_count(bridge) -> int | None:
    """Teardrop objects on the active board; None if any count failed."""
    total = 0
    for kind in ("eRegionObject", "eTrackObject", "eArcObject"):
        reply = await bridge.send_command_async(
            "generic.get_object_count",
            {"object_type": kind, "scope": "active_doc", "filter": "TearDrop=true"},
        )
        if not isinstance(reply, dict) or not isinstance(reply.get("count"), int):
            return None
        total += reply["count"]
    return total


async def _teardrops(action: str, scope: str, options: dict[str, bool | None]) -> dict[str, Any]:
    """Run the Teardrops dialog for ``action`` (Add or Remove)."""
    from ...ui.dialog_answer import Check, Press
    from ..answering import send_answering

    where = {"all": "All", "selected": "Selected only"}.get(scope.strip().lower())
    if where is None:
        return {"ok": False, "reason": "scope is 'all' or 'selected'"}
    steps = [Check(action), Check(where)]
    steps += [Check(label, bool(on)) for label, on in options.items() if on is not None]
    steps += [Check("Generate report", False), Press("OK", closes=True)]
    bridge = get_bridge()
    before = await _teardrop_count(bridge)
    # Altium does not run the Teardrops command while the board is in 3D
    # view: no dialog came up and the call returned as if it had worked.
    view = await bridge.send_command_async("generic.switch_view", {"mode": "2d"})
    if isinstance(view, dict) and view.get("success") is False:
        return view
    result, driven = await send_answering(bridge, "pcb.teardrops", {}, "Teardrops", steps)
    if not isinstance(result, dict):
        return result
    result["teardrops_before"] = before
    result["teardrops_after"] = await _teardrop_count(bridge)
    result["view"] = "2d"
    if driven is not None:
        result["dialog"] = driven
        result.pop("note", None)
        if not driven.get("appeared", True):
            result["ok"] = False
            result["reason"] = "the Teardrops dialog did not come up, so nothing was " + (
                "added" if action == "Add" else "removed"
            )
    return result


async def _rule_edit(tool: str, args: dict[str, Any], command: str, params: dict[str, Any]) -> Any:
    """Run a command that edits design rules and log what it changed."""
    from ...export.drc_rules import logged_rule_edit

    bridge = get_bridge()
    return await logged_rule_edit(
        bridge, tool, args, lambda: bridge.send_command_async(command, params)
    )


def _pour_choice(index: Any, name: str) -> dict[str, Any] | None:
    """A refusal when neither a valid index nor a name picks a pour."""
    if index is not None and (isinstance(index, bool) or not isinstance(index, int) or index < 0):
        return {"ok": False, "reason": "index counts from 0"}
    if index is None and not name.strip():
        return {
            "ok": False,
            "reason": "give the pour's name or its index (pcb_get_polygons lists both)",
        }
    return None


def _pour_params(index: int | None, name: str) -> dict[str, Any]:
    """The bridge's pour selector: index and / or the trimmed name."""
    ask: dict[str, Any] = {}
    if index is not None:
        ask["index"] = str(index)
    if name.strip():
        ask["name"] = name.strip()
    return ask


async def apply_geometry_map(
    map_path: str,
    board_path: str,
    tolerance_mil: float = 0.01,
    angle_tolerance_deg: float = 1e-4,
    dry_run: bool = False,
    repour: bool = True,
    region_shape: str = "rebuild",
    kinds: str = "",
    layer: str = "",
    nets: str = "",
    selected: bool = False,
    name: str = "",
    bounds: str = "",
) -> dict[str, Any]:
    """What pcb_apply_geometry_map does; callable from other tools."""
    import codecs
    import locale
    from pathlib import Path

    from ...atomicfile import replace_with_retry
    from ...geometry_map import build_edits, parse_dump

    try:
        geometry_map = json.loads(Path(map_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {"success": False, "error": f"could not read the map: {e}"}
    if not isinstance(geometry_map, dict):
        return {"success": False, "error": "the map must be a JSON object"}
    from ...layout import staircase

    new_tracks = [
        {
            "x1": c["geom"][0],
            "y1": c["geom"][1],
            "x2": c["geom"][2],
            "y2": c["geom"][3],
            "width": c.get("width", 10),
            "layer": c.get("layer", ""),
            "net": c.get("net", ""),
            "stub": c.get("stub", False),
        }
        for c in geometry_map.get("create") or []
        if isinstance(c, dict)
        and c.get("kind") == "track"
        and isinstance(c.get("geom"), list)
        and len(c["geom"]) == 4
        and str(c.get("net") or "").strip()
    ]
    stairs = staircase.find(new_tracks)
    if stairs["staircase_count"]:
        return staircase.refusal(stairs, "The map's create list")
    shorts = staircase.short(new_tracks)
    if shorts["short_track_count"]:
        return staircase.short_refusal(shorts, "The map's create list")

    bridge = get_bridge()
    workspace = Path(bridge.config.workspace_dir)
    dump_path = workspace / "geometry_dump.tsv"
    dump_params = {"out_path": str(dump_path), "board_path": board_path}
    if kinds.strip():
        dump_params["kinds"] = kinds.strip()
    if layer.strip():
        dump_params["layer"] = layer.strip()
    if nets.strip():
        dump_params["nets"] = nets.strip()
    if selected:
        dump_params["selected"] = "true"
    if name.strip():
        dump_params["name"] = name.strip()
    if bounds.strip():
        dump_params["bounds"] = bounds.strip()
    dumped = await bridge.send_command_async(
        "pcb.dump_free_primitives", dump_params, timeout=_GEOMETRY_MAP_TIMEOUT
    )
    if not isinstance(dumped, dict) or "tracks" not in dumped:
        return dumped
    # TStringList.SaveToFile writes the ANSI code page.
    dump = parse_dump(
        dump_path.read_text(encoding=locale.getpreferredencoding(False), errors="replace")
    )

    lines, match = build_edits(geometry_map, dump, tolerance_mil, angle_tolerance_deg)
    result: dict[str, Any] = {
        "board": dumped.get("board", ""),
        "dry_run": dry_run,
        "dumped": dumped,
        "match": match,
    }
    if dry_run or not lines:
        return result
    # One value Altium cannot hold means the map is wrong somewhere, and
    # applying the rest can leave a board half changed: the deletes of
    # an outline whose replacement was refused.
    out_of_range = {
        kind: rep["out_of_range"]
        for kind, rep in match.items()
        if isinstance(rep, dict) and rep.get("out_of_range")
    }
    if out_of_range:
        result["success"] = False
        result["error"] = (
            "nothing applied: the map holds values outside Altium's "
            "coordinate range (+/-214,748 mil), listed in match[kind]."
            "samples. Fix them (draw a near-straight arc as a line) and "
            "run again."
        )
        result["out_of_range"] = out_of_range
        return result

    edits_path = workspace / "geometry_edits.tsv"
    tmp = edits_path.with_suffix(".tmp")
    # The mark is what makes LoadFromStream read UTF-8, for a new text.
    tmp.write_bytes(codecs.BOM_UTF8 + ("\n".join(lines) + "\n").encode("utf-8"))
    replace_with_retry(str(tmp), edits_path)
    apply_params = {
        "in_path": str(edits_path),
        "board_path": board_path,
        "region_shape": region_shape,
    }
    if not repour:
        apply_params["repour"] = "false"
    result["apply"] = await bridge.send_command_async(
        "pcb.apply_free_primitives", apply_params, timeout=_GEOMETRY_MAP_TIMEOUT
    )
    # Each refused create named by its entry in the map, not its line.
    order = (match.get("create") or {}).get("line_entries") or []
    applied = result["apply"]
    if isinstance(applied, dict) and applied.get("create_refused"):
        for item in applied["create_refused"]:
            n = item.get("create")
            if isinstance(n, int) and 0 <= n < len(order):
                item["entry"] = order[n]
    return result


def register_pcb_tools(mcp):
    """Register PCB tools with the MCP server.

    The tools live in this package's modules, one per subject.
    """
    from . import board, copper, nets, outputs, placement, pours, rules, stackup, text, view

    nets.register(mcp)
    view.register(mcp)
    rules.register(mcp)
    board.register(mcp)
    stackup.register(mcp)
    outputs.register(mcp)
    placement.register(mcp)
    text.register(mcp)
    pours.register(mcp)
    copper.register(mcp)

    # The calculators live in their own module; registered here so they
    # keep their place in the listing.
    from ..pcb_calc import _register_calculators

    _register_calculators(mcp)


def _dimension_values(
    *,
    angle=None,
    label=None,
    shape=None,
    sector=None,
    size=None,
    radius=None,
    text_height=None,
    line_width=None,
    unit="",
    precision=None,
    prefix=None,
    suffix=None,
) -> dict[str, str]:
    """The style and kind values of pcb_create_dimension / pcb_edit_dimension."""
    out: dict[str, str] = {}
    if angle is not None:
        out["angle"] = f"{float(angle):g}"
    if label is not None:
        out["label"] = str(label)
    if shape is not None:
        out["shape"] = dimensions.shape_code(shape)
    if sector is not None:
        if int(sector) not in (1, 2, 3, 4):
            raise ValueError("sector is 1, 2, 3 or 4")
        out["sector"] = str(int(sector))
    for key, value in (
        ("size", size),
        ("radius", radius),
        ("text_height", text_height),
        ("line_width", line_width),
    ):
        if value is not None:
            if float(value) <= 0:
                raise ValueError(f"{key} must be above 0")
            out[key] = format_length(value)
    if unit:
        out["unit"] = dimensions.unit_code(unit)
    if precision is not None:
        if not 0 <= int(precision) <= 6:
            raise ValueError("precision is 0 to 6")
        out["precision"] = str(int(precision))
    if prefix is not None:
        out["prefix"] = str(prefix)
    if suffix is not None:
        out["suffix"] = str(suffix)
    return out
