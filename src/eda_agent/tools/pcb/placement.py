# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""PCB component placement, bodies, replication and panels.

Part of the pcb tools; see the package docstring.
"""

from __future__ import annotations

import math
from typing import Any

from ...bridge import get_bridge
from ..datasheet_hints import tag_response
from ..library import _mils
from . import (
    _LABEL_FIELDS,
    FILTER_VARIANT_SELECT,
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

        Library metadata is not authoritative: see `_datasheet_guidance`.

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
