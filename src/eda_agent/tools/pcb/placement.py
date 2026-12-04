# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""PCB component placement, bodies, replication and panels.

Part of the pcb tools; see the package docstring.
"""

from __future__ import annotations

import json
import math
from typing import Any

from pydantic import ValidationError

from ...bridge import get_bridge
from ...placement import (
    BoardRegion,
    PlaceComp,
    PlaceNet,
    PlaceOptions,
    PlacePin,
    hpwl,
    overlap_pair_count,
    plan_placement,
    rotate_offset,
)
from ..datasheet_hints import tag_response
from ..library import _mils
from . import (
    _LABEL_FIELDS,
    FILTER_VARIANT_SELECT,
    _build_decoupling_report,
    _build_net_length_report,
    _build_objective_report,
    _build_placement_summary,
    _build_ratsnest_report,
)


def register(mcp):
    """Register these 22 pcb tools."""

    @mcp.tool()
    async def pcb_find_same_package(designator: str = "") -> dict[str, Any]:
        """Find placed parts that share a package, as Altium judges it.

        Useful before copying a layout between repeated channels: parts
        with the same package can take each other's placement.

        Args:
            designator: One part, to list the parts with its package.
                Empty lists every group of two or more.

        Returns:
            With a designator: ``footprint`` and ``same_package``.
            Without: ``groups`` (``footprint``, ``count``,
            ``designators``), ``group_count``, ``parts_examined`` and
            ``parts_without_hash``.
        """
        params: dict[str, Any] = {}
        if designator.strip():
            params["designator"] = designator.strip()
        return await get_bridge().send_command_async("pcb.find_same_package", params, timeout=120.0)

    @mcp.tool()
    async def pcb_get_components(body_heights: str = "max") -> dict[str, Any]:
        """Get all components from the active PCB with position and properties.

        DATASHEET DISCIPLINE: The response carries a `_datasheet_guidance`
        block. Before drawing any conclusion about a listed part's
        electrical behavior, pin function, or voltage rating, fetch its
        manufacturer datasheet (use WebSearch + WebFetch if you don't
        already have it). Library metadata here is NOT authoritative.

        Returns:
            Dictionary with "components" array (each with designator, x, y,
            rotation, layer, footprint, bbox, and bbox_no_name_comment: the
            box without the part's designator and comment) and "count", plus
            `_datasheet_guidance` + `_datasheet_parts`.

            Two heights, in mils above the part's own side of the board,
            and neither is chosen for you: ``height_mils`` is the
            footprint's Height field as entered in the library, and
            ``model_height_mils`` the tallest 3D body (STEP or extruded;
            null without one). ``height_mismatch`` is true when they
            differ; ``body_count`` says how many bodies were read and
            ``step_body_count`` how many are STEP models. Either height
            can be wrong for a given part: check the datasheet when it
            matters. ``basic_3d_models`` names the footprints placed with
            only extruded, cylinder or sphere bodies when the Config tab
            does not allow basic 3D models: tell the user and ask before
            replacing any.

        Args:
            body_heights: ``max`` (default) gives the tallest body per
                part; ``all`` adds ``bodies``: identifier, kind (step,
                extruded, cylinder, sphere), layer, standoff_mils,
                overall_mils.
        """
        mode = (body_heights or "max").strip().lower()
        if mode not in ("max", "all"):
            return {
                "ok": False,
                "reason": f"body_heights must be 'max' or 'all', got {body_heights!r}",
            }
        from ...preferences import basic_3d_models_report, is_basic_3d_model

        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_components", {"body_heights": mode})
        if isinstance(result, dict):
            basic: dict[str, list[str]] = {}
            for comp in result.get("components") or []:
                if "step_body_count" in comp and is_basic_3d_model(
                    int(comp.get("body_count") or 0), int(comp.get("step_body_count") or 0)
                ):
                    basic.setdefault(str(comp.get("footprint") or ""), []).append(
                        str(comp.get("designator") or "")
                    )
            report = basic_3d_models_report(list(basic))
            if report:
                report["basic_3d_models"]["parts"] = {
                    fp: sorted(des) for fp, des in sorted(basic.items()) if fp
                }
                result.update(report)
        return tag_response(result, components=result, context="pcb_get_components")

    @mcp.tool()
    async def pcb_move_components(
        moves: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Move and/or rotate MANY PCB components in ONE IPC round-trip.

        One Altium transaction for the whole list.

        Args:
            moves: List of move dicts. Each dict supports:
                designator (required) , target component
                x        (optional)   , new X in the session's unit
                y        (optional)   , new Y in the session's unit
                rotation (optional)   , new rotation in degrees

            Example:
                [
                  {"designator": "U1", "x": 5000, "y": 5000, "rotation": 0},
                  {"designator": "R1", "x": 5200, "y": 4800},
                  {"designator": "C1", "rotation": 90},
                ]

        Returns:
            Dictionary with per-designator results and a count.
        """
        # Pack each move as comma-separated fields: designator,x,y,rotation
        # (empty field = leave that property unchanged). Moves joined by '|'.
        # This format is unambiguous and matches PCB_PlaceTracks.
        ops: list[str] = []
        for m in moves:
            desig = str(m.get("designator", "")).strip()
            if not desig:
                continue
            # Moves are comma-packed then pipe-joined, and this MOVES
            # components: a designator carrying either delimiter would
            # re-shape into a different move whose fragment can match a
            # real part. Refuse rather than strip ('R|1' stripped is
            # 'R1', a real component).
            if "," in desig or "|" in desig:
                return {
                    "ok": False,
                    "reason": f"designator {desig!r} contains ',' or '|', "
                    "which are the wire-format separators; a "
                    "fragment could move another component, so the "
                    "call is refused",
                    "moves_applied": 0,
                }
            x_str = _mils(m["x"]) if "x" in m and m["x"] is not None else ""
            y_str = _mils(m["y"]) if "y" in m and m["y"] is not None else ""
            rot_str = str(m["rotation"]) if "rotation" in m and m["rotation"] is not None else ""
            if x_str == "" and y_str == "" and rot_str == "":
                continue
            ops.append(f"{desig},{x_str},{y_str},{rot_str}")

        if not ops:
            return {"error": "No valid moves provided", "moves_applied": 0}

        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.batch_move_components",
            {"moves": "|".join(ops)},
        )
        return result

    @mcp.tool()
    async def pcb_place_ring(
        designators: list[str],
        center_x: float,
        center_y: float,
        radius: float,
        start_angle: float = 90.0,
        clockwise: bool = True,
        span: float = 360.0,
        rotation: float | None = None,
        rotation_offset: float = 0.0,
        side: str = "",
    ) -> dict[str, Any]:
        """Place parts evenly round a circle (or an arc of one), in order.

        For rings of LEDs, buttons or mounting features: the first part at
        ``start_angle`` (degrees, 0 = +X, 90 = +Y), the rest every
        ``span / n`` degrees (``span / (n - 1)`` for an arc short of a full
        turn, so both ends are used), clockwise by default. Each part
        faces the centre the same way (its rotation follows its angle plus
        ``rotation_offset``), unless ``rotation`` fixes one rotation for
        all. Placed with the exact batch placement of pcb_move_components
        (side, then turn, then origin) and read back.

        Args:
            designators: the parts, in ring order.
            center_x, center_y: the circle's centre, mils.
            radius: mils.
            start_angle: the first part's angle, degrees.
            clockwise: direction round the ring.
            span: degrees covered (360 for a full ring).
            rotation: one rotation for every part, instead of following
                the ring.
            rotation_offset: added to each part's angle when following
                the ring (0 turns a part's +X outward).
            side: "top" or "bottom" for every part; empty keeps each.

        Returns:
            The batch placement reply, plus ``positions`` [{designator, x,
            y, rotation}] as sent.
        """

        refs = [str(d).strip() for d in designators if str(d).strip()]
        if not refs:
            return {"error": "no designators", "applied": 0}
        n = len(refs)
        full = abs(span) >= 360.0 - 1e-9
        step = span / n if full or n == 1 else span / (n - 1)
        sign = -1.0 if clockwise else 1.0
        positions = []
        for k, ref in enumerate(refs):
            a = start_angle + sign * step * k
            x = center_x + radius * math.cos(math.radians(a))
            y = center_y + radius * math.sin(math.radians(a))
            rot = rotation if rotation is not None else (a + rotation_offset)
            positions.append(
                {
                    "designator": ref,
                    "x": round(x, 3),
                    "y": round(y, 3),
                    "rotation": round(rot % 360.0, 3),
                }
            )
        ops = []
        layer = {"top": "TopLayer", "bottom": "BottomLayer"}.get(side.strip().lower(), "")
        for p in positions:
            ops.append(
                f"{p['designator']},{round(p['x'])},{round(p['y'])},{p['rotation']:g},{layer}"
            )
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.import_placement", {"placements": "|".join(ops)}
        )
        if isinstance(result, dict):
            result["positions"] = positions
        return result

    @mcp.tool()
    async def pcb_import_placement(
        placements: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Position components from a coordinate list (pick-and-place import).

        The inverse of `pcb_export_coordinates`. Each entry repositions a
        component already on the board, by designator. Absolute coordinates in
        mils, rotation in degrees; supplying `side`/`layer` flips the component
        to that side (a part already there is left alone).

        Applied in the order that gives an exact result: the side first, then
        the rotation, then the move. ``rotation`` is the FINAL rotation as
        Altium shows it, after any flip, and x/y are the component origin
        exactly, whatever the flip and the turn did to it (both move an
        asymmetric part). A part given only a side or a rotation keeps its
        origin. Every part is read back.

        A FLIP MIRRORS THE PART LEFT-RIGHT (seen from the top) about its
        origin, and Altium changes the rotation it reports: a part facing
        +Y in its library faces +Y on either side at the same rotation,
        one facing +X faces -X on the bottom. For a connector, read the
        pads back (pcb_get_component_pads) to confirm which way it faces.

        Args:
            placements: list of dicts, each supporting:
                designator (required)
                x        (optional) , X in mils
                y        (optional) , Y in mils
                rotation (optional) , degrees
                side     (optional) , "top" or "bottom"
                layer    (optional) , "TopLayer" / "BottomLayer" (overrides side)

        Returns:
            ``applied``, ``failed``, ``unknown_layers``, and ``mismatched``
            with ``mismatches`` (the first 20: designator, what is wrong,
            and the read-back x, y, rotation and layer).
        """
        ops: list[str] = []
        for p in placements:
            desig = str(p.get("designator", "")).strip()
            if not desig:
                continue
            x_str = _mils(p["x"]) if p.get("x") is not None else ""
            y_str = _mils(p["y"]) if p.get("y") is not None else ""
            rot_str = str(p["rotation"]) if p.get("rotation") is not None else ""
            layer = p.get("layer")
            if not layer and p.get("side") is not None:
                side = str(p["side"]).strip().lower()
                layer = "BottomLayer" if side in ("bottom", "bot", "b") else "TopLayer"
            layer_str = str(layer) if layer else ""
            ops.append(f"{desig},{x_str},{y_str},{rot_str},{layer_str}")
        if not ops:
            return {"error": "No valid placements provided", "applied": 0}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.import_placement", {"placements": "|".join(ops)}
        )

    @mcp.tool()
    async def pcb_panelize(
        child_path: str,
        board_width_mils: float,
        board_height_mils: float,
        rows: int = 2,
        cols: int = 2,
        col_gap_mils: float = 100,
        row_gap_mils: float = 100,
        border_mils: float = 200,
        tooling_holes: bool = True,
        fiducials: bool = True,
    ) -> dict[str, Any]:
        """Build a production panel on the CURRENT (blank) PCB document.

        Open a new empty .PcbDoc and run this on it. Creates an embedded-board
        array of `child_path`, a rectangular panel outline, corner tooling
        holes, and fiducials. Supply the source board size
        (`board_width_mils` / `board_height_mils`).

        Args:
            child_path: path to the source .PcbDoc to array.
            board_width_mils, board_height_mils: source board size (mils).
            rows, cols: array dimensions.
            col_gap_mils, row_gap_mils: spacing between adjacent boards.
            border_mils: rail width around the array (also half the tooling inset).
            tooling_holes, fiducials: whether to add them.

        Returns:
            {"panel_width_mils", "panel_height_mils", "rows", "cols",
             "tooling_holes", "fiducials"}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.panelize",
            {
                "child_path": child_path,
                "board_width_mils": board_width_mils,
                "board_height_mils": board_height_mils,
                "rows": rows,
                "cols": cols,
                "col_gap_mils": col_gap_mils,
                "row_gap_mils": row_gap_mils,
                "border_mils": border_mils,
                "tooling_holes": tooling_holes,
                "fiducials": fiducials,
            },
        )

    @mcp.tool()
    async def pcb_plan_placement(
        designators: list[str] | None = None,
        fixed: list[str] | None = None,
        region: dict[str, float] | None = None,
        iterations: int = 400,
        grid_mils: float = 5.0,
        clearance_mils: float = 15.0,
        max_net_fanout: int = 0,
        exclude_nets: list[str] | None = None,
        critical_nets: list[str] | None = None,
        critical_weight: float = 3.0,
        edge_parts: dict[str, str] | None = None,
        keepout_groups: dict[str, str] | None = None,
        match_groups: dict[str, str] | None = None,
        match_roles: dict[str, str] | None = None,
        plan_json: str | dict | None = None,
        reseed_grid: bool = False,
        optimize_rotation: bool = True,
        engine: str = "refine",
        restarts: int = 1,
        render_png: str | None = None,
        apply: bool = False,
    ) -> dict[str, Any]:
        """Auto-place components to shorten wirelength, legally. Dry-run by
        default: returns proposed moves and metrics, changes nothing.

        Reads the netlist and each footprint's real bounding box, then
        minimises half-perimeter wirelength (HPWL) inside the outline with
        no same-layer overlaps. Parts on opposite layers may overlap.
        Workflow: run with apply=False, check ``summary``,
        ``hpwl_improvement_pct``, ``overlap_pairs_after`` and ``moves``,
        then run again with apply=True to commit in one transaction.

        Args:
            designators: Only these move; the rest stay put but still pull
                their nets and block overlaps. Default: all but ``fixed``.
            fixed: Designators held in place. You choose them; nothing is
                guessed from prefixes.
            region: Bounds {x1, y1, x2, y2} in mils. Default: the board
                outline's bounding box.
            iterations: Relaxation steps (default 400).
            grid_mils: Snap grid for final positions (default 5).
            clearance_mils: Extra spacing between parts (default 15).
            max_net_fanout: Ignore nets on more components than this
                (0 = keep all; ~20 drops power planes).
            exclude_nets: Net names to ignore, e.g. ["GND"].
            critical_nets: Nets whose pull is multiplied by
                ``critical_weight`` so they come out shortest.
            critical_weight: Multiplier for critical nets (default 3,
                clamped to 1..20).
            edge_parts: {refdes: "L"|"R"|"T"|"B"}: seat a part against that
                board edge (connectors, mounting holes).
            keepout_groups: {refdes: group}: parts in different groups are
                pushed apart, e.g. switching vs analog. construct only.
            match_groups: {refdes: group}: parts in one group are kept
                adjacent even without a shared net (matched pairs).
                construct only.
            match_roles: {refdes: role} within a match group (e.g. A/B):
                drives each role's centroid together for a common-centroid
                (ABBA) layout. Needs match_groups; construct only.
            plan_json: Your DesignPlan (JSON or dict). Adds match groups
                from differential nets and keepout groups from analog vs
                digital roles; explicit groups win. Echoed in
                ``auto_constraints``.
            reseed_grid: Re-place from scratch instead of refining current
                positions (unplaced or scrambled boards only).
            optimize_rotation: Also pick 0/90/180/270 per top-side part to
                point pins at their nets (default True).
            engine: "refine" (default) nudges current positions;
                "construct" places from scratch with a multi-term objective
                (wirelength, overlap, edge, decoupling, connectors,
                thermal) and sizes the board.
            restarts: construct only: run this many seeded restarts and
                keep the best legal result (default 1).
            render_png: Path for a preview image of the proposal, returned
                as ``preview_png`` (``preview_error`` on failure).
            apply: Commit the moves (default False).

        Returns:
            ``dry_run``, ``engine``, counts (component, movable, fixed,
            net, pin), ``summary`` (read first), ``hpwl_before/after`` and
            ``hpwl_improvement_pct``, ``overlap_pairs_before/after``,
            ``objective_report`` (each term unweighted plus
            ``weighted_total``, ``legal``, ``utilization``),
            ``net_length_report`` (``longest_nets``,
            ``critical_net_spans``), ``ratsnest`` (``signal_crossings``
            predicts layer changes), ``decoupling_report`` ([{decap, ic,
            distance_mils}], worst first, found from connectivity),
            ``suggested_board`` (construct only), ``moved_count``,
            ``rotated_count``, ``moves`` [{designator, from, to}] in
            mils/degrees, ``region``, ``notes``, and ``apply_result`` when
            applied.
        """
        bridge = get_bridge()

        comp_resp = await bridge.send_command_async("pcb.get_components", {})
        raw_comps = comp_resp.get("components") if isinstance(comp_resp, dict) else None
        if not raw_comps:
            return {
                "error": "NO_COMPONENTS",
                "reason": "pcb.get_components returned no components",
                "raw": comp_resp,
            }

        # Resolve placement region from the board outline if not given.
        region_used: dict[str, float]
        if region and all(k in region for k in ("x1", "y1", "x2", "y2")):
            region_used = {k: float(region[k]) for k in ("x1", "y1", "x2", "y2")}
        else:
            outline = await bridge.send_command_async("pcb.get_board_outline", {})
            br = outline.get("bounding_rect") if isinstance(outline, dict) else None
            if not br:
                return {
                    "error": "NO_BOARD_OUTLINE",
                    "reason": "No board outline; pass an explicit region {x1, y1, x2, y2} in mils.",
                    "raw": outline,
                }
            region_used = {
                "x1": float(br.get("left", 0)),
                "y1": float(br.get("bottom", 0)),
                "x2": float(br.get("right", 0)),
                "y2": float(br.get("top", 0)),
            }

        # Build the solver's component list. Capture each part's centroid,
        # origin, current rotation, bbox (for the pad->component spatial
        # join), and C0 = the centroid's offset from the origin at
        # rotation 0 -- needed to convert a solved (centroid, rotation)
        # back to an Altium move (which sets the origin and rotates about
        # it).
        def _is_orthogonal(deg: float) -> bool:
            return abs(deg % 90.0) < 0.5 or abs((deg % 90.0) - 90.0) < 0.5

        fixed_set = {str(d).strip() for d in (fixed or []) if str(d).strip()}
        selected = {str(d).strip() for d in (designators or []) if str(d).strip()}
        geom: dict[str, dict[str, Any]] = {}
        place_comps: list[PlaceComp] = []
        comp_by_ref: dict[str, PlaceComp] = {}
        all_designators: list[str] = []
        for c in raw_comps:
            ref = str(c.get("designator", "")).strip()
            if not ref:
                continue
            all_designators.append(ref)
            bbox = c.get("bbox") or {}
            try:
                w = max(1.0, float(bbox.get("width", 0)))
                h = max(1.0, float(bbox.get("height", 0)))
                x1 = float(bbox.get("x1", 0))
                y1 = float(bbox.get("y1", 0))
                x2 = float(bbox.get("x2", 0))
                y2 = float(bbox.get("y2", 0))
                ox = float(c.get("x", 0))
                oy = float(c.get("y", 0))
                rot = float(c.get("rotation", 0) or 0)
            except (TypeError, ValueError):
                continue
            cx = (x1 + x2) / 2.0
            cy = (y1 + y2) / 2.0
            layer = str(c.get("layer", "Top")) or "Top"
            # C0 = back-rotated centroid-from-origin vector (rotation 0).
            c0 = rotate_offset(cx - ox, cy - oy, -rot)
            geom[ref] = {
                "cx": cx,
                "cy": cy,
                "ox": ox,
                "oy": oy,
                "rot": rot,
                "c0": c0,
                "bbox": (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)),
                "layer": layer,
            }
            # Fixed if explicitly pinned, or (when a selection is given)
            # not part of the selected set.
            is_fixed = ref in fixed_set or (bool(selected) and ref not in selected)
            pc = PlaceComp(
                ref=ref,
                w=w,
                h=h,
                cx=cx,
                cy=cy,
                layer=layer,
                fixed=is_fixed,
                rotation=rot,
            )
            place_comps.append(pc)
            comp_by_ref[ref] = pc

        if not place_comps:
            return {"error": "NO_PLACEABLE_COMPONENTS", "raw": comp_resp}

        # Build the net graph from the compiled netlist. One batch IPC.
        net_resp = await bridge.send_command_async(
            "project.get_connectivity_batch",
            {"designators": "~~".join(all_designators)},
            timeout=180.0,
        )
        exclude = {str(n).strip().upper() for n in (exclude_nets or [])}
        critical = {str(n).strip().upper() for n in (critical_nets or [])}
        crit_w = max(1.0, min(float(critical_weight), 20.0))
        # refdes -> edge band, validated to the four sides. Tag the matching
        # placed component so the solver seats it against that board edge.
        edge_band_of = {
            str(r).strip(): str(b).strip().upper()[:1]
            for r, b in (edge_parts or {}).items()
            if str(b).strip().upper()[:1] in ("L", "R", "T", "B")
        }
        for ref, band in edge_band_of.items():
            pc = comp_by_ref.get(ref)
            if pc is not None:
                pc.edge = True
                pc.edge_band = band
        # Role-driven auto-constraints: when the planner hands us its plan, we
        # derive the matched-pair (differential) match_groups and the
        # mixed-signal (analog/digital) keepout_groups from the plan's net
        # roles and MERGE them under the explicit args. Explicit tags win on a
        # per-refdes conflict, so the planner can always override. No-op when
        # plan_json is absent or the plan has no differential / mixed-signal
        # structure, so existing callers are unaffected.
        auto_constraints: dict[str, Any] = {}
        if plan_json is not None:
            try:
                from ...design.placement_constraints import (
                    infer_placement_constraints,
                    merge_groups,
                )
                from ...design.plan import DesignPlan

                _payload = plan_json if isinstance(plan_json, dict) else json.loads(plan_json)
                _plan = DesignPlan.model_validate(_payload)
                _c = infer_placement_constraints(_plan)
                match_groups = merge_groups(_c.match_groups, match_groups)
                keepout_groups = merge_groups(_c.keepout_groups, keepout_groups)
                auto_constraints = {
                    "match_groups_inferred": _c.match_groups,
                    "keepout_groups_inferred": _c.keepout_groups,
                }
            except (ValueError, json.JSONDecodeError, ValidationError) as exc:
                auto_constraints = {"plan_json_error": str(exc)}
        # Mixed-signal keep-apart tags: parts in DIFFERENT groups are pushed
        # apart by the separation term (construct engine only). The planner
        # supplies the grouping semantically (e.g. analog vs digital vs RF);
        # the tag string itself is opaque, only equality matters.
        for ref, grp in (keepout_groups or {}).items():
            pc = comp_by_ref.get(str(ref).strip())
            tag = str(grp).strip()
            if pc is not None and tag:
                pc.keepout_group = tag
        # Matched-pair keep-together tags: parts in the SAME group are pulled
        # adjacent even with no shared net (diff pair, current mirror, matched
        # array). Construct engine only.
        for ref, grp in (match_groups or {}).items():
            pc = comp_by_ref.get(str(ref).strip())
            tag = str(grp).strip()
            if pc is not None and tag:
                pc.match_group = tag
        # Common-centroid sub-device roles: within a match_group, parts sharing
        # a role form one matched half (the 'A' transistors vs the 'B' ones of
        # a cross-quad / interdigitated array). Drives the two halves' centroids
        # to coincide so a process/thermal gradient cancels. Needs match_group
        # too -- a role with no group is inert.
        for ref, role in (match_roles or {}).items():
            pc = comp_by_ref.get(str(ref).strip())
            tag = str(role).strip()
            if pc is not None and tag:
                pc.match_role = tag

        def _net_weight(net_name: str) -> float:
            return crit_w if net_name.upper() in critical else 1.0

        net_members: dict[str, list[str]] = {}
        comps_conn = net_resp.get("components") if isinstance(net_resp, dict) else None
        for c in comps_conn or []:
            ref = str(c.get("designator", "")).strip()
            if not ref:
                continue
            for pin in c.get("pins") or []:
                net = str(pin.get("net", "")).strip()
                if not net or net.upper() in exclude:
                    continue
                members = net_members.setdefault(net, [])
                if ref not in members:
                    members.append(ref)

        place_nets: list[PlaceNet] = []
        for net, members in net_members.items():
            if len(members) < 2:
                continue
            if max_net_fanout and len(members) > max_net_fanout:
                continue
            place_nets.append(PlaceNet(tuple(members), name=net, weight=_net_weight(net)))

        # Pin geometry: one board-wide pad query, then a spatial join (pad
        # center -> smallest containing component bbox) + back-rotation to
        # recover rotation-0 local offsets. Needed for rotation
        # optimization AND -- crucially -- to derive the net graph when
        # there is no compiled schematic netlist (a PCB-only / synced-
        # placement board, where connectivity lives on the pads, not in a
        # schematic). Only top-side, orthogonally-placed parts are made
        # rotatable.
        pin_count = 0
        netgraph_from_pads = False
        if optimize_rotation or not net_members:
            pad_resp = await bridge.send_command_async(
                "generic.query_objects",
                {
                    "object_type": "ePadObject",
                    "properties": "X,Y,Net",
                    "scope": "active_doc",
                    "filter": "",
                },
                timeout=120.0,
            )
            pads = pad_resp.get("objects") if isinstance(pad_resp, dict) else None
            bbox_list = [(ref, geom[ref]["bbox"]) for ref in geom]
            pins_by_ref: dict[str, list[PlacePin]] = {}
            pad_net_members: dict[str, list[str]] = {}
            for pad in pads or []:
                try:
                    px = float(pad.get("X"))
                    py = float(pad.get("Y"))
                except (TypeError, ValueError):
                    continue
                net = str(pad.get("Net", "")).strip()
                if not net or net.upper() in exclude:
                    continue
                owner = None
                owner_area = None
                for ref, (bx1, by1, bx2, by2) in bbox_list:
                    if bx1 <= px <= bx2 and by1 <= py <= by2:
                        area = (bx2 - bx1) * (by2 - by1)
                        if owner_area is None or area < owner_area:
                            owner_area = area
                            owner = ref
                if owner is None:
                    continue
                g = geom[owner]
                lx, ly = rotate_offset(px - g["cx"], py - g["cy"], -g["rot"])
                pins_by_ref.setdefault(owner, []).append(PlacePin(lx, ly, net))
                m = pad_net_members.setdefault(net, [])
                if owner not in m:
                    m.append(owner)
            if optimize_rotation:
                for ref, pins in pins_by_ref.items():
                    pc = comp_by_ref[ref]
                    pc.pins = tuple(pins)
                    pc.rotatable = pc.layer.lower().startswith("top") and _is_orthogonal(
                        geom[ref]["rot"]
                    )
                    pin_count += len(pins)
            # No schematic netlist -> build the net graph from PCB pad nets
            # so the spring placement (and rotation) actually optimize.
            if not net_members and pad_net_members:
                net_members = pad_net_members
                netgraph_from_pads = True
                place_nets = []
                for net, members in net_members.items():
                    if len(members) < 2:
                        continue
                    if max_net_fanout and len(members) > max_net_fanout:
                        continue
                    place_nets.append(PlaceNet(tuple(members), name=net, weight=_net_weight(net)))

        region_obj = BoardRegion(
            region_used["x1"],
            region_used["y1"],
            region_used["x2"],
            region_used["y2"],
        )

        engine_norm = str(engine or "refine").strip().lower()
        if engine_norm not in ("refine", "construct"):
            return {
                "error": "BAD_ENGINE",
                "reason": "engine must be 'refine' or 'construct'",
            }

        # Seed positions / rotations of the input, for before-metrics.
        in_pos = {ref: (g["cx"], g["cy"]) for ref, g in geom.items()}
        in_rot = {ref: g["rot"] for ref, g in geom.items()}

        if engine_norm == "construct":
            # From-scratch placement core (sizes, seeds, legalizes, polishes
            # a full multi-term objective). Imported lazily so the tool
            # module stays cheap to import.
            from ...design import pcb_placement as _construct

            rules = _construct.DesignRules(
                grid=float(grid_mils),
                component_clr=float(clearance_mils),
            )
            # Auto-group each crystal/resonator with its two load caps so the
            # keep-together term clusters the oscillator tight at the MCU's
            # crystal pins (critical for short, symmetric, low-noise traces).
            # Structural + naming-agnostic; an explicit planner match_group
            # always wins.
            for ref, grp in _construct._infer_crystal_groups(place_comps, place_nets).items():
                pc = comp_by_ref.get(ref)
                if pc is not None and not getattr(pc, "match_group", ""):
                    pc.match_group = grp
            # Auto-group a switching regulator's switch-node parts (inductor +
            # catch diode / sync FET + bootstrap cap) so keep-together keeps the
            # high-di/dt loop compact -- the dominant EMI rule for any
            # buck/boost. Structural; an explicit planner match_group wins.
            for ref, grp in _construct._infer_switch_node_groups(place_comps, place_nets).items():
                pc = comp_by_ref.get(ref)
                if pc is not None and not getattr(pc, "match_group", ""):
                    pc.match_group = grp
            cons_opts = _construct.ConstructOptions()
            n_restarts = max(1, int(restarts))
            if n_restarts > 1:
                # Several seeded restarts; keep the lowest-objective legal one.
                cres = _construct.construct_placement_best_of(
                    place_comps,
                    place_nets,
                    rules,
                    seeds=tuple(range(n_restarts)),
                    base_opts=cons_opts,
                )
            else:
                cres = _construct.construct_placement(place_comps, place_nets, rules, cons_opts)
            # Visual repair: tighten any keep-together cluster (crystal + load
            # caps, matched pair) the analytic objective left scattered. Reads
            # the perceptual compactness metric and relocates the cluster tight
            # against the IC it serves, gated to never regress the combined
            # analytic-plus-visual objective. A no-op when nothing is scattered.
            cres = _construct.tighten_match_clusters(place_comps, place_nets, rules, cres)
            # The construct engine sizes (and tightens) its own board; surface
            # that as the recommended outline -- the "best PCB size" answer.
            suggested_board = {
                "x1": round(cres.region.x1, 1),
                "y1": round(cres.region.y1, 1),
                "x2": round(cres.region.x2, 1),
                "y2": round(cres.region.y2, 1),
                "width": round(cres.region.width, 1),
                "height": round(cres.region.height, 1),
            }
            result_positions = {r: (c[0], c[1]) for r, c in cres.centroids.items()}
            result_rotations = dict(cres.rotations)
            result_rotated = {
                r: result_rotations[r]
                for r in result_rotations
                if abs(result_rotations.get(r, 0.0) - in_rot.get(r, 0.0)) > 1e-6
            }
            hpwl_before = hpwl(in_pos, place_nets)
            hpwl_after = hpwl(result_positions, place_nets)
            overlap_before = overlap_pair_count(place_comps, in_pos, float(clearance_mils), in_rot)
            overlap_after = overlap_pair_count(
                place_comps,
                result_positions,
                float(clearance_mils),
                result_rotations,
            )
            solver_notes = list(cres.notes)
        else:
            # The refine engine nudges the board's CURRENT positions inside the
            # given outline; it does not propose a new board size.
            suggested_board = None
            options = PlaceOptions(
                iterations=max(0, int(iterations)),
                grid_mils=float(grid_mils),
                clearance_mils=float(clearance_mils),
                reseed_grid=bool(reseed_grid),
                optimize_rotation=bool(optimize_rotation),
            )
            result = plan_placement(place_comps, place_nets, region_obj, options)
            result_positions = dict(result.positions)
            result_rotations = dict(result.rotations)
            result_rotated = dict(result.rotated)
            hpwl_before = result.hpwl_before
            hpwl_after = result.hpwl_after
            overlap_before = result.overlap_pairs_before
            overlap_after = result.overlap_pairs_after
            solver_notes = list(result.notes)

        # Full per-term objective report on the proposed layout. Computed
        # for both engines from the same pure-Python scorer so the caller
        # always sees the trade-off, not just a single HPWL number.
        objective_report = _build_objective_report(
            place_comps,
            result_positions,
            result_rotations,
            place_nets,
            region_obj,
            float(grid_mils),
            float(clearance_mils),
        )

        # Per-net wirelength diagnostic: the longest nets are the routing
        # risk, and the candidates the caller may want to mark critical and
        # re-place. Also echoes the achieved span of any flagged critical net.
        net_length_report = _build_net_length_report(
            place_comps,
            result_positions,
            result_rotations,
            place_nets,
            critical,
        )

        # Structural decoupling analysis: which cap decouples which IC and how
        # close it landed -- confirms decaps sit tight against their ICs.
        decoupling = _build_decoupling_report(
            place_comps,
            result_positions,
            result_rotations,
            place_nets,
        )

        # Ratsnest crossings: a routability / via-pressure indicator. The
        # signal figure excludes high-fanout rails (planes/pours carry no
        # signal via); the total is the conservative all-net count.
        ratsnest = _build_ratsnest_report(
            place_comps,
            result_positions,
            result_rotations,
            place_nets,
        )

        # Convert each solved (centroid, rotation) back to an Altium move.
        # Altium sets the origin (Comp.x/y) and rotates the body about it,
        # so new_origin = target_centroid - R(newRot) * C0, where C0 is
        # the centroid's offset from the origin at rotation 0. Emit a move
        # when the part shifted past half the snap grid OR was re-oriented.
        threshold = max(1.0, float(grid_mils) / 2.0)
        moves: list[dict[str, Any]] = []
        for ref, (ncx, ncy) in result_positions.items():
            comp = comp_by_ref.get(ref)
            if comp is None or comp.fixed:
                continue
            g = geom[ref]
            new_rot = float(result_rotations.get(ref, g["rot"]))
            rotated = ref in result_rotated
            c0x, c0y = g["c0"]
            r0x, r0y = rotate_offset(c0x, c0y, new_rot)
            new_ox = int(round(ncx - r0x))
            new_oy = int(round(ncy - r0y))
            old_ox = int(round(g["ox"]))
            old_oy = int(round(g["oy"]))
            moved_xy = abs(new_ox - old_ox) >= threshold or abs(new_oy - old_oy) >= threshold
            if not moved_xy and not rotated:
                continue
            moves.append(
                {
                    "designator": ref,
                    "from": {"x": old_ox, "y": old_oy, "rotation": g["rot"]},
                    "to": {"x": new_ox, "y": new_oy, "rotation": new_rot if rotated else None},
                }
            )

        improvement = (
            round((hpwl_before - hpwl_after) / hpwl_before * 100.0, 2) if hpwl_before > 0 else 0.0
        )
        movable_count = sum(1 for c in place_comps if not c.fixed)
        rotated_count = sum(1 for m in moves if m["to"]["rotation"] is not None)
        summary: dict[str, Any] = {
            "dry_run": True,
            "engine": engine_norm,
            "component_count": len(place_comps),
            "movable_count": movable_count,
            "fixed_count": len(place_comps) - movable_count,
            "net_count": len(place_nets),
            "net_graph_source": "pcb_pads" if netgraph_from_pads else "schematic",
            "pin_count": pin_count,
            "hpwl_before": round(hpwl_before, 1),
            "hpwl_after": round(hpwl_after, 1),
            "hpwl_improvement_pct": improvement,
            "overlap_pairs_before": overlap_before,
            "overlap_pairs_after": overlap_after,
            "summary": _build_placement_summary(
                objective_report, ratsnest, decoupling, suggested_board
            ),
            "objective_report": objective_report,
            "net_length_report": net_length_report,
            "ratsnest": ratsnest,
            "decoupling_report": decoupling,
            "suggested_board": suggested_board,
            "moved_count": len(moves),
            "rotated_count": rotated_count,
            "moves": moves,
            "region": region_used,
            "notes": solver_notes,
        }
        if auto_constraints:
            summary["auto_constraints"] = auto_constraints

        if apply and moves:
            # Pack as designator,x,y,rotation (empty rotation field leaves
            # the orientation unchanged).
            ops = []
            for m in moves:
                rot = m["to"]["rotation"]
                rot_str = "" if rot is None else str(rot)
                ops.append(f"{m['designator']},{m['to']['x']},{m['to']['y']},{rot_str}")
            apply_result = await bridge.send_command_async(
                "pcb.batch_move_components",
                {"moves": "|".join(ops)},
            )
            summary["dry_run"] = False
            summary["apply_result"] = apply_result
        elif apply and not moves:
            summary["apply_result"] = {"moves_applied": 0, "reason": "no moves to apply"}

        if render_png:
            try:
                from pathlib import Path

                from ...design.illustrate import placement_png

                out = Path(render_png)
                out.parent.mkdir(parents=True, exist_ok=True)
                title = (
                    f"PCB placement ({engine_norm})  "
                    f"HPWL {objective_report.get('hpwl', 0.0):.0f}  "
                    f"legal={objective_report.get('legal')}"
                )
                placement_png(
                    place_comps,
                    result_positions,
                    region_obj,
                    place_nets,
                    str(out),
                    title=title,
                    rotations=result_rotations,
                )
                summary["preview_png"] = str(out)
            except Exception as exc:  # noqa: BLE001 - rendering must never break the move data
                summary["preview_error"] = str(exc)

        return summary

    @mcp.tool()
    async def pcb_copy_component_placement(
        mapping: dict[str, str],
        include_designator: bool = True,
        include_comment: bool = True,
    ) -> dict[str, Any]:
        """Clone placement from source components onto destination components.

        Copies layer, X, Y and rotation, and optionally the designator
        and comment text placement. For repeated channels: lay out one,
        then map it onto the next, e.g. ``{"R1": "R11", "U1": "U2"}``.

        Args:
            mapping: ``{source_designator: dest_designator}``. Each
                source must already be placed somewhere; each dest gets
                overwritten with the source's placement.
            include_designator: Also copy designator-text placement
                (offset, rotation, size, layer, visibility). Default
                True.
            include_comment: Also copy comment-text placement. Default
                True.

        Returns:
            Dict with:
              - ``applied``: pairs that succeeded
              - ``failed``: pairs that failed (src/dst missing or apply
                exception)
              - ``items``: per-pair ``{src, dst, ok, error}``
        """
        if not mapping:
            return {"applied": 0, "failed": 0, "items": [], "error": "mapping is empty"}
        pairs = "|".join(f"{s}={d}" for s, d in mapping.items())
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.copy_component_placement",
            {
                "mapping": pairs,
                "include_designator": "true" if include_designator else "false",
                "include_comment": "true" if include_comment else "false",
            },
        )

    @mcp.tool()
    async def pcb_replicate_layout(
        mapping: dict[str, str],
        nets: list[str] | None = None,
        move_components: bool = False,
    ) -> dict[str, Any]:
        """Copy one channel's routing onto a matching channel.

        Copies the source group's tracks, arcs, vias, polygons, regions
        and fills onto the destination group, remapping each net to the
        matching destination net. One rigid transform comes from the
        FIRST mapping pair. Only nets internal to the source group are
        copied (every pad on the net belongs to a mapped part), so shared
        GND or power nets are left alone; ``nets`` overrides that.

        The destination parts must already sit like the source (run
        ``pcb_copy_component_placement`` first, or pass
        ``move_components=True``); ``congruence_warnings`` counts those
        that don't.

        Args:
            mapping: ``{source_designator: dest_designator}``; include
                every part in the channel.
            nets: Source net names to copy instead of the internal ones.
            move_components: Also move the destination parts onto the
                transform (default False).

        Returns:
            ``copied``, ``net_assigned``, ``internal_nets``,
            ``shared_nets_skipped``, ``congruence_warnings``, ``notes``.
        """
        if not mapping:
            return {"copied": 0, "error": "mapping is empty"}
        pairs = "|".join(f"{s}={d}" for s, d in mapping.items())
        args = {"mapping": pairs}
        if nets:
            args["nets"] = "|".join(nets)
        if move_components:
            args["move_components"] = "true"
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.replicate_layout", args)

    @mcp.tool()
    async def pcb_filter_variant_components(
        variant_name: str,
        select: str = "not_fitted",
    ) -> dict[str, Any]:
        """Select a variant's components of one fitted-class on the board.

        Classifies every component under ``variant_name`` (fitted original /
        alternate / not fitted) and selects exactly the chosen class on the
        active PCB, deselecting the rest, e.g. so a variant's not-fitted
        parts stand out for review.

        Args:
            variant_name: The project variant to classify against.
            select: ``not_fitted`` (default), ``fitted_original``,
                ``alternate``, or ``all_fitted`` (fitted_original +
                alternate). Any other word is refused.

        Returns:
            {"variant", "select", "matched", "designators"}, or
            ``{"ok": False, "reason": ...}`` if ``select`` is not one of
            the four classes, in which case nothing is sent or selected.
        """
        if select not in FILTER_VARIANT_SELECT:
            return {
                "ok": False,
                "reason": (
                    f"select must be one of "
                    f"{', '.join(FILTER_VARIANT_SELECT)}, not "
                    f"{select!r}. Unknown values are not rejected by the "
                    "board handler: they fall through to not_fitted, and "
                    "the reply echoes the word you sent, so a typo would "
                    "select the opposite class and look like it worked."
                ),
            }
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.filter_variant_components",
            {"variant_name": variant_name, "select": select},
        )

    @mcp.tool()
    async def pcb_scale(
        ratio: float,
        anchor: str = "selection_center",
    ) -> dict[str, Any]:
        """Scale the selected free primitives by a ratio about an anchor.

        Each coordinate maps ``P' = anchor + ratio*(P - anchor)`` and sizes
        scale by ``ratio``. Handles free tracks, arcs, vias, pads, fills and
        text. Primitives inside a component, dimension, or polygon are skipped
        (as are polygons/regions), so this scales free copper and artwork,
        not footprints.

        Args:
            ratio: Scale factor (> 0). ``0.95`` shrinks 5%, ``1.05`` grows 5%.
            anchor: ``selection_center`` (default), ``board_center``, or
                ``origin``.

        Returns:
            {"scaled", "skipped", "ratio", "anchor_x", "anchor_y"} or an error.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.scale", {"ratio": str(ratio), "anchor": anchor})

    @mcp.tool()
    async def pcb_check_placement_collision(
        designator: str,
        x: float,
        y: float,
        rotation: float | None = None,
        margin_mils: float = 0,
    ) -> dict[str, Any]:
        """Check, without moving it, whether a component at (x, y[,
        rotation]) would overlap another component on the same side.
        Use before ``pcb_move_components`` on a populated board.

        Bounding boxes only: a non-quarter rotation reuses the current
        box, and courtyards and pad clearances are not checked (use DRC).

        Args:
            designator: Component to test.
            x, y: Proposed reference point in mils.
            rotation: Proposed rotation; default the current one.
            margin_mils: Extra clearance; at 0, touching boxes collide.

        Returns:
            ``{designator, proposed: {x, y, rotation, bbox, margin_mils},
            clear, colliding_count, colliding: [{designator, bbox}]}``.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "designator": designator,
            "x": _mils(x),
            "y": _mils(y),
            "margin_mils": _mils(margin_mils),
        }
        if rotation is not None:
            params["rotation"] = str(rotation)
        return await bridge.send_command_async(
            "pcb.check_placement_collision",
            params,
        )

    @mcp.tool()
    async def pcb_component_parameters(
        designator: str, action: str = "list", name: str = "", value: str = "", group: str = "own"
    ) -> dict[str, Any]:
        """Read, set, add or remove the parameters a placed part carries on the board.

        These are the board-side parameters of the part (as in its
        Properties panel on the PCB), not the schematic's. They come from
        the schematic and the library when the board is updated, so treat
        them as read-only: an update from the schematic can put them back.
        ``add`` only creates a new parameter; it never changes one.

        Args:
            designator: The part.
            action: ``list``, ``set`` (name and value), ``add`` (name and
                value; refused with EXISTS when the name is already there
                in any group) or ``remove`` (name).
            group: Which parameters ``list`` reads. ``own`` (default): the
                part's own parameters, from its schematic symbol and
                library component. ``system``: the ones Altium keeps for
                itself, such as Component.VaultGUID, ItemGUID and
                RevisionGUID. ``footprint``: those of the footprint.
                ``all``: every group, each row naming its ``group``.
                ``set``, ``add`` and ``remove`` act on ``own`` only.

        Returns:
            ``parameters`` as they now read (each with ``name``, ``value``
            and ``group``), ``read_back`` (the value of ``name`` after the
            change) and ``done``.
        """
        if action not in ("list", "set", "add", "remove"):
            return {"ok": False, "reason": "action is list, set, add or remove"}
        if group not in ("own", "system", "footprint", "all"):
            return {"ok": False, "reason": "group is own, system, footprint or all"}
        if action != "list" and group != "own":
            return {
                "ok": False,
                "reason": "group is for list only; set, add and remove "
                "act on the part's own parameters",
            }
        if action != "list" and not name:
            return {"ok": False, "reason": "name is required to set, add or remove"}
        return await get_bridge().send_command_async(
            "pcb.component_parameters",
            {
                "designator": designator,
                "action": action,
                "name": name,
                "value": value,
                "group": group,
            },
        )

    @mcp.tool()
    async def pcb_place_simple_body(
        shape: str,
        x: float,
        y: float,
        radius: float,
        height: float = 0,
        standoff: float = 0,
        layer: str = "Mechanical1",
        side: str = "top",
        color: int | None = None,
        identifier: str = "",
    ) -> dict[str, Any]:
        """Place a cylinder or sphere 3D body on the board, with no STEP file.

        Altium's own model factory makes the shape: enough for an
        electrolytic can, an LED dome, a standoff or a clearance check.

        Args:
            shape: ``cylinder`` or ``sphere``.
            x, y: The centre, absolute mils.
            radius: Mils.
            height: Mils, for a cylinder.
            standoff: Height above the board, mils.
            layer: The mechanical layer the body sits on.
            side: ``top`` or ``bottom``.
            color: BGR colour as an integer; grey when omitted.
            identifier: A name to find the body by later.
        """
        if shape not in ("cylinder", "sphere"):
            return {"ok": False, "reason": "shape is cylinder or sphere"}
        if radius <= 0 or (shape == "cylinder" and height <= 0):
            return {"ok": False, "reason": "radius (and height for a cylinder) must be above 0"}
        if side not in ("top", "bottom"):
            return {"ok": False, "reason": "side is top or bottom"}
        params = {
            "shape": shape,
            "x": str(x),
            "y": str(y),
            "radius": str(radius),
            "height": str(height),
            "standoff": str(standoff),
            "layer": layer,
            "side": side,
            "identifier": identifier,
        }
        if color is not None:
            params["color"] = str(int(color))
        return await get_bridge().send_command_async("pcb.place_simple_body", params)

    @mcp.tool()
    async def pcb_get_component_pads(
        designator: str,
    ) -> dict[str, Any]:
        """Get all pads of a specific PCB component.

        Returns detailed pad information including pin name, position,
        net assignment, size, and hole information.

        DATASHEET DISCIPLINE: Pad name -> pin function mapping comes
        from the footprint, which can be wrong (especially the thermal
        pad on QFN/DFN, which is rarely numbered consistently across
        vendors). Before stating which pin a pad corresponds to,
        cross-check the manufacturer datasheet's mechanical /
        recommended-land-pattern section. The response carries
        `_datasheet_guidance` + `_datasheet_parts`.

        Args:
            designator: Component reference designator (e.g., "U1", "J3")

        Returns:
            Dictionary with "designator", "pads" array (each with name,
            x, y, net, layer, hole_size, top_x_size, top_y_size,
            rotation), "pad_count", plus `_datasheet_guidance` +
            `_datasheet_parts`.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.get_component_pads",
            {"designator": designator},
        )
        if isinstance(result, dict):
            explicit = [
                {
                    "manufacturer": "",
                    "part_number": "",
                    "designators": designator,
                }
            ]
            return tag_response(
                result,
                explicit_parts=explicit,
                context="pcb_get_component_pads",
            )
        return result

    @mcp.tool()
    async def pcb_flip_component(
        designator: str,
    ) -> dict[str, Any]:
        """Flip a component to the other side of the board (top to bottom
        or bottom to top).

        The part is mirrored left-right about its origin, as seen from the
        top, and Altium changes the rotation it reports. To end at an
        exact place and rotation, use pcb_import_placement with ``side``,
        which sets the rotation after the flip.

        Args:
            designator: Component reference designator (e.g., "U1", "R5")

        Returns:
            Dictionary with designator, old_layer, and new_layer
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.flip_component",
            {"designator": designator},
        )
        return result

    @mcp.tool()
    async def pcb_align_components(
        designators: str,
        alignment: str = "left",
    ) -> dict[str, Any]:
        """Align multiple PCB components along a common edge or center.

        Args:
            designators: Comma-separated component reference designators
                (e.g., "R1,R2,R3,R4")
            alignment: Alignment mode. Options:
                "left" - Align to leftmost X
                "right" - Align to rightmost X
                "top" - Align to topmost Y
                "bottom" - Align to bottommost Y
                "center_x" - Center horizontally
                "center_y" - Center vertically

        Returns:
            Dictionary with alignment result and component count
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.align_components",
            {"designators": designators, "alignment": alignment},
        )
        return result

    @mcp.tool()
    async def pcb_place_3d_body(
        model_path: str,
        x: float = 0,
        y: float = 0,
        layer: str = "TopLayer",
        standoff_height: float = 0,
    ) -> dict[str, Any]:
        """Place a STEP model on the open PCB as a free 3D body (Place >
        3D Body > Generic STEP Model), not inside a component, e.g. a
        fixture, enclosure or device under test.
        Use this rather than ``lib_link_3d_model``, which writes into a
        library footprint, unless the model belongs to a part.

        Rotation cannot be set from here (``rotation_applied: false``);
        rotate in the editor.

        Args:
            model_path: absolute path to the .step / .stp file.
            x: X translation from the STEP's authored coordinates, in mils.
                Nonzero internal model coordinates are preserved.
            y: Y translation from the STEP's authored coordinates, in mils.
            layer: board layer to attach it to.
            standoff_height: additional model Z translation, in mils. Authored
                Z coordinates are preserved; this is not underside clearance.

        Returns:
            ``{"success", "model_path", "x", "y", "layer",
            "standoff_height", "standoff_applied", "rotation_applied",
            "note"}``; x and y are verified by the change in primitive
            bounds. ``position_verified`` reports that check; ``bounds``
            contains the placed outline bounds. No body X/Y member is used.
            This verifies XY only. ``standoff_applied`` reports a model Z write,
            not an independent Z readback; inspect the 3D view before use.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "model_path": model_path,
            "x": _mils(x),
            "y": _mils(y),
            "layer": layer,
            "standoff_height": _mils(standoff_height),
        }
        return await bridge.send_command_async("pcb.place_3d_body", params)

    @mcp.tool()
    async def pcb_place_extruded_body(
        overall_height: float,
        points: list[Any] | None = None,
        x1: float = 0,
        y1: float = 0,
        x2: float = 0,
        y2: float = 0,
        standoff_height: float = 0,
        layer: str = "TopLayer",
        identifier: str = "",
        color: int | None = None,
        opacity: float | None = None,
    ) -> dict[str, Any]:
        """Place an extruded 3D body on the open PCB: an outline lifted
        from ``standoff_height`` to ``overall_height``.

        A clearance volume, an enclosure feature, or the body of a part
        with no STEP model (a STEP model is preferred when there is one).

        Args:
            overall_height: top of the body above the board, mils.
            points: outline ``[{x, y}]`` or ``[[x, y]]`` in mils, three or
                more vertices, decimals kept; or leave it out and give the
                rectangle x1, y1, x2, y2.
            x1, y1, x2, y2: opposite corners in mils when no points.
            standoff_height: underside above the board, mils (default 0).
            layer: the layer the body belongs to; a bottom layer makes it
                project from the bottom side.
            identifier: a name to find the body again by.
            color: Altium TColor integer.
            opacity: 0 (clear) to 1 (solid).

        Returns:
            ``placed``, ``outline``, ``standoff_height``,
            ``overall_height``, ``identifier`` and ``layer`` read back
            from the body, and ``*_applied`` for each optional property.
        """
        if not 0 <= standoff_height < overall_height:
            return {"ok": False, "reason": "need 0 <= standoff_height < overall_height"}
        params: dict[str, Any] = {
            "overall_height": str(float(overall_height)),
            "standoff_height": str(float(standoff_height)),
            "layer": layer,
        }
        if points:
            try:
                pairs = [
                    (float(p["x"]), float(p["y"]))
                    if isinstance(p, dict)
                    else (float(p[0]), float(p[1]))
                    for p in points
                ]
            except (KeyError, IndexError, TypeError, ValueError):
                return {"ok": False, "reason": "each point is {x, y} or [x, y] in mils"}
            if len(pairs) < 3:
                return {"ok": False, "reason": "an outline needs three or more points"}
            params["points"] = "/".join(f"{x},{y}" for x, y in pairs)
        else:
            if x1 == x2 or y1 == y2:
                return {"ok": False, "reason": "give points, or a rectangle with an area"}
            params.update(
                {
                    "x1": str(float(x1)),
                    "y1": str(float(y1)),
                    "x2": str(float(x2)),
                    "y2": str(float(y2)),
                }
            )
        if identifier:
            params["identifier"] = identifier
        if color is not None:
            params["color"] = str(int(color))
        if opacity is not None:
            params["opacity"] = str(min(max(float(opacity), 0.0), 1.0))
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.place_extruded_body", params)

    @mcp.tool()
    async def pcb_place_components(
        placements: list[dict[str, Any]],
        board_path: str = "",
    ) -> dict[str, Any]:
        """Place one or many footprints from PcbLibs onto the board in ONE call.

        The unattended stand-in for the ECO (which always raises a modal):
        one Altium transaction for the whole list.

        Per part: **geometry only** (no ``unique_id`` / ``pad_nets``)
        leaves pads unconnected; **synced** (both) stamps the schematic
        UniqueId so a later ECO matches the part, and sets each pad's net.
        Read ``unique_id`` with ``obj_query`` (``eSchComponent``,
        "Designator.Text,UniqueId") and ``pad_nets`` from
        ``proj_get_connectivity_many``.

        Args:
            placements: List of placement dicts, each with:
                footprint (required), library_path (required, .PcbLib),
                x, y (mils, decimals kept), designator, lib_reference, comment,
                rotation, layer, unique_id, and pad_nets
                (``{pad_name: net_name}``); omit unique_id/pad_nets for
                geometry-only, include them for a synced placement.
                The designator and comment texts: ``name_shown`` /
                ``comment_shown`` (bool), then optionally ``_layer``,
                ``_height``, ``_stroke`` (mils), ``_angle``, ``_mirror``
                (bool) and ``_x``, ``_y`` (mils, where the middle of the
                text lands), e.g. ``name_height``. Without ``*_shown`` the
                text keeps the footprint's defaults.
            board_path: Absolute .PcbDoc path to place onto (optional).

        Returns:
            Dict with ``placed`` (count), ``failed`` (count), ``total``,
            ``label_layers_unknown`` (texts whose layer was not found).
        """
        recs: list[str] = []
        for p in placements:
            fp = str(p.get("footprint", "")).strip()
            lib = str(p.get("library_path", "")).strip()
            if not fp or not lib:
                continue
            fields = [f"footprint=={fp}", f"library_path=={lib}"]
            for key in ("lib_reference", "designator", "comment", "layer", "unique_id"):
                v = str(p.get(key, "") or "").strip()
                if v:
                    fields.append(f"{key}=={v}")
            fields.append(f"x=={_mils(p.get('x', 0))}")
            fields.append(f"y=={_mils(p.get('y', 0))}")
            if p.get("rotation") is not None:
                fields.append(f"rotation=={p.get('rotation')}")
            for text in ("name", "comment"):
                if p.get(f"{text}_shown") is None:
                    continue
                for part in _LABEL_FIELDS:
                    v = p.get(f"{text}_{part}")
                    if v is None or v == "":
                        continue
                    if isinstance(v, bool):
                        v = "1" if v else "0"
                    elif part in ("x", "y", "height", "stroke"):
                        v = _mils(v)
                    fields.append(f"{text}_{part}=={str(v).strip()}")
            pn = p.get("pad_nets")
            if pn:
                pn_str = "|".join(
                    f"{str(k).strip()}={str(v).strip()}"
                    for k, v in pn.items()
                    if str(k).strip() and str(v).strip()
                )
                if pn_str:
                    fields.append(f"pad_nets=={pn_str}")
            recs.append(";;".join(fields))

        if not recs:
            return {"error": "No valid placements (need footprint + library_path)", "placed": 0}

        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.place_components",
            {"placements": "~~".join(recs), "board_path": board_path},
        )

    @mcp.tool()
    async def pcb_distribute_components(
        designators: str,
        axis: str = "x",
        start: float = 0,
        end: float = 1000,
    ) -> dict[str, Any]:
        """Evenly space components along an axis.

        Moves each named component so its X (or Y) coordinate lands at
        equally-spaced stops from `start` to `end`. Order follows the
        designators list, designators="R1,R2,R3" with start=0 end=200
        places R1 at 0, R2 at 100, R3 at 200 on the chosen axis. Y (or X)
        is untouched.

        Args:
            designators: Comma-separated list of component designators
            axis: "x" or "y" (default "x")
            start: First position in mils
            end: Last position in mils

        Returns:
            Dictionary with distribution result
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.distribute_components",
            {
                "designators": designators,
                "axis": axis,
                "start": _mils(start),
                "end": _mils(end),
            },
        )
        return result

    @mcp.tool()
    async def pcb_place_embedded_board(
        child_path: str,
        x: float,
        y: float,
        rows: int = 1,
        cols: int = 1,
        row_spacing_mils: float = 0,
        col_spacing_mils: float = 0,
        mirror: bool = False,
        layer: str = "TopLayer",
        rotation: int | None = None,
    ) -> dict[str, Any]:
        """Place an embedded-board array (panel) referencing a child PCB.

        An embedded board is a grid of copies of a child .PcbDoc file,
        used for panelization (multi-up arrays, step-and-repeat).

        Args:
            child_path: Full path to the child .PcbDoc file.
            x, y: Bottom-left corner of the array in mils.
            rows, cols: Grid size (default 1x1).
            row_spacing_mils, col_spacing_mils: Pitch, cell to cell
                (board size plus the gap); 0 keeps Altium's default.
            mirror: Flip the child board over when True.
            layer: Placement layer for the embedded-board primitive.
            rotation: Turn the array 0, 90, 180 or 270 degrees.

        Returns:
            Dict with success, child_path, rows, cols, x, y, and the
            rotation read back when one was given. obj_query
            "eEmbeddedBoardObject" reads an array back.
        """
        params = {
            "child_path": child_path,
            "x": str(x),
            "y": str(y),
            "rows": str(rows),
            "cols": str(cols),
            "row_spacing_mils": str(row_spacing_mils),
            "col_spacing_mils": str(col_spacing_mils),
            "mirror": "true" if mirror else "false",
            "layer": layer,
        }
        if rotation is not None:
            if rotation not in (0, 90, 180, 270):
                return {
                    "success": False,
                    "error": f"rotation must be 0, 90, 180 or 270, not {rotation!r}",
                }
            params["rotation"] = str(int(rotation))
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.place_embedded_board", params)
