# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""EasyEDA design audits, each a read-only check of the board or schematic.

Part of the easyeda tools; see the package docstring.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from . import (
    _I2C_CB_MAX_PF,
    _I2C_RC_FACTOR,
    _I2C_RISE_NS,
    _OPEN_DRAIN_SIGNALS,
    _PLACEHOLDER_VALUES,
    _PLACEHOLDER_WORDS,
    _VALUE_BEARING,
    _base_net,
    _call,
    _easyeda_pad_rows,
    _edges_from,
    _is_copper,
    _is_ground,
    _is_ground_net,
    _is_power_or_ground_net,
    _is_supply,
    _layer_table,
    _looks_small,
    _netlist_entries,
    _point_to_segment,
    _rail_volts,
    _rated_volts,
    _resistance_ohms,
    _schematic_parts,
    _schematic_scope,
    _side_of_layer,
)


def register(mcp):
    """Register these 37 easyeda tools; return them by name."""

    @mcp.tool()
    async def easyeda_get_board_outline() -> dict[str, Any]:
        """The board outline, as the segments drawn on its layer.

        EasyEDA has no outline object and no call that returns one: the
        outline is ordinary lines and arcs on the BOARD_OUTLINE layer.
        So this reports those segments and their extent rather than a
        shape, and the extent is a bounding box, not the board area. A
        rounded or cut-out board is smaller than its box.

        An empty result means nothing is drawn on that layer, which is a
        board with no outline rather than an error.
        """
        def _on_outline(item) -> bool:
            return (isinstance(item, dict)
                    and str(item.get("layer", "")).upper().replace(" ", "_")
                    in ("BOARD_OUTLINE", "11"))

        lines = _call("pcb.lines", timeout=60.0)
        if not lines.get("ok"):
            return lines
        segments = [i for i in (lines.get("lines") or []) if _on_outline(i)]

        # Arcs count. A rounded or routed board can draw its entire
        # outline as arcs with no straight segments at all, and reading
        # lines alone then reports no outline and disables every audit
        # that measures against the board edge.
        arcs_reply = _call("pcb.arcs", timeout=60.0)
        arcs = ([a for a in (arcs_reply.get("arcs") or []) if _on_outline(a)]
                if arcs_reply.get("ok") else [])
        segments = segments + arcs

        xs: list[float] = []
        ys: list[float] = []
        for item in segments:
            for key in ("startX", "endX"):
                value = item.get(key)
                if isinstance(value, (int, float)):
                    xs.append(float(value))
            for key in ("startY", "endY"):
                value = item.get(key)
                if isinstance(value, (int, float)):
                    ys.append(float(value))

        out: dict[str, Any] = {
            "ok": True,
            "verified_live": lines.get("verified_live"),
            "segment_count": len(segments),
            "arc_count": len(arcs),
            "segments": segments,
        }
        if arcs:
            # The box is built from arc ENDPOINTS, so a bulging arc
            # reads slightly small. That errs toward calling a pad
            # closer to the edge than it is, which is the safe
            # direction for a clearance check; overstating the board
            # would hide the very violations these audits look for.
            out["note"] = (
                f"{len(arcs)} of the outline segments are arcs, and the "
                f"bounding box uses their endpoints, so it may be "
                f"slightly smaller than the true outline")
        if xs and ys:
            out["bounding_box"] = {
                "min_x": min(xs), "min_y": min(ys),
                "max_x": max(xs), "max_y": max(ys),
                "width": max(xs) - min(xs), "height": max(ys) - min(ys),
            }
        return out

    @mcp.tool()
    async def easyeda_plan_placement(
        designators: Optional[list[str]] = None,
        fixed: Optional[list[str]] = None,
        region: Optional[dict[str, float]] = None,
        iterations: int = 400,
        grid_mils: float = 5.0,
        clearance_mils: float = 15.0,
        apply: bool = False,
        allow_worse: bool = False,
    ) -> dict[str, Any]:
        """Work out a better arrangement of the parts on the board.

        The solver is the same one the Altium side uses and has no EDA
        dependency at all: it takes components, nets and a region, and
        returns centroids that shorten total connection length while
        keeping parts from overlapping. Only the reading and writing is
        specific to this backend.

        PROPOSES BY DEFAULT. Nothing moves unless ``apply`` is true, so
        the normal use is to look at the numbers first: hpwl_before
        against hpwl_after says whether the arrangement is actually
        better, and overlap counts say whether it is legal.

        SIZES COME FROM THE BOUNDING BOX WHERE ONE CAN BE READ. A
        measured EasyEDA component reports position, rotation, layer and
        its pads, and no box, so the box is fetched separately. Where
        that fails the extent of the PADS is used instead, and the reply
        says so through ``size_source``, because pads understate a
        footprint: silkscreen and courtyard sit outside them, and
        courtyard is what collision is really about. A placement solved
        from understated sizes packs parts too tightly, and without the
        field nothing in the answer would reveal it.

        EasyEDA positions a part by its ORIGIN and the solver works in
        CENTROIDS, so both conversions happen here.

        Args:
            designators: only move these. Everything else still holds
                its place and pulls on its nets.
            fixed: never move these. Connectors, mounting holes,
                anything mechanically constrained.
            region: ``{"x1","y1","x2","y2"}`` in mils. Taken from the
                board outline when omitted.
            iterations: solver effort.
            grid_mils: snap resolution for the result.
            clearance_mils: breathing room between parts.
            apply: move the parts. Off by default.
        """
        from ...placement import (
            BoardRegion,
            PlaceComp,
            PlaceNet,
            PlaceOptions,
            PlacePin,
            plan_placement,
            rotate_offset,
        )

        reply = _call("pcb.components", timeout=60.0)
        if not reply.get("ok"):
            return reply
        raw = [c for c in (reply.get("components") or [])
               if isinstance(c, dict)]
        if not raw:
            return {"ok": False, "reason": (
                "the board reported no components. Check the PCB is the "
                "focused document: a schematic tab answers nothing here")}

        # Region, from the caller or from the outline.
        if region and all(k in region for k in ("x1", "y1", "x2", "y2")):
            bounds = {k: float(region[k]) for k in ("x1", "y1", "x2", "y2")}
        else:
            outline = await easyeda_get_board_outline()
            box = outline.get("bounding_box") if outline.get("ok") else None
            if not box:
                return {"ok": False, "reason": (
                    "no board outline was found, so there is nowhere to "
                    "place into. Draw an outline or pass an explicit "
                    "region {x1, y1, x2, y2} in mils")}
            bounds = {"x1": box["min_x"], "y1": box["min_y"],
                      "x2": box["max_x"], "y2": box["max_y"]}

        # Real bounding boxes where the editor will give them.
        ids = [str(c.get("primitiveId") or "") for c in raw]
        boxes: dict[str, dict] = {}
        if any(ids):
            got = _call("pcb.bboxes",
                        {"primitive_ids": [i for i in ids if i]},
                        timeout=60.0)
            if got.get("ok"):
                # The reply is {boxes: [{primitive_id, bbox}], measured,
                # of}, and each bbox is {minX, minY, maxX, maxY}. Both
                # the key and the corner names differ from the x1/y1
                # form used elsewhere in this file, so they are mapped
                # here rather than assumed.
                for entry in got.get("boxes") or []:
                    if not isinstance(entry, dict):
                        continue
                    key = str(entry.get("primitive_id")
                              or entry.get("primitiveId") or "")
                    box = entry.get("bbox")
                    if not key or not isinstance(box, dict):
                        continue
                    try:
                        boxes[key] = {
                            "x1": float(box["minX"]), "y1": float(box["minY"]),
                            "x2": float(box["maxX"]), "y2": float(box["maxY"]),
                        }
                    except (KeyError, TypeError, ValueError):
                        continue

        # Pin geometry comes from the FLAT pad read, matched to
        # components by position.
        #
        # The pads nested in a component carry a net and a pad number
        # and no coordinates, and their primitive ids share no values
        # with the flat pad list, so the two cannot be joined by id. A
        # bounding box does join them: a pad belongs to the component
        # whose box contains it. Without this every part is a point at
        # its centroid, the solver cannot tell where a net attaches,
        # and it cannot judge orientation at all.
        flat_pads = []
        pads_reply = _call("pcb.pads", timeout=60.0)
        if pads_reply.get("ok"):
            for pad in pads_reply.get("pads") or []:
                if not isinstance(pad, dict):
                    continue
                net = str(pad.get("net") or "").strip()
                if not net:
                    continue
                try:
                    flat_pads.append((float(pad["x"]), float(pad["y"]), net))
                except (KeyError, TypeError, ValueError):
                    continue

        chosen = {str(d).strip() for d in (designators or []) if str(d).strip()}
        pinned = {str(d).strip() for d in (fixed or []) if str(d).strip()}

        comps: list[PlaceComp] = []
        origins: dict[str, tuple[float, float]] = {}
        by_net: dict[str, set] = {}
        from_pads = 0
        from_box = 0
        skipped = 0

        for item in raw:
            ref = str(item.get("designator") or item.get("name") or "").strip()
            if not ref:
                skipped += 1
                continue
            try:
                ox = float(item.get("x"))
                oy = float(item.get("y"))
                rot = float(item.get("rotation") or 0)
            except (TypeError, ValueError):
                skipped += 1
                continue

            pads = [p for p in (item.get("pads") or []) if isinstance(p, dict)]

            # Net membership and pin geometry are collected separately
            # because the editor supplies them separately. A nested pad
            # carries net, padNumber and primitiveId, and no
            # coordinates, so requiring x and y here discards every pad
            # and leaves the solver with no nets at all: it then
            # optimises overlap and ignores wire length, which is not
            # placement.
            pad_nets = [str(p.get("net") or "").strip() for p in pads]
            pad_xy = []
            for pad in pads:
                try:
                    pad_xy.append((float(pad["x"]), float(pad["y"]),
                                   str(pad.get("net") or "")))
                except (KeyError, TypeError, ValueError):
                    continue

            box = boxes.get(str(item.get("primitiveId") or ""))
            width = height = None
            cx = cy = None
            x1 = y1 = x2 = y2 = 0.0
            if box:
                try:
                    x1, y1 = float(box["x1"]), float(box["y1"])
                    x2, y2 = float(box["x2"]), float(box["y2"])
                    width, height = abs(x2 - x1), abs(y2 - y1)
                    cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
                    from_box += 1
                except (KeyError, TypeError, ValueError):
                    width = None
            if width is None and pad_xy:
                xs = [p[0] for p in pad_xy]
                ys = [p[1] for p in pad_xy]
                width, height = max(xs) - min(xs), max(ys) - min(ys)
                cx, cy = (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0
                from_pads += 1
            if width is None:
                # No box and no readable pads: nothing to place with.
                skipped += 1
                continue

            # A one-pad or single-row part has a zero extent on one axis,
            # which would make it collide with nothing at all.
            width = max(float(width), 1.0)
            height = max(float(height), 1.0)

            # Pads inside this component's box, offset from its
            # centroid and un-rotated into the footprint frame.
            box_pads = [(px, py, net) for px, py, net in flat_pads
                        if x1 <= px <= x2 and y1 <= py <= y2] if box else []
            source_pads = pad_xy or box_pads
            pins = tuple(
                PlacePin(*rotate_offset(px - cx, py - cy, -rot), net=net)
                for px, py, net in source_pads if net
            )
            for net in pad_nets:
                if net:
                    by_net.setdefault(net, set()).add(ref)

            origins[ref] = (ox, oy, cx, cy, rot)
            comps.append(PlaceComp(
                ref=ref, w=width, h=height, cx=cx, cy=cy,
                layer=str(item.get("layer", "Top")),
                fixed=(ref in pinned
                       or (bool(chosen) and ref not in chosen)),
                rotation=rot, pins=pins,
                rotatable=bool(pins) and rot % 90 == 0,
            ))

        if len(comps) < 2:
            return {"ok": False, "reason": (
                f"only {len(comps)} placeable components were read; "
                f"there is nothing to arrange"),
                "skipped": skipped}

        nets = [PlaceNet(name=name, refs=tuple(sorted(refs)))
                for name, refs in by_net.items() if len(refs) > 1]

        result = plan_placement(
            comps, nets,
            BoardRegion(bounds["x1"], bounds["y1"],
                        bounds["x2"], bounds["y2"]),
            PlaceOptions(iterations=iterations, grid_mils=grid_mils,
                         clearance_mils=clearance_mils))

        moves = []
        for ref, (nx, ny) in result.positions.items():
            ox, oy, cx, cy, rot = origins[ref]
            dx, dy = nx - cx, ny - cy
            if abs(dx) < 1e-6 and abs(dy) < 1e-6:
                continue
            moves.append({"designator": ref,
                          "from": {"x": round(ox, 4), "y": round(oy, 4)},
                          "to": {"x": round(ox + dx, 4),
                                 "y": round(oy + dy, 4)},
                          "delta": {"dx": round(dx, 4), "dy": round(dy, 4)}})
        moves.sort(key=lambda m: m["designator"])

        # Pin offsets need pad coordinates, which the component read
        # does not supply, so the solver treats each part as a point at
        # its centroid and does not re-orient anything. Reported rather
        # than left for a reader to infer from rotations that never
        # change.
        with_pins = sum(1 for c in comps if c.pins)
        out = {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "components_placed": len(comps),
            "components_with_pin_geometry": with_pins,
            "nets_considered": len(nets),
            "region": bounds,
            "hpwl_before": round(result.hpwl_before, 2),
            "hpwl_after": round(result.hpwl_after, 2),
            "overlap_pairs_before": result.overlap_pairs_before,
            "overlap_pairs_after": result.overlap_pairs_after,
            "moves": moves,
            "move_count": len(moves),
            "skipped_components": skipped,
            "size_source": {"bounding_box": from_box, "pad_extent": from_pads},
            "notes": list(result.notes),
            "applied": False,
        }
        if from_pads:
            out["size_warning"] = (
                f"{from_pads} components were sized from their PADS "
                f"because no bounding box could be read. Pads understate "
                f"a footprint, so those parts may end up closer together "
                f"than the clearance suggests")
        # A result is not an improvement just because it is a result.
        #
        # The solver can return an arrangement with longer connections
        # and no fewer overlaps, particularly when it is stopped early.
        # Reporting that as a plan invites applying it, so the verdict
        # is stated and apply refuses unless the caller overrides it.
        shorter = result.hpwl_after <= result.hpwl_before
        cleaner = result.overlap_pairs_after <= result.overlap_pairs_before
        out["improved"] = bool(shorter and cleaner)
        if not out["improved"]:
            out["not_an_improvement"] = (
                f"connection length went "
                f"{round(result.hpwl_before)} to "
                f"{round(result.hpwl_after)} and overlapping pairs went "
                f"{result.overlap_pairs_before} to "
                f"{result.overlap_pairs_after}. Raise iterations, or "
                f"pass allow_worse=True to apply it anyway")

        if not moves:
            out["note"] = "the solver found nothing worth moving"
            return out
        if not apply:
            out["next"] = "re-run with apply=True to move the parts"
            return out

        if not out["improved"] and not allow_worse:
            return dict(out, ok=False, reason=out["not_an_improvement"])

        changes = []
        for move in moves:
            ref = move["designator"]
            primitive = next(
                (str(c.get("primitiveId")) for c in raw
                 if str(c.get("designator") or c.get("name") or "").strip()
                 == ref and c.get("primitiveId")), "")
            if not primitive:
                continue
            changes.append({"primitive_id": primitive,
                            "changes": {"x": move["to"]["x"],
                                        "y": move["to"]["y"]}})
        if len(changes) != len(moves):
            return dict(out, ok=False, reason=(
                f"{len(moves) - len(changes)} of {len(moves)} parts to "
                f"move reported no primitive id, so they cannot be "
                f"addressed; nothing was moved"))

        applied = _call("pcb.modify_components", {"changes": changes},
                        timeout=180.0)
        if not applied.get("ok"):
            return dict(out, ok=False, apply_result=applied)
        out["applied"] = True
        out["apply_result"] = applied
        return out

    @mcp.tool()
    async def easyeda_route_plan(
        nets: Optional[list[str]] = None,
        clearance_mils: float = 8.0,
        track_width_mils: float = 10.0,
        via_size_mils: float = 24.0,
        via_drill_mils: float = 12.0,
    ) -> dict[str, Any]:
        """Route the board offline and return tracks and vias to place.

        The router is the one the Altium side uses (route_plan,
        pcb_autoroute) and has no EDA dependency: it takes pads, existing
        copper and a board outline, and returns segments checked by the
        exact DRC. Only the reading is specific to this backend.

        PLANS ONLY. Nothing is drawn. The result is in the shape
        easyeda_add_track and easyeda_add_via take, so applying it is a
        separate, visible step.

        LAYER SIDES COME FROM THE EDITOR, not from a table here. PCB
        reads carry a numeric layer, and which integer is top copper is
        not measured; getting it wrong would route on the wrong side of
        the board. The editor's own layer list is consulted, and
        anything it cannot resolve is EXCLUDED from the obstacle map
        with a count, rather than guessed onto a layer.

        That exclusion is the one thing to watch in the result. Copper
        left out of the obstacle map is copper the router will happily
        route through, so a non-zero ``obstacles_skipped`` means the
        plan may collide with something real.

        Args:
            nets: only route these. Everything else stays an obstacle.
            clearance_mils: copper-to-copper spacing.
            track_width_mils: width for new track.
            via_size_mils: via pad diameter.
            via_drill_mils: via hole diameter.
        """

        from ...layout.route.geometry import plan

        pads_reply = _call("pcb.pads", timeout=60.0)
        if not pads_reply.get("ok"):
            return pads_reply

        outline = await easyeda_get_board_outline()
        box = outline.get("bounding_box") if outline.get("ok") else None
        if not box:
            return {"ok": False, "reason": (
                "no board outline was found, so the routing area is "
                "unknown. Draw an outline on the board-outline layer")}

        table = _layer_table()
        skipped = 0
        inner_copper = 0
        unresolved_layers: set = set()

        def _layer_word(raw, through_hole=False):
            """(router layer name, why) where the name may be None.

            The reason matters. A silkscreen line is EXPECTED to be
            absent from the obstacle map and is not a loss; a layer
            nobody can name is a real gap and has to be counted, or the
            warning fires on every board and stops meaning anything.
            """
            if through_hole:
                # Reaches every layer, which is what makes it an
                # obstacle on all of them.
                return "multilayer", "through"
            copper = _is_copper(raw, table)
            if copper is False:
                return None, "not-copper"
            side = _side_of_layer(raw, table)
            if side == "top":
                return "TopLayer", "copper"
            if side == "bottom":
                return "BottomLayer", "copper"
            if copper is True:
                # Inner copper. Real, in the way, and the router here
                # models two layers, so it cannot be represented rather
                # than merely being unknown. Counted as its own reason
                # so the reply can say which it is.
                return None, "inner-copper"
            return None, "unresolved"

        geom_pads = []
        for pad in pads_reply.get("pads") or []:
            if not isinstance(pad, dict):
                continue
            try:
                px, py = float(pad["x"]), float(pad["y"])
            except (KeyError, TypeError, ValueError):
                skipped += 1
                continue
            # Measured shape: pad: ["RECT", width, height, radius].
            shape = pad.get("pad")
            width = height = 0.0
            if isinstance(shape, list) and len(shape) >= 3:
                try:
                    width, height = float(shape[1]), float(shape[2])
                except (TypeError, ValueError):
                    width = height = 0.0
            if not width:
                for key in ("width", "x_size"):
                    value = pad.get(key)
                    if isinstance(value, (int, float)):
                        width = float(value)
                        break
            if not height:
                for key in ("height", "y_size"):
                    value = pad.get(key)
                    if isinstance(value, (int, float)):
                        height = float(value)
                        break
            through = pad.get("hole") not in (None, "", 0)
            word, why = _layer_word(pad.get("layer"), through)
            if word is None:
                # A pad is copper by definition, so even a "not-copper"
                # answer here means the layer was misread. Counted
                # either way.
                skipped += 1
                unresolved_layers.add(str(pad.get("layer")))
                continue
            geom_pads.append({
                "x": px, "y": py,
                "x_size": width or 1.0, "y_size": height or 1.0,
                "rotation": float(pad.get("rotation") or 0),
                "layer": word, "net": str(pad.get("net") or ""),
            })

        geom_tracks = []
        lines = _call("pcb.lines", timeout=60.0)
        for line in (lines.get("lines") or []) if lines.get("ok") else []:
            if not isinstance(line, dict):
                continue
            word, why = _layer_word(line.get("layer"))
            if word is None:
                if why == "unresolved":
                    skipped += 1
                    unresolved_layers.add(str(line.get("layer")))
                elif why == "inner-copper":
                    # Real copper on a layer this router does not
                    # model. Counted apart from "unresolved" because it
                    # is a different answer: not "nobody knows what
                    # this is" but "this is known, and known to be
                    # unrepresentable here".
                    inner_copper += 1
                # Silkscreen, mask and the board outline itself are not
                # copper and belong nowhere in the obstacle map, so
                # leaving them out is correct rather than a gap.
                # Counting them would make every board report skipped
                # obstacles, and a warning that fires always is one
                # nobody reads.
                continue
            try:
                geom_tracks.append({
                    "x1": float(line["startX"]), "y1": float(line["startY"]),
                    "x2": float(line["endX"]), "y2": float(line["endY"]),
                    "width": float(line.get("width") or track_width_mils),
                    "layer": word, "net": str(line.get("net") or ""),
                })
            except (KeyError, TypeError, ValueError):
                skipped += 1

        geom_vias = []
        vias = _call("pcb.vias", timeout=60.0)
        for via in (vias.get("vias") or []) if vias.get("ok") else []:
            if not isinstance(via, dict):
                continue
            try:
                geom_vias.append({
                    "x": float(via["x"]), "y": float(via["y"]),
                    "size": float(via.get("size")
                                  or via.get("diameter") or via_size_mils),
                    "net": str(via.get("net") or ""),
                })
            except (KeyError, TypeError, ValueError):
                skipped += 1

        if not geom_pads:
            return {"ok": False, "reason": (
                "no pads could be read with a resolvable layer, so "
                "there is nothing to route between"),
                "obstacles_skipped": skipped,
                "unresolved_layers": sorted(unresolved_layers)}

        geometry = {
            "bbox": {"x1": box["min_x"], "y1": box["min_y"],
                     "x2": box["max_x"], "y2": box["max_y"]},
            "pads": geom_pads, "tracks": geom_tracks, "vias": geom_vias,
        }
        rules = {
            "clearance_mils": clearance_mils,
            "track_width_mils": float(track_width_mils),
            "via_size_mils": via_size_mils,
            "via_drill_mils": via_drill_mils,
        }
        wanted = None if nets is None else [str(n) for n in nets if str(n).strip()]
        try:
            result = await asyncio.to_thread(plan, geometry, rules, wanted)
        except (TypeError, ValueError) as exc:
            return {"ok": False, "reason": str(exc)}
        if not result.get("ok"):
            return result
        unknown = result.pop("unknown_nets", [])
        result["pads_read"] = len(geom_pads)
        result["pads_read"] = len(geom_pads)
        result["existing_tracks"] = len(geom_tracks)
        result["existing_vias"] = len(geom_vias)
        result["obstacles_skipped"] = skipped
        result["inner_copper_ignored"] = inner_copper
        if nets is not None:
            result["requested_nets"] = sorted(
                {str(n) for n in nets if str(n).strip()})
            result["unknown_nets"] = unknown
        if inner_copper:
            # Louder than the unresolved warning, because this one is
            # certain rather than suspected. A stackup can carry many
            # inner copper layers, so on anything but a two-layer board
            # this is most of the copper and a plan that ignores it is
            # not a plan.
            result["ok"] = False
            result["reason"] = (
                f"{inner_copper} segments sit on inner copper layers, "
                f"which this router does not model: it plans on top and "
                f"bottom only. A plan that ignores inner copper would "
                f"route through it. Use it for a two-layer board, or "
                f"route the inner layers in the editor")
        if skipped:
            result["unresolved_layers"] = sorted(unresolved_layers)
            result["scope_warning"] = (
                f"{skipped} objects were left out of the obstacle map "
                f"because their layer could not be resolved. The router "
                f"will route through anything it cannot see, so check "
                f"the plan against those layers before applying it")
        return result

    @mcp.tool()
    async def easyeda_audit_pads_near_board_edge(
        clearance: float = 20.0,
    ) -> dict[str, Any]:
        """Pads too close to the board edge to be made reliably.

        Distance is measured to the OUTLINE SEGMENTS, not to a bounding
        box. A box overstates a rounded or routed-out board, and it
        overstates it in the dangerous direction: a pad that sits close
        to a real curved edge reads as comfortably inside the box, so
        the check would miss exactly the violations it exists to find.

        Pad SIZE is a different matter. EasyEDA carries it in a shape
        object whose structure is not published, so where a width and
        height can be read the distance is copper-to-edge, and where
        they cannot it is centre-to-edge and understates the risk. Every
        result says which it is, and the summary counts them, so a run
        that could read no sizes is visible rather than quietly
        optimistic.

        Args:
            clearance: the minimum acceptable distance, in mils.
        """
        if clearance <= 0:
            return {"ok": False, "reason": "clearance must be positive"}

        outline = await easyeda_get_board_outline()
        if not outline.get("ok"):
            return outline
        segments = outline.get("segments") or []
        if not segments:
            return {"ok": False, "reason": (
                "no board outline is drawn, so there is no edge to "
                "measure against")}

        pads = _call("pcb.pads", timeout=60.0)
        if not pads.get("ok"):
            return pads

        edges = _edges_from(segments)
        if not edges:
            return {"ok": False, "reason": (
                "the outline segments carry no usable coordinates")}

        def _half_extent(pad: dict) -> float | None:
            """Half the pad's larger dimension, or None if unreadable.

            The editor reports the shape as a LIST of
            [shape, width, height, radius], not as a mapping. Reading
            only the mapping form leaves every pad unsized, and the
            audit then measures from the pad CENTRE: copper that
            crosses the board edge reports the clearance its centre
            has, which is the direction that hides the violation.

            The mapping form is still accepted, since nothing rules out
            another build reporting it that way.
            """
            shape = pad.get("pad")
            if isinstance(shape, list) and len(shape) >= 3:
                try:
                    return max(float(shape[1]), float(shape[2])) / 2.0
                except (TypeError, ValueError):
                    return None
            if isinstance(shape, dict):
                for wide, high in (("width", "height"), ("w", "h")):
                    if isinstance(shape.get(wide), (int, float)) and \
                            isinstance(shape.get(high), (int, float)):
                        return max(float(shape[wide]),
                                   float(shape[high])) / 2.0
            return None

        violations = []
        sized = 0
        checked = 0
        for pad in pads.get("pads") or []:
            if not isinstance(pad, dict):
                continue
            x, y = pad.get("x"), pad.get("y")
            if not isinstance(x, (int, float)) or \
                    not isinstance(y, (int, float)):
                continue
            checked += 1
            distance = min(_point_to_segment(float(x), float(y), *e)
                           for e in edges)
            half = _half_extent(pad)
            if half is not None:
                sized += 1
                distance -= half
            if distance < clearance:
                violations.append({
                    "pad": pad.get("padNumber", ""),
                    "net": pad.get("net", ""),
                    "x": float(x), "y": float(y),
                    "distance": round(distance, 3),
                    "measured_from": "copper" if half is not None
                    else "centre",
                })

        return {
            "ok": True,
            "verified_live": pads.get("verified_live"),
            "clearance": clearance,
            "pads_checked": checked,
            "pads_with_a_readable_size": sized,
            "violation_count": len(violations),
            "violations": sorted(violations, key=lambda v: v["distance"]),
        }

    @mcp.tool()
    async def easyeda_audit_vias_near_board_edge(
        clearance: float = 20.0,
    ) -> dict[str, Any]:
        """Vias too close to the board edge to survive routing.

        The same measurement as the pad check and the same reason for
        it, applied to vias: distance to the outline SEGMENTS, never to
        a bounding box, because a box overstates a rounded or routed-out
        board and hides the violations nearest a real curved edge.

        A via close to the edge is worse than a pad there. Depanelling
        cuts through the barrel, and the resulting open circuit is
        intermittent rather than dead, so it survives a functional test.

        Distance is measured to the via's copper where its diameter can
        be read, and to its centre otherwise, and each result says
        which.

        Args:
            clearance: the minimum acceptable distance, in mils.
        """
        if clearance <= 0:
            return {"ok": False, "reason": "clearance must be positive"}

        outline = await easyeda_get_board_outline()
        if not outline.get("ok"):
            return outline
        edges = _edges_from(outline.get("segments") or [])
        if not edges:
            return {"ok": False, "reason": (
                "no board outline is drawn, so there is no edge to "
                "measure against")}

        vias = _call("pcb.vias", timeout=60.0)
        if not vias.get("ok"):
            return vias

        violations = []
        sized = 0
        checked = 0
        for via in vias.get("vias") or []:
            if not isinstance(via, dict):
                continue
            x, y = via.get("x"), via.get("y")
            if not isinstance(x, (int, float)) or \
                    not isinstance(y, (int, float)):
                continue
            checked += 1
            distance = min(_point_to_segment(float(x), float(y), *e)
                           for e in edges)
            diameter = via.get("diameter")
            measured = "centre"
            if isinstance(diameter, (int, float)) and diameter > 0:
                distance -= float(diameter) / 2.0
                measured = "copper"
                sized += 1
            if distance < clearance:
                violations.append({
                    "net": via.get("net", ""),
                    "x": float(x), "y": float(y),
                    "distance": round(distance, 3),
                    "measured_from": measured,
                })

        return {
            "ok": True,
            "verified_live": vias.get("verified_live"),
            "clearance": clearance,
            "vias_checked": checked,
            "vias_with_a_readable_size": sized,
            "violation_count": len(violations),
            "violations": sorted(violations, key=lambda v: v["distance"]),
        }

    @mcp.tool()
    async def easyeda_audit_off_grid_components(
        grid: float = 25.0,
    ) -> dict[str, Any]:
        """Components whose origin does not sit on the placement grid.

        Off-grid parts are not wrong, they are awkward: every later
        alignment, array and length-match works from the grid, so one
        part off it turns tidy work into hand-nudging, and the offset
        propagates into whatever gets aligned to that part.

        Reports the offset rather than judging it. A part deliberately
        placed to a mechanical dimension is off-grid on purpose, and
        nothing here can tell that from a slip.

        Args:
            grid: the placement grid pitch, in mils.
        """
        if grid <= 0:
            return {"ok": False, "reason": "grid must be positive"}

        components = _call("pcb.components", timeout=60.0)
        if not components.get("ok"):
            return components

        def _offset(value: float) -> float:
            """Distance to the NEAREST grid line, not past the last one.

            The remainder alone reports how far past the previous line a
            part sits, so one a hair short of the next line reads as
            nearly a full pitch off. That is a real number about the
            wrong thing, and it sorts the worst offenders backwards.

            Negative coordinates need nothing extra: Python's modulo
            returns a non-negative result for a positive divisor, so a
            part left of the origin measures the same as one right of
            it. An abs() here would be dead code defending against a
            language this is not written in.
            """
            remainder = value % grid
            return min(remainder, grid - remainder)

        off = []
        checked = 0
        for part in components.get("components") or []:
            if not isinstance(part, dict):
                continue
            x, y = part.get("x"), part.get("y")
            if not isinstance(x, (int, float)) or \
                    not isinstance(y, (int, float)):
                continue
            checked += 1
            dx, dy = _offset(float(x)), _offset(float(y))
            # A hair off the grid is floating-point noise from a
            # rotation or a unit conversion, not a placement mistake.
            if max(dx, dy) > 0.001:
                off.append({
                    "designator": part.get("designator", ""),
                    "x": float(x), "y": float(y),
                    "offset_x": round(dx, 4), "offset_y": round(dy, 4),
                })

        return {
            "ok": True,
            "verified_live": components.get("verified_live"),
            "grid": grid,
            "components_checked": checked,
            "violation_count": len(off),
            "off_grid_count": len(off),
            "off_grid": sorted(
                off, key=lambda p: -max(p["offset_x"], p["offset_y"])),
        }

    @mcp.tool()
    async def easyeda_audit_components_outside_outline() -> dict[str, Any]:
        """Components whose origin falls outside the board outline.

        A part off the board is not a drawing mistake to fix later: it
        is not manufactured. The panel is cut to the outline, so the
        part exists in the design, appears in the BOM, is bought and
        placed by nobody.

        Tested by counting how many outline edges a ray from the part
        crosses, which works on an unordered set of segments. That
        matters here because the outline is drawn as loose lines and
        arcs with no guaranteed order, so anything that assumed a walked
        polygon would silently mis-handle a board drawn out of sequence.

        Reports the component ORIGIN, not its body. A part whose origin
        is just inside while half its footprint hangs over the edge is
        not reported, so a clean result is not a promise that everything
        fits.
        """
        outline = await easyeda_get_board_outline()
        if not outline.get("ok"):
            return outline
        edges = _edges_from(outline.get("segments") or [])
        if not edges:
            return {"ok": False, "reason": (
                "no board outline is drawn, so there is nothing for a "
                "component to be outside of")}

        components = _call("pcb.components", timeout=60.0)
        if not components.get("ok"):
            return components

        def _inside(px: float, py: float) -> bool:
            # Ray cast along +x. Odd crossings means inside. Edges are
            # taken as a set, so segment order and direction do not
            # matter.
            crossings = 0
            for x1, y1, x2, y2 in edges:
                if (y1 > py) == (y2 > py):
                    continue          # the edge does not span this ray
                t = (py - y1) / (y2 - y1)
                if x1 + t * (x2 - x1) > px:
                    crossings += 1
            return crossings % 2 == 1

        outside = []
        checked = 0
        for part in components.get("components") or []:
            if not isinstance(part, dict):
                continue
            x, y = part.get("x"), part.get("y")
            if not isinstance(x, (int, float)) or \
                    not isinstance(y, (int, float)):
                continue
            checked += 1
            if not _inside(float(x), float(y)):
                outside.append({
                    "designator": part.get("designator", ""),
                    "x": float(x), "y": float(y),
                })

        return {
            "ok": True,
            "verified_live": components.get("verified_live"),
            "components_checked": checked,
            "violation_count": len(outside),
            "outside_count": len(outside),
            "outside": outside,
            "note": ("tests the component ORIGIN; a part whose origin is "
                     "inside while its body overhangs is not reported"),
        }

    @mcp.tool()
    async def easyeda_audit_mirrored_text() -> dict[str, Any]:
        """Bottom-side text that will read backwards on the real board.

        Text on a bottom layer is viewed through the board, so it has to
        be mirrored to come out readable. Unmirrored bottom silkscreen
        looks perfectly correct in the editor, where you are looking at
        it from the top, and comes back from the fab reversed. That is a
        respin of the silkscreen for a defect nothing on screen shows.

        The reverse is reported too: mirrored text on a TOP layer reads
        backwards for the same reason in the other direction.

        Text whose layer or mirror flag cannot be read is listed as
        unchecked rather than assumed correct, since an assumption in
        either direction here is one that gets manufactured.
        """
        strings = _call("pcb.strings", timeout=60.0)
        if not strings.get("ok"):
            return strings

        # The editor is asked which layer each number is, rather than a
        # table here deciding it. PCB reads carry a NUMERIC layer, and
        # guessing that 2 means bottom would settle, wrongly, whether a
        # board ships with reversed silkscreen.
        #
        # Fetched only when a layer does not resolve by name, and once
        # per call. A board whose text already carries names costs no
        # extra read at all, which is most of them.
        lookup: Optional[dict[str, str]] = None

        wrong, unchecked, checked = [], [], 0
        for item in strings.get("strings") or []:
            if not isinstance(item, dict):
                continue
            raw_layer = item.get("layer", "")
            mirror = item.get("mirror")
            if raw_layer in ("", None) or not isinstance(mirror, bool):
                unchecked.append({
                    "text": item.get("text", ""),
                    "layer": raw_layer,
                    "reason": "no layer or no mirror flag to read",
                })
                continue
            side = _side_of_layer(raw_layer, {})
            if side is None:
                if lookup is None:
                    lookup = _layer_table()
                side = _side_of_layer(raw_layer, lookup)
            if side is None:
                # This used to fall through to "top", which inverted the
                # audit: bottom text read as top, so the unmirrored
                # defect reported clean and correctly mirrored text was
                # flagged as wrong.
                unchecked.append({
                    "text": item.get("text", ""),
                    "layer": raw_layer,
                    "reason": ("the layer is neither a known top nor a "
                               "known bottom layer, and the editor's "
                               "layer list did not resolve it, so which "
                               "side this text is on is not established"),
                })
                continue
            layer = str(raw_layer).upper().replace(" ", "_")
            on_bottom = side == "bottom"
            checked += 1
            if on_bottom and not mirror:
                wrong.append({"text": item.get("text", ""), "layer": layer,
                              "problem": "on a bottom layer and not mirrored"})
            elif not on_bottom and mirror:
                wrong.append({"text": item.get("text", ""), "layer": layer,
                              "problem": "on a top layer and mirrored"})

        return {
            "ok": True,
            "verified_live": strings.get("verified_live"),
            "text_checked": checked,
            "violation_count": len(wrong),
            "wrong_count": len(wrong),
            "wrong": wrong,
            "unchecked": unchecked,
        }

    @mcp.tool()
    async def easyeda_audit_track_widths(
        ignore_below: float = 0.0,
        ratio: float = 0.0,
    ) -> dict[str, Any]:
        """Nets routed at more than one width.

        REPORTS, does not judge. A net at several widths is often a
        mistake, a segment drawn before a rule was set or a rework that
        picked up the default. It is also how a deliberate taper into a
        fine-pitch pad looks, and nothing here can tell those apart, so
        the widths are listed and the call is left to a human.

        Counted per net per LAYER. The same net legitimately changes
        width when it moves between an inner layer and an outer one, so
        folding the layers together would report that as a defect on
        every multi-layer board. (The Altium audit folds them; this one
        deliberately does not.)

        This is also the ONLY width check that works here. The per-net
        rules measured on a live board carry the string "default"
        rather than a width, so nothing can be compared against a rule
        without first resolving a fab capability matrix; internal
        consistency needs no rule at all.

        Args:
            ignore_below: treat widths differing by less than this as
                the same, in mils. Rounding in a unit conversion can
                leave two nominally equal segments differing in the last
                decimal, which is noise rather than a finding.
            ratio: when above 1, report only nets whose widest and
                narrowest differ by more than this factor. 2.0 is the
                Altium audit's threshold and isolates the bug worth
                acting on: a rail routed wide for its current, then
                extended at the editor's default, leaving a thin stub
                welded to a wide bus. 0 (the default) keeps the
                report-everything behaviour.
        """
        lines = _call("pcb.lines", timeout=120.0)
        if not lines.get("ok"):
            return lines

        if ratio and ratio <= 1:
            return {"ok": False, "reason":
                    "ratio must be above 1, or 0 to report every net "
                    "with more than one width; at or below 1 every "
                    "variation qualifies and the filter means nothing"}

        # (net, layer) -> the widths seen, and the narrowest segment
        seen: dict[tuple[str, str], list[float]] = {}
        thinnest: dict[tuple[str, str], dict] = {}
        counted = 0
        for item in lines.get("lines") or []:
            if not isinstance(item, dict):
                continue
            net = str(item.get("net") or "").strip()
            width = item.get("lineWidth", item.get("width"))
            if not net or not isinstance(width, (int, float)):
                # Silkscreen and outline carry no net, and a segment
                # with no readable width says nothing either way.
                continue
            counted += 1
            key = (net, str(item.get("layer", "")))
            seen.setdefault(key, []).append(float(width))
            current = thinnest.get(key)
            if current is None or float(width) < current["width"]:
                thinnest[key] = {"width": float(width),
                                 "x": item.get("startX"),
                                 "y": item.get("startY")}

        findings = []
        for (net, layer), widths in sorted(seen.items()):
            distinct = sorted(set(widths))
            if len(distinct) < 2:
                continue
            if ignore_below and (distinct[-1] - distinct[0]) < ignore_below:
                continue
            span = (distinct[-1] / distinct[0]) if distinct[0] > 0 else 0.0
            if ratio and span <= ratio:
                continue
            thin = thinnest.get((net, layer)) or {}
            findings.append({
                "net": net, "layer": layer,
                "widths": distinct,
                "ratio": round(span, 3),
                "segments": len(widths),
                # Where to look first: a reviewer jumps to the narrow
                # section, not to whichever segment happened to sort
                # first.
                "thin_x": thin.get("x"),
                "thin_y": thin.get("y"),
            })

        # Worst first when a ratio was asked for; a plain report keeps
        # the stable net order it always had.
        if ratio:
            findings.sort(key=lambda f: f["ratio"], reverse=True)

        return {
            "ok": True,
            "verified_live": lines.get("verified_live"),
            "segments_counted": counted,
            "ratio": ratio,
            "violation_count": len(findings),
            "mixed_count": len(findings),
            "mixed": findings,
            "note": ("a deliberate taper looks the same as a mistake here; "
                     "the widths are reported, not judged"),
        }

    @mcp.tool()
    async def easyeda_audit_designator_collisions() -> dict[str, Any]:
        """Footprints on the board sharing one designator.

        Two footprints with the same designator are a real defect, not a
        matter of taste: the BOM counts one part, the netlist binds to
        one of them, and pick-and-place gets two positions for a line
        item that has one. It usually arrives from a copied placement or
        from an annotation that did not finish.

        BOARD ONLY, and that is deliberate. On a schematic a multi-part
        symbol puts the same designator on each of its parts by design,
        so the same check there would report every multi-part IC on the
        sheet. One footprint per designator is the rule that holds.

        Components with no readable designator are counted separately
        rather than grouped together, since an unannotated board would
        otherwise report as one enormous collision.
        """
        components = _call("pcb.components", timeout=60.0)
        if not components.get("ok"):
            return components

        seen: dict[str, list[Any]] = {}
        unnamed = 0
        counted = 0
        for item in components.get("components") or []:
            if not isinstance(item, dict):
                continue
            counted += 1
            designator = str(item.get("designator") or "").strip()
            if not designator:
                unnamed += 1
                continue
            seen.setdefault(designator, []).append(
                item.get("primitiveId") or item.get("uuid"))

        findings = [
            {"designator": designator, "count": len(ids),
             "primitive_ids": ids}
            for designator, ids in sorted(seen.items()) if len(ids) > 1
        ]
        return {
            "ok": True,
            "verified_live": components.get("verified_live"),
            "components_counted": counted,
            "unnamed_count": unnamed,
            "violation_count": len(findings),
            "collision_count": len(findings),
            "collisions": findings,
        }

    @mcp.tool()
    async def easyeda_audit_single_pad_nets() -> dict[str, Any]:
        """Nets that reach exactly one pad on the board.

        A net with one pad connects nothing. It is the shape a dropped
        wire leaves behind, and it survives layout because a one-pad net
        has nothing to route and so never appears as unrouted.

        REPORTS, does not judge. A test point, a mounting hole and a
        shield tab are all legitimately one pad on their own net, and
        nothing readable here separates those from a connection that was
        meant to exist.

        Counted over PADS, not the netlist. A net can carry tracks and
        vias and still reach one pad, so counting copper would hide
        exactly the case this looks for.
        """
        pads = _call("pcb.pads", timeout=120.0)
        if not pads.get("ok"):
            return pads

        per_net: dict[str, list[Any]] = {}
        unnetted = 0
        counted = 0
        for item in pads.get("pads") or []:
            if not isinstance(item, dict):
                continue
            counted += 1
            net = str(item.get("net") or "").strip()
            if not net:
                # An unconnected pad carries no net name at all, which
                # is a different finding from a net with one pad on it.
                unnetted += 1
                continue
            per_net.setdefault(net, []).append(
                item.get("primitiveId") or item.get("uuid"))

        findings = [
            {"net": net, "primitive_ids": ids}
            for net, ids in sorted(per_net.items()) if len(ids) == 1
        ]
        return {
            "ok": True,
            "verified_live": pads.get("verified_live"),
            "pads_counted": counted,
            "unnetted_pad_count": unnetted,
            "nets_counted": len(per_net),
            "violation_count": len(findings),
            "single_pad_count": len(findings),
            "single_pad_nets": findings,
            "note": ("a test point or mounting hole is legitimately a "
                     "one-pad net; these are reported, not judged"),
        }

    @mcp.tool()
    async def easyeda_audit_placement_collisions(
        clearance: float = 0.0,
    ) -> dict[str, Any]:
        """Placed components whose extents overlap or nearly touch.

        REPORTS, does not judge. A bounding box encloses a footprint's
        silkscreen as well as its copper, and silkscreen crossing a
        neighbour is routine. What actually decides whether two parts
        can be assembled is a courtyard, and nothing readable on this
        backend reports one. So a pair here is a place to look.

        Two reads whatever the board size: every component, then every
        bounding box in one batch.

        Args:
            clearance: report pairs closer than this, in mils. Zero
                reports only true overlaps. A small positive value finds
                the near misses, which are often the real problem: parts
                two mils apart pass an overlap test and cannot be hand
                soldered.
        """
        if clearance < 0:
            return {"ok": False, "reason": "clearance cannot be negative"}

        components = _call("pcb.components", timeout=60.0)
        if not components.get("ok"):
            return components

        by_id: dict[str, str] = {}
        for item in components.get("components") or []:
            if not isinstance(item, dict):
                continue
            identifier = item.get("primitiveId") or item.get("uuid")
            if not identifier:
                continue
            designator = ""
            for key in ("designator", "name", "reference", "refDes"):
                found = item.get(key)
                if isinstance(found, str) and found.strip():
                    designator = found.strip()
                    break
            by_id[str(identifier)] = designator or str(identifier)

        if len(by_id) < 2:
            # The early return needs the agreed field too: an
            # aggregator reading a reply with no violation_count cannot
            # tell "nothing to check" from "key I do not know", and the
            # safe reading of the latter is not zero.
            return {"ok": True, "components_counted": len(by_id),
                    "pairs_checked": 0, "violation_count": 0,
                    "collision_count": 0,
                    "collisions": [],
                    "note": "fewer than two components: nothing can collide"}

        boxes = _call("pcb.bboxes",
                      {"primitive_ids": sorted(by_id)}, timeout=300.0)
        if not boxes.get("ok"):
            return boxes

        measured: dict[str, tuple] = {}
        unmeasured = 0
        for entry in boxes.get("boxes") or []:
            if not isinstance(entry, dict):
                continue
            box = entry.get("bbox")
            identifier = str(entry.get("primitive_id") or "")
            if not isinstance(box, dict) or not identifier:
                unmeasured += 1
                continue
            try:
                measured[identifier] = (
                    float(box["minX"]), float(box["minY"]),
                    float(box["maxX"]), float(box["maxY"]))
            except (KeyError, TypeError, ValueError):
                # A box in some other shape. Treating it as absent is
                # right: a pair not compared must not read as a pair
                # that was compared and found clear.
                unmeasured += 1

        findings = []
        identifiers = sorted(measured)
        pairs = 0
        for index, first in enumerate(identifiers):
            ax1, ay1, ax2, ay2 = measured[first]
            for second in identifiers[index + 1:]:
                pairs += 1
                bx1, by1, bx2, by2 = measured[second]
                # Gap along each axis: negative means they overlap on
                # that axis. Two boxes clash only when BOTH axes do.
                gap_x = max(bx1 - ax2, ax1 - bx2)
                gap_y = max(by1 - ay2, ay1 - by2)
                separation = max(gap_x, gap_y)
                # One comparison covers both cases. At clearance 0 a
                # separation of exactly 0 is two boxes touching, which
                # is not an overlap and is correctly skipped.
                if separation >= clearance:
                    continue
                findings.append({
                    "a": by_id.get(first, first),
                    "b": by_id.get(second, second),
                    "separation": separation,
                    "overlapping": separation < 0,
                })

        findings.sort(key=lambda f: f["separation"])
        return {
            "ok": True,
            "verified_live": boxes.get("verified_live"),
            "components_counted": len(by_id),
            "measured": len(measured),
            "unmeasured": unmeasured,
            "pairs_checked": pairs,
            "clearance": clearance,
            "violation_count": len(findings),
            "collision_count": len(findings),
            "collisions": findings,
            "note": ("a bounding box includes silkscreen, so an overlap "
                     "is a place to look rather than a fault; a "
                     "courtyard is what decides assembly and this "
                     "backend does not report one"),
        }

    @mcp.tool()
    async def easyeda_audit_placeholder_values(
        scope: str = "both",
    ) -> dict[str, Any]:
        """Components still carrying an "I'll fix this later" string.

        A part goes down as a placeholder, TBD goes in its value, and
        six months later the assembly drawing says TBD and the fab
        calls. Cheap to find here and expensive to find there.

        Matched whole-string after trimming, case-insensitive: tbd, tba,
        todo, fixme, xxx, xx, ?, ??, ???, -, --, placeholder, filler,
        ask, unknown, n/a, na, none, null, value, changeme.

        Whole-string on purpose. A substring rule would flag a resistor
        valued "1k" for containing "1" and a part named "NAND" for
        containing "na".

        EMPTY values are not reported. A connector, a mounting hole and
        most ICs carry no value by design, so flagging them would bury
        the real findings.

        Scans every readable string field rather than one named value,
        because EasyEDA's published reference lists methods and not the
        shape of what they return. That also catches a placeholder left
        in a manufacturer or part-number field, which is where it does
        the most damage.

        Args:
            scope: "both" (default), "pcb" or "schematic".
        """
        wanted = str(scope or "both").strip().lower()
        if wanted not in ("both", "pcb", "schematic"):
            return {"ok": False, "reason": (
                f"scope must be both, pcb or schematic, not {scope!r}")}

        sides = []
        if wanted in ("both", "pcb"):
            sides.append(("pcb", "pcb.components"))
        if wanted in ("both", "schematic"):
            sides.append(("schematic", "sch.components"))

        findings = []
        checked_fields = 0
        components = 0
        for side, command in sides:
            reply = _call(command, timeout=60.0)
            if not reply.get("ok"):
                return reply
            for item in reply.get("components") or []:
                if not isinstance(item, dict):
                    continue
                components += 1
                designator = ""
                for key in ("designator", "name", "reference", "refDes"):
                    found = item.get(key)
                    if isinstance(found, str) and found.strip():
                        designator = found.strip()
                        break
                for field, value in sorted(item.items()):
                    if not isinstance(value, str):
                        continue
                    checked_fields += 1
                    trimmed = value.strip()
                    if not trimmed:
                        # Empty is a different finding and belongs to a
                        # different audit; reporting it here would bury
                        # these.
                        continue
                    if trimmed.lower() in _PLACEHOLDER_VALUES:
                        findings.append({
                            "side": side,
                            "designator": designator or "(unnamed)",
                            "field": field,
                            "value": trimmed,
                        })

        findings.sort(key=lambda f: (f["designator"], f["field"]))
        return {
            "ok": True,
            "scope": wanted,
            "components_checked": components,
            "fields_checked": checked_fields,
            "violation_count": len(findings),
            "placeholder_count": len(findings),
            "placeholders": findings,
            "note": ("empty values are not reported here: most ICs and "
                     "connectors carry none by design"),
        }

    @mcp.tool()
    async def easyeda_audit_via_annular_ring(
        minimum_ring: float = 5.0,
    ) -> dict[str, Any]:
        """Vias whose copper ring around the drill is too thin to make.

        The ring is (diameter - holeDiameter) / 2. Too thin and drill
        wander breaks out of the pad: an open circuit that appears on
        some boards of a batch and not others, which is the most
        expensive kind of fault to chase.

        Field names are measured rather than assumed: a session on
        reported every via carrying ``diameter``,
        ``holeDiameter``, ``net``, ``x``, ``y`` and ``primitiveId``.
        A via missing either number is counted as unreadable rather
        than passed, since a ring nobody computed is not a ring that
        passed.

        Args:
            minimum_ring: smallest acceptable ring, in mils. The
                default is a common fab floor; check the chosen fab's
                capability table rather than trusting it.
        """
        if minimum_ring <= 0:
            return {"ok": False, "reason": "minimum_ring must be positive"}

        reply = _call("pcb.vias", timeout=60.0)
        if not reply.get("ok"):
            return reply

        findings = []
        unreadable = 0
        counted = 0
        for via in reply.get("vias") or []:
            if not isinstance(via, dict):
                continue
            counted += 1
            diameter = via.get("diameter")
            hole = via.get("holeDiameter")
            if not isinstance(diameter, (int, float)) or not isinstance(
                    hole, (int, float)):
                unreadable += 1
                continue
            ring = (float(diameter) - float(hole)) / 2.0
            if ring < minimum_ring:
                findings.append({
                    "primitive_id": via.get("primitiveId"),
                    "net": via.get("net"),
                    "x": via.get("x"), "y": via.get("y"),
                    "diameter": float(diameter),
                    "hole_diameter": float(hole),
                    "ring": round(ring, 3),
                    "negative": ring <= 0,
                })

        findings.sort(key=lambda f: f["ring"])
        return {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "vias_counted": counted,
            "unreadable": unreadable,
            "minimum_ring": minimum_ring,
            "violation_count": len(findings),
            "violations": findings,
            "note": ("a NEGATIVE ring means the drill is wider than the "
                     "pad, which renders as a via and cannot conduct"),
        }

    @mcp.tool()
    async def easyeda_audit_dangling_track_ends(
        tolerance: float = 1.0,
    ) -> dict[str, Any]:
        """Track ends that touch nothing else on their own net.

        Port of the Altium bad-connections audit. A segment whose end
        sits near, but not on, the next thing looks connected on
        screen at any sane zoom, and the photoplot does not bridge it:
        a real open, found at test rather than at review.

        NETS WITH A POUR ARE SKIPPED, and that decision is what makes
        the result readable. A ground track legitimately ends inside
        poured copper, and whether an endpoint lands in a polygon is
        not something this can test from the measured outline, so
        every ground track would be reported. Skipping those nets
        loses coverage on exactly the nets least likely to be broken,
        and keeps the report to signal nets where a dangling end is
        unambiguous. The count of skipped nets is returned rather than
        hidden.

        Fields are the measured ones: lines carry ``startX``,
        ``startY``, ``endX``, ``endY``, ``net`` and ``layer``; pads and
        vias carry ``x``, ``y`` and ``net``; pours carry ``net``. Arcs
        are excluded because no measured arc carried a net at all.

        Args:
            tolerance: how close counts as touching, in mils. The
                router places tracks on a sub-mil grid, so an exact
                match is the wrong test.

        Returns:
            {ok, checked, violation_count, violations: [{net, layer,
             x, y, primitive_id}], nets_skipped_for_pours}.
        """
        if tolerance < 0:
            return {"ok": False,
                    "reason": "tolerance must not be negative"}

        sections = {}
        verified = None
        for key, command in (("lines", "pcb.lines"), ("pads", "pcb.pads"),
                             ("vias", "pcb.vias"), ("pours", "pcb.pours")):
            reply = _call(command, timeout=120.0)
            if not reply.get("ok"):
                return reply
            verified = reply.get("verified_live")
            sections[key] = [x for x in (reply.get(key) or [])
                             if isinstance(x, dict)]

        poured_nets = {str(p.get("net") or "").strip()
                       for p in sections["pours"]}
        poured_nets.discard("")

        # Every point a track end may legitimately land on, per net.
        anchors: dict[str, list] = {}

        def _add(net, x, y):
            net = str(net or "").strip()
            if not net or not isinstance(x, (int, float)) or not isinstance(
                    y, (int, float)):
                return
            anchors.setdefault(net, []).append((float(x), float(y)))

        for pad in sections["pads"]:
            _add(pad.get("net"), pad.get("x"), pad.get("y"))
        for via in sections["vias"]:
            _add(via.get("net"), via.get("x"), via.get("y"))
        for line in sections["lines"]:
            _add(line.get("net"), line.get("startX"), line.get("startY"))
            _add(line.get("net"), line.get("endX"), line.get("endY"))

        limit = float(tolerance) ** 2
        findings = []
        checked = 0
        for line in sections["lines"]:
            net = str(line.get("net") or "").strip()
            if not net or net in poured_nets:
                continue
            here = anchors.get(net) or []
            for x_key, y_key in (("startX", "startY"), ("endX", "endY")):
                x, y = line.get(x_key), line.get(y_key)
                if not isinstance(x, (int, float)) or not isinstance(
                        y, (int, float)):
                    continue
                checked += 1
                # The endpoint matches ITSELF in the anchor list, so a
                # connected end has at least two hits and a dangling
                # one exactly the one.
                touching = sum(
                    1 for (ax, ay) in here
                    if (ax - x) ** 2 + (ay - y) ** 2 <= limit)
                if touching <= 1:
                    findings.append({
                        "net": net,
                        "layer": line.get("layer"),
                        "x": x, "y": y,
                        "primitive_id": line.get("primitiveId"),
                    })

        return {
            "ok": True,
            "verified_live": verified,
            "checked": checked,
            "tolerance": tolerance,
            "violation_count": len(findings),
            "violations": findings,
            "nets_skipped_for_pours": len(poured_nets),
            "note": ("nets with a pour are skipped: a track ending in "
                     "poured copper is correct, and testing that needs "
                     "polygon containment this does not attempt"),
        }

    @mcp.tool()
    async def easyeda_audit_parts_excluded_from_bom() -> dict[str, Any]:
        """Placed components that will not appear on the BOM.

        The EasyEDA analogue of the Altium not-fitted audit, which has
        no direct counterpart here because EasyEDA has no assembly
        variants. The DEFECT is the same and it is expensive: a part
        sits on the board, gets a footprint and gets routed, and
        nobody orders it, which is discovered at assembly.

        REPORTS, does not judge. Mounting holes, fiducials, test
        points and shield cans are excluded from the BOM on purpose
        and are the majority of what this finds on a healthy board.
        What it exists to surface is the ONE resistor somebody
        unticked while copying a block. So the list is grouped by
        whether the part carries a part number: an excluded component
        WITH a Partnumber is the interesting case, since a part
        deliberately off the BOM rarely has one.

        Fields are the measured ones: ``addIntoBom`` on each
        component, and ``Partnumber`` among its parameters.

        Returns:
            {ok, checked, violation_count, violations, excluded_total,
             source}. ``violations`` holds only the excluded parts that
            carry a part number; ``excluded_total`` counts them all.
        """
        reply = _schematic_parts()
        if not reply.get("ok"):
            return reply

        excluded_total = 0
        findings = []
        checked = 0
        for item in reply.get("parts") or []:
            props = item["params"]
            checked += 1
            flag = props.get("Add into BOM", props.get("addIntoBom"))
            if isinstance(flag, str):
                included = flag.strip().lower() not in ("no", "false", "0")
            elif flag is None:
                continue          # not reported: nothing to judge
            else:
                included = bool(flag)
            if included:
                continue
            excluded_total += 1
            mpn = str(props.get("Partnumber") or "").strip()
            if mpn and not mpn.startswith("="):
                findings.append({
                    "designator": item["designator"],
                    "part_number": mpn,
                    "name": props.get("Name"),
                })

        return {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "source": reply.get("source"),
            "checked": checked,
            "excluded_total": excluded_total,
            "violation_count": len(findings),
            "violations": findings,
            "note": ("a part with a part number that is off the BOM is "
                     "the case worth a look; mounting holes and "
                     "fiducials are excluded on purpose and carry none"),
        }

    @mcp.tool()
    async def easyeda_audit_degenerate_copper() -> dict[str, Any]:
        """Fills and pours whose outline cannot enclose an area.

        Port of the Altium invalid-regions audit. A region left behind
        by a cancelled pour, or mangled by an import, renders as
        nothing: the board LOOKS as though it has that ground plane
        and does not. Nothing on screen shows the difference, which is
        what makes it worth a check rather than a glance.

        Counting is deliberately conservative. The outline is a flat
        list mixing coordinates with segment markers, measured as
        ``[546.9685, 341.063, "L", 547.0866, ...]``, and only the
        numbers are counted: three points need six of them. If a
        marker like an arc carries extra numeric parameters the count
        comes out HIGH, so a real degenerate could be missed, but a
        healthy region is never flagged. Missing the odd defect is
        recoverable; a review tool that cries wolf is not.

        REPORTS, does not delete. Removing a region that turns out to
        be legitimately tiny is worse than listing it.

        Returns:
            {ok, checked, violation_count, violations: [{kind, layer,
             net, name, points_seen, primitive_id}]}.
        """
        findings = []
        checked = 0
        verified = None
        for kind, command in (("fill", "pcb.fills"), ("pour", "pcb.pours")):
            reply = _call(command, timeout=60.0)
            if not reply.get("ok"):
                return reply
            verified = reply.get("verified_live")
            for item in reply.get(kind + "s") or []:
                if not isinstance(item, dict):
                    continue
                checked += 1
                shape = item.get("complexPolygon")
                outline = None
                if isinstance(shape, dict):
                    outline = shape.get("polygon")
                elif isinstance(shape, list):
                    outline = shape
                numbers = [v for v in (outline or [])
                           if isinstance(v, (int, float))]
                # Three points, so six coordinates, is the minimum that
                # can enclose anything at all.
                if len(numbers) >= 6:
                    continue
                findings.append({
                    "kind": kind,
                    "layer": item.get("layer"),
                    "net": item.get("net"),
                    "name": item.get("pourName"),
                    "points_seen": len(numbers) // 2,
                    "primitive_id": item.get("primitiveId"),
                })

        return {
            "ok": True,
            "verified_live": verified,
            "checked": checked,
            "violation_count": len(findings),
            "violations": findings,
            "note": ("a region with no area renders as nothing, so the "
                     "board looks as though it has copper it does not"),
        }

    @mcp.tool()
    async def easyeda_audit_mpn_inconsistencies() -> dict[str, Any]:
        """The same library part placed with different part numbers.

        Two presumably-identical components pointing at different MPNs
        is almost always a defect: a typo, or an override made while
        cloning a sub-circuit. Occasionally it means the design wants
        two sources and lost its alternates table. Either way a
        reviewer should see it before the BOM is bought.

        Port of the Altium audit, which groups by library reference.
        Here that is ``Design Item ID`` plus ``Library Name`` from the
        component's parameters, falling back to the library item's
        uuid, which every component carries. The part number is
        ``Partnumber``. All three names are measured from a live
        schematic rather than assumed, which matters because the
        neighbouring ``PP Comment`` holds the formula ``=Comment`` and
        would have made a plausible-looking grouping key that groups
        nothing.

        Blank part numbers are counted separately, not compared: an
        unfilled field is a different problem from a contradictory one,
        and mixing them buries the contradiction.

        Returns:
            {ok, checked, violation_count, violations: [{library_item,
             part_numbers, designators}], blank_part_numbers}.
        """
        reply = _schematic_parts()
        if not reply.get("ok"):
            return reply

        groups: dict[str, dict[str, list]] = {}
        blank = 0
        checked = 0
        for item in reply.get("parts") or []:
            props = item["params"]
            designator = item["designator"]
            mpn = str(props.get("Partnumber") or "").strip()
            # A formula that never resolved is not a part number; the
            # same '=' that made ComponentLink1URL useless.
            if mpn.startswith("="):
                mpn = ""
            key = " / ".join(x for x in (
                str(props.get("Design Item ID") or "").strip(),
                str(props.get("Library Name") or "").strip(),
            ) if x) or item.get("library_uuid") or ""
            if not key:
                continue
            checked += 1
            if not mpn:
                blank += 1
                continue
            bucket = groups.setdefault(key, {"mpns": [], "designators": []})
            if mpn not in bucket["mpns"]:
                bucket["mpns"].append(mpn)
            bucket["designators"].append(designator or "?")

        violations = [
            {"library_item": key,
             "part_numbers": sorted(data["mpns"]),
             "designators": sorted(data["designators"])}
            for key, data in sorted(groups.items())
            if len(data["mpns"]) > 1
        ]
        return {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "checked": checked,
            "violation_count": len(violations),
            "violations": violations,
            "blank_part_numbers": blank,
            "note": ("a blank Partnumber is counted, not compared: an "
                     "unfilled field is a different problem from a "
                     "contradictory one"),
        }

    @mcp.tool()
    async def easyeda_audit_missing_datasheets() -> dict[str, Any]:
        """ICs with no fetchable datasheet URL among their parameters.

        Port of the Altium audit, checking the same slots it does:
        ``HelpURL``, ``Datasheet``, ``DatasheetURL`` and any
        ``ComponentLink*URL``. A slot counts only when its value
        contains ``://``, which is what separates a real link from a
        placeholder.

        That test earns its keep here. A live schematic reported
        ``ComponentLink1URL`` as the literal string ``=HelpURL``, an
        unresolved display formula rather than an address, and a
        presence check would have called that part documented.

        Reads the SCHEMATIC, because that is where parameters live: a
        schematic tab has to be active or the editor refuses, and the
        refusal is passed through rather than reported as a clean
        board. Component classification uses the same helper as the
        Altium side, so an IC is an IC on both.

        A MEASUREMENT GAP worth knowing before trusting a run. The
        only ``sch.components`` sample captured so far is a mounting
        hole, whose parameters are unresolved templates. The same
        board's ``sch.netlist`` reports a real IC with a fully
        resolved ``ComponentLink1URL`` pointing at a manufacturer PDF.
        So it is not yet established whether ``sch.components``
        resolves parameters for ordinary parts or returns templates
        for all of them, and if it returns templates this audit will
        report documented ICs as missing. Confirming that needs one
        sample of a real IC from ``sch.components``; until then, cross
        a surprising result against ``easyeda_get_schematic_netlist``.

        Returns:
            {ok, checked, violation_count, violations: [{designator,
             name, links_seen}]}. An IC with no parameters at all is a
            violation; a part that is not an IC is not checked.
        """
        from ..audit import _component_class_from_designator

        reply = _schematic_parts()
        if not reply.get("ok"):
            return reply

        slots = ("HELPURL", "DATASHEET", "DATASHEETURL")
        findings = []
        checked = 0
        for item in reply.get("parts") or []:
            designator = item["designator"]
            if _component_class_from_designator(designator) != "ic":
                continue
            checked += 1
            props = item["params"]
            seen = []
            covered = False
            for key, value in props.items():
                upper = str(key).upper()
                if upper in slots or upper.startswith("COMPONENTLINK"):
                    text = str(value or "")
                    seen.append(key)
                    if "://" in text:
                        covered = True
            if not covered:
                findings.append({
                    "designator": designator,
                    "name": props.get("Name") or props.get("name"),
                    "links_seen": sorted(seen),
                })

        return {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "source": reply.get("source"),
            "checked": checked,
            "violation_count": len(findings),
            "violations": findings,
            "note": ("a slot counts only when it holds '://': a live "
                     "board carried ComponentLink1URL as the formula "
                     "'=HelpURL', which documents nothing"),
        }

    @mcp.tool()
    async def easyeda_audit_missing_decoupling() -> dict[str, Any]:
        """ICs whose power pins have no capacitor on the same net.

        The single most-skipped pre-release check: a missing local
        bypass passes ERC, passes DRC, and bites at first power-on as
        brown-outs and random resets.

        Runs the SAME engine as the Altium audit
        (find_missing_decoupling_from_bom), fed from measured EasyEDA
        data rather than a reimplementation, so the two backends put an
        IC in the same bucket. Components carry their pads nested, and
        each pad carries its net, so one read is enough.

        ONE LIMITATION, and it is the honest direction to fail in: a
        PCB pad has a NUMBER but no pin NAME, so a power pin is
        recognised by its NET name only (VCC / VDD / GND and the rest),
        never by a pin called "VDD" sitting on an oddly-named net. The
        shared engine SKIPS an IC with no recognised power pins rather
        than guessing, so such a part is left unreported instead of
        being reported wrongly. Reading pin names needs the schematic,
        which is a different document context.

        Returns:
            {ok, checked, violations, items: [{designator, status,
             uncovered_pins, covered_pin_count}]} where status is
            "missing" (no power pin has a cap) or "partial". Fully
            covered ICs are not listed: there is nothing to fix.
        """
        from ..audit import find_missing_decoupling_from_bom

        reply = _call("pcb.components", timeout=120.0)
        if not reply.get("ok"):
            return reply

        components = []
        without_pads = 0
        for item in reply.get("components") or []:
            if not isinstance(item, dict):
                continue
            pads = item.get("pads")
            if not isinstance(pads, list) or not pads:
                without_pads += 1
                continue
            components.append({
                "designator": item.get("designator") or "",
                # The engine reads pin/name/net. A pad has no name, so
                # the key is written empty. That is DOCUMENTATION, not
                # a requirement: the engine reads it as
                # `.get("name") or ""`, so omitting it behaves
                # identically, and a mutation dropping it survives.
                # It stays because the call site is where a reader asks
                # what a pad does and does not carry.
                "pins": [
                    {"pin": str(p.get("padNumber") or ""),
                     "name": "",
                     "net": str(p.get("net") or "")}
                    for p in pads if isinstance(p, dict)
                ],
            })

        result = find_missing_decoupling_from_bom(
            {"components": components})
        result["ok"] = True
        # The shared engine answers with "violations" as a COUNT. Give
        # it the agreed name too rather than changing the engine, which
        # the Altium audit returns verbatim (task #56).
        result["violation_count"] = result.get("violations", 0)
        result["verified_live"] = reply.get("verified_live")
        result["components_without_pads"] = without_pads
        result["note"] = ("power pins are recognised by NET name only "
                          "here, since a PCB pad carries no pin name; "
                          "an IC with no recognised power pin is skipped "
                          "rather than guessed at")
        return result

    @mcp.tool()
    async def easyeda_audit_signal_vias_without_return(
        radius_mils: float = 50.0,
    ) -> dict[str, Any]:
        """Signal vias with no nearby ground / power via for return
        current.

        Port of the Altium audit, same heuristic on both backends: for
        every via NOT on a power/ground net, look for at least one
        power/ground via within ``radius_mils``. When a high-speed
        signal changes layers the return current has to cross the
        dielectric somewhere; a nearby reference via carries it
        cleanly, and without one it detours through the plane.

        Net classification mirrors the Altium side's
        IsPowerOrGroundNetName exactly (GND vocabulary, any name
        containing GND, and the V/+/- rail prefixes), so the two
        backends flag the same boards the same way. This is a
        SIMPLIFIED proximity heuristic, not a stackup-aware analyser;
        for first-pass review it catches the obvious cases.

        Via fields are the measured ones from a live session
        measured: every via carries ``net``, ``x``, ``y`` and
        ``primitiveId``. The PCB canvas is mils, so the radius needs no
        conversion. A via with unreadable coordinates is counted as
        unreadable rather than passed.

        Args:
            radius_mils: how close a return via must be. Default 50
                mils; typical good practice is within 1-2 mm.

        Returns:
            {ok, checked, violations, unreadable, radius_mils,
             items: [{primitive_id, net, x, y}]}.
        """
        if radius_mils <= 0:
            return {"ok": False,
                    "reason": "radius_mils must be a positive distance"}

        reply = _call("pcb.vias", timeout=60.0)
        if not reply.get("ok"):
            return reply

        signal: list[dict] = []
        reference: list[tuple[float, float]] = []
        unreadable = 0
        for via in reply.get("vias") or []:
            if not isinstance(via, dict):
                continue
            x, y = via.get("x"), via.get("y")
            if not isinstance(x, (int, float)) or not isinstance(
                    y, (int, float)):
                unreadable += 1
                continue
            if _is_power_or_ground_net(str(via.get("net") or "")):
                reference.append((float(x), float(y)))
            else:
                signal.append(via)

        radius_sq = float(radius_mils) ** 2
        items = []
        for via in signal:
            vx, vy = float(via["x"]), float(via["y"])
            if not any((vx - rx) ** 2 + (vy - ry) ** 2 <= radius_sq
                       for rx, ry in reference):
                items.append({
                    "primitive_id": via.get("primitiveId"),
                    "net": via.get("net"),
                    "x": via.get("x"), "y": via.get("y"),
                })

        return {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "checked": len(signal),
            # violation_count is the name every audit answers to; the
            # Altium original spells this one "violations" as a COUNT,
            # so both are kept and they say the same thing (task #56).
            "violation_count": len(items),
            "violations": len(items),
            "unreadable": unreadable,
            "radius_mils": radius_mils,
            "items": items,
            "note": ("proximity heuristic, not stackup-aware: it flags "
                     "a signal via with no reference via in range, not "
                     "every return-path problem"),
        }

    @mcp.tool()
    async def easyeda_audit_unconnected_component_pads(
        minimum_pads: int = 3,
    ) -> dict[str, Any]:
        """Components with pads on no net, counted per component.

        The shared unconnected-pins tool names loose pins board-wide;
        this groups them by OWNER, which is what a reviewer acts on: an
        IC with four floating pads is one finding, not four.

        ONE read. Components carry their pads nested (measured live
        measured: every component reported a ``pads`` array whose
        entries carry ``net`` and ``padNumber``), so there is no second
        query and no positional matching between two lists.

        REPORTS, does not judge: a mounting pad, a heatsink tab and a
        deliberately floating shield all look identical here. Two-pad
        parts are excluded by default because a decoupling cap mid-
        placement is noise, not news.

        Args:
            minimum_pads: only components with at least this many pads
                are examined. The default skips passives.
        """
        if minimum_pads < 1:
            return {"ok": False, "reason": "minimum_pads must be positive"}

        reply = _call("pcb.components", timeout=60.0)
        if not reply.get("ok"):
            return reply

        findings = []
        examined = 0
        without_pads = 0
        for item in reply.get("components") or []:
            if not isinstance(item, dict):
                continue
            pads = item.get("pads")
            if not isinstance(pads, list) or not pads:
                # A component whose pads are unreadable has not been
                # checked, and must not be filed as fully connected.
                without_pads += 1
                continue
            if len(pads) < minimum_pads:
                continue
            examined += 1
            floating = []
            for pad in pads:
                if not isinstance(pad, dict):
                    continue
                if not str(pad.get("net") or "").strip():
                    floating.append(str(pad.get("padNumber") or "?"))
            if floating:
                designator = ""
                for key in ("designator", "name"):
                    found = item.get(key)
                    if isinstance(found, str) and found.strip():
                        designator = found.strip()
                        break
                findings.append({
                    "designator": designator or "(unnamed)",
                    "primitive_id": item.get("primitiveId"),
                    "pad_count": len(pads),
                    "floating_count": len(floating),
                    "floating_pads": floating,
                })

        findings.sort(key=lambda f: -f["floating_count"])
        return {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "examined": examined,
            "components_without_readable_pads": without_pads,
            "minimum_pads": minimum_pads,
            "violation_count": len(findings),
            "finding_count": len(findings),
            "findings": findings,
            "note": ("a floating pad is a place to look, not a verdict: "
                     "mounting pads and shield tabs float by design"),
        }

    @mcp.tool()
    async def easyeda_audit_acute_angles(
        threshold_degrees: float = 90.0,
    ) -> dict[str, Any]:
        """Track joints that meet at an acute angle.

        An acute joint leaves a sliver of gap the etchant cannot clear
        reliably (an acid trap): some boards of a batch come back with a
        short or a spur there and others do not.

        Segments are grouped by NET and LAYER and compared only where
        they SHARE an endpoint, because two tracks of different nets
        meeting at any angle is a different problem, and a crossing is
        not a joint. The angle measured is between the two directions
        LEAVING the shared point, so a straight continuation reads as
        180 degrees and a hairpin as near zero.

        Field names are measured: every line carries
        ``startX``, ``startY``, ``endX``, ``endY``, ``net`` and
        ``layer``. Segments missing any are counted unreadable rather
        than skipped silently.

        Args:
            threshold_degrees: report joints tighter than this. The
                default of 90 reports everything acute; some fabs only
                care below 60.
        """
        import math

        if not 0 < threshold_degrees <= 180:
            return {"ok": False, "reason": (
                "threshold_degrees must be between 0 and 180")}

        reply = _call("pcb.lines", timeout=120.0)
        if not reply.get("ok"):
            return reply

        def _key(x: float, y: float) -> tuple:
            # Endpoints are floats; a hundredth of a mil is far tighter
            # than any real join and far looser than float noise.
            return (round(x * 100), round(y * 100))

        joints: dict[tuple, list] = {}
        unreadable = 0
        counted = 0
        for line in reply.get("lines") or []:
            if not isinstance(line, dict):
                continue
            counted += 1
            try:
                x1, y1 = float(line["startX"]), float(line["startY"])
                x2, y2 = float(line["endX"]), float(line["endY"])
            except (KeyError, TypeError, ValueError):
                unreadable += 1
                continue
            net = str(line.get("net") or "")
            layer = str(line.get("layer") or "")
            for own, other in (((x1, y1), (x2, y2)), ((x2, y2), (x1, y1))):
                joints.setdefault(
                    (net, layer, _key(*own)), []).append((own, other))

        findings = []
        for (net, layer, _), ends in joints.items():
            if len(ends) < 2:
                continue
            for a in range(len(ends)):
                for b in range(a + 1, len(ends)):
                    (px, py), (ax, ay) = ends[a]
                    _, (bx, by) = ends[b]
                    v1 = (ax - px, ay - py)
                    v2 = (bx - px, by - py)
                    n1 = math.hypot(*v1)
                    n2 = math.hypot(*v2)
                    if n1 == 0 or n2 == 0:
                        continue
                    cos = (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)
                    angle = math.degrees(math.acos(max(-1.0, min(1.0, cos))))
                    if angle < threshold_degrees:
                        findings.append({
                            "net": net, "layer": layer,
                            "x": px, "y": py,
                            "angle_degrees": round(angle, 2),
                        })

        findings.sort(key=lambda f: f["angle_degrees"])
        return {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "segments_counted": counted,
            "unreadable": unreadable,
            "threshold_degrees": threshold_degrees,
            "violation_count": len(findings),
            "finding_count": len(findings),
            "findings": findings,
            "note": ("arcs are not examined: the measured arc shape "
                     "carries no net field, so an arc-to-track joint "
                     "cannot be attributed to a net from this data"),
        }

    @mcp.tool()
    async def easyeda_audit_via_antennas() -> dict[str, Any]:
        """Vias whose net has copper on fewer than two layers.

        A via joins layers. When everything its net owns sits on ONE
        layer, the via joins that layer to nothing: a stub into the
        board that radiates and reflects instead of connecting. It
        usually survives from a rerouted track whose via nobody deleted.

        Copper is counted from TRACKS, PADS, POURS and FILLS together,
        because a via legitimately lands in a plane pour that carries no
        tracks at all. A pad whose layer reads as MULTI reaches every
        layer by construction, so its net is never an antenna candidate.

        REPORTS, does not judge: a via placed for a plane that has not
        been poured yet looks exactly like a mistake until the pour
        exists.

        Field names are measured across all five reads.
        """
        sections = {}
        verified = None
        for name, command in (("vias", "pcb.vias"), ("lines", "pcb.lines"),
                              ("pads", "pcb.pads"), ("pours", "pcb.pours"),
                              ("fills", "pcb.fills")):
            reply = _call(command, timeout=120.0)
            if not reply.get("ok"):
                return reply
            verified = reply.get("verified_live")
            sections[name] = [item for item in (reply.get(name) or [])
                              if isinstance(item, dict)]

        layers_by_net: dict[str, set] = {}
        multi_nets: set = set()

        def _note(net_value, layer_value) -> None:
            net = str(net_value or "").strip()
            if not net:
                return
            layer = str(layer_value or "").strip()
            if not layer:
                return
            if "MULTI" in layer.upper():
                multi_nets.add(net)
                return
            layers_by_net.setdefault(net, set()).add(layer)

        for line in sections["lines"]:
            _note(line.get("net"), line.get("layer"))
        for pad in sections["pads"]:
            _note(pad.get("net"), pad.get("layer"))
        for pour in sections["pours"]:
            _note(pour.get("net"), pour.get("layer"))
        for fill in sections["fills"]:
            _note(fill.get("net"), fill.get("layer"))

        findings = []
        unnetted = 0
        for via in sections["vias"]:
            net = str(via.get("net") or "").strip()
            if not net:
                # A via with no net is its own different finding, and
                # folding it in here would mislabel it.
                unnetted += 1
                continue
            if net in multi_nets:
                continue
            layers = layers_by_net.get(net, set())
            if len(layers) < 2:
                findings.append({
                    "primitive_id": via.get("primitiveId"),
                    "net": net,
                    "x": via.get("x"), "y": via.get("y"),
                    "copper_layers": sorted(layers),
                })

        return {
            "ok": True,
            "verified_live": verified,
            "vias_counted": len(sections["vias"]),
            "unnetted_vias": unnetted,
            # violation_count is the agreed name across every audit, so
            # one summariser can read them all; the original key stays
            # for callers that already use it (task #56).
            "violation_count": len(findings),
            "antenna_count": len(findings),
            "antennas": findings,
            "note": ("a via for a plane not yet poured looks identical "
                     "to a leftover; reported, not judged"),
        }

    @mcp.tool()
    async def easyeda_audit_decoupling_schematic() -> dict[str, Any]:
        """Integrated circuits without a decoupling capacitor.

        The check a schematic review exists for. An IC whose supply pin
        has no local capacitor draws its switching current through the
        whole rail, which shows up as a board that works on the bench
        and fails intermittently, or fails emissions.

        The sibling audit ``missing_decoupling`` asks the same question
        of the BOARD, through the engine the Altium backend uses, so
        the two agree across backends. This one reads the SCHEMATIC,
        which differs in two ways that matter: it can be run before a
        board exists, and it counts capacitors against supply PINS
        rather than parts, so an IC with four supply pins and one
        capacitor is reported rather than passed.

        WHAT IS CHECKED. For each IC, every supply net it touches, and
        whether any capacitor sits on that same net with its other end
        on ground. Values are reported so the split between bulk and
        high-frequency decoupling is visible: a rail with a single 22uF
        and nothing small is a different finding from a rail with
        nothing at all.

        WHAT IS NOT CHECKED. Proximity. A schematic cannot say whether
        the capacitor is near the pin, and on a board it is the loop
        area that matters. This finds the missing capacitor, not the
        badly placed one.

        Supply and ground nets are recognised by name, since the
        netlist reports pin numbers without pin functions. Nets that
        match neither convention are listed as unrecognised so a
        non-standard rail name is visible rather than silently ignored.
        """
        from ..audit import _component_class_from_designator

        rows, reply = _netlist_entries()
        if rows is None:
            return reply

        # net -> [(designator, prefix)]
        members: dict[str, list] = {}
        for designator, props, pins, unique_id in rows:
            kind = _component_class_from_designator(designator)
            for net in pins.values():
                name = str(net or "").strip()
                if name:
                    members.setdefault(name, []).append((designator, kind))

        values = {d: str(p.get("Value") or "").strip()
                  for d, p, _, _ in rows}

        def _caps_on(net: str) -> list:
            """Capacitors on this net that also reach ground."""
            found = []
            for designator, kind in members.get(net, []):
                if not designator.upper().startswith("C"):
                    continue
                own = next((pins for d, _, pins, _ in rows
                            if d == designator), {})
                if any(_is_ground(str(v or "")) for v in own.values()):
                    found.append(designator)
            return found

        # Per rail: which IC supply pins hang off it, and what
        # decoupling it carries. Counted per PIN rather than per part,
        # because a part with four supply pins wants four capacitors
        # and a rail-level presence check would call it satisfied by
        # the first one.
        rails: dict[str, dict] = {}
        checked = 0
        unrecognised: set = set()
        for designator, props, pins, unique_id in rows:
            if _component_class_from_designator(designator) != "ic":
                continue
            checked += 1
            supplies = [str(v or "").strip() for v in pins.values()
                        if _is_supply(str(v or ""))]
            if not supplies:
                unrecognised.add(designator)
            for rail in supplies:
                entry = rails.setdefault(
                    rail, {"rail": rail, "supply_pins": 0, "ics": set()})
                entry["supply_pins"] += 1
                entry["ics"].add(designator)

        findings = []
        rail_report = []
        for rail in sorted(rails):
            entry = rails[rail]
            caps = _caps_on(rail)
            sizes = [values.get(c, "") for c in caps]
            local = [c for c, s in zip(caps, sizes, strict=True) if _looks_small(s)]
            bulk = [c for c in caps if c not in local]
            row = {
                "rail": rail,
                "ic_supply_pins": entry["supply_pins"],
                "ics": sorted(entry["ics"]),
                "decoupling_capacitors": local,
                "bulk_capacitors": bulk,
                "values": sizes,
            }
            rail_report.append(row)

            if not caps:
                findings.append({
                    "rail": rail,
                    "severity": "error",
                    "ics": sorted(entry["ics"]),
                    "problem": (
                        f"{entry['supply_pins']} IC supply pins on this "
                        f"rail and no capacitor anywhere on it"),
                })
            elif not local:
                findings.append({
                    "rail": rail,
                    "severity": "warning",
                    "ics": sorted(entry["ics"]),
                    "bulk_capacitors": bulk,
                    "values": sizes,
                    "problem": (
                        "only bulk capacitance on this rail; nothing at "
                        "or below 1uF to carry the switching edges"),
                    "qualifier": (
                        "a convention rather than a datasheet breach. "
                        "Some parts specify input capacitance as a total "
                        "effective value and are satisfied by the bulk "
                        "capacitor alone, so confirm against the part "
                        "before acting on this"),
                })
            elif len(local) < entry["supply_pins"]:
                findings.append({
                    "rail": rail,
                    "severity": "warning",
                    "ics": sorted(entry["ics"]),
                    "decoupling_capacitors": local,
                    "problem": (
                        f"{len(local)} decoupling capacitors for "
                        f"{entry['supply_pins']} IC supply pins; the "
                        f"convention is one per pin"),
                })

        result = {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "ics_checked": checked,
            "examined": checked,
            "rails": rail_report,
            "supply_rails": sorted(rails),
            "violation_count": len(findings),
            "finding_count": len(findings),
            "findings": findings,
            "note": ("proximity is not checked: a schematic cannot say "
                     "whether the capacitor is near the pin, and on a "
                     "board it is the loop area that decides"),
        }
        if unrecognised:
            result["ics_with_no_recognised_supply"] = sorted(unrecognised)
            result["scope_warning"] = (
                f"{len(unrecognised)} ICs touch no net whose name looks "
                f"like a supply, so their decoupling was NOT checked. "
                f"A rail named outside the usual conventions reads this "
                f"way")
        result.update(_schematic_scope())
        return result

    @mcp.tool()
    async def easyeda_audit_open_drain_pullups(
            bus_speed_khz: int = 100,
            bus_capacitance_pf: "float | None" = None) -> dict[str, Any]:
        """Open-drain buses with a missing or badly sized pull-up.

        An I2C or SMBus line is driven low and released, never driven
        high. Without a resistor to the rail it stays low, the bus
        never idles, and nothing on it answers. That part is not a
        margin question: the bus does not work.

        The SIZE is arithmetic rather than opinion. UM10204 section 7.1
        derives the rise between the 0.3 and 0.7 thresholds as 0.8473
        RC, so the rise time ceiling in Table 10 fixes a maximum
        resistance: Rp(max) = tr / (0.8473 Cb). Too large and the line
        cannot return high inside the bit period; too small and the
        driver cannot pull it down, since the same section sets
        Rp(min) from the 3mA sink current the specification requires.

        Bus capacitance is the one term a schematic cannot supply: it
        is wire, pins and connectors, and it belongs to the board. So
        rather than assume a figure and report a confident verdict,
        this reports the CROSSOVER capacitance at which each fitted
        resistor stops meeting the rise time, which is a number the
        layout can be checked against. Pass bus_capacitance_pf to get
        a straight verdict once that figure is known.

        The default speed is 100kHz because it is the most forgiving,
        so anything reported at the default is a finding at every
        speed. Set bus_speed_khz to the real bus rate to tighten it.
        """
        try:
            speed = int(bus_speed_khz)
        except (TypeError, ValueError):
            speed = -1
        if speed not in _I2C_RISE_NS:
            return {"ok": False, "reason": (
                f"bus_speed_khz must be one of "
                f"{sorted(_I2C_RISE_NS)}, got {bus_speed_khz!r}")}
        stated_cb = None
        if bus_capacitance_pf is not None:
            try:
                stated_cb = float(bus_capacitance_pf)
            except (TypeError, ValueError):
                return {"ok": False, "reason": (
                    f"bus_capacitance_pf must be a number, "
                    f"got {bus_capacitance_pf!r}")}
            if stated_cb <= 0:
                return {"ok": False,
                        "reason": "bus_capacitance_pf must be above zero"}

        rise_ns = _I2C_RISE_NS[speed]
        cb_ceiling = _I2C_CB_MAX_PF[speed]

        rows, reply = _netlist_entries()
        if rows is None:
            return reply

        by_designator = {d: (p, pins) for d, p, pins, _ in rows}

        buses = []
        findings = []
        for designator, props, pins, unique_id in rows:
            for net in pins.values():
                name = str(net or "").strip()
                base = _base_net(name).upper()
                if not name:
                    continue
                if not any(base == s or base.endswith("_" + s)
                           or base.startswith(s + "_")
                           for s in _OPEN_DRAIN_SIGNALS):
                    continue
                if name not in [b["net"] for b in buses]:
                    buses.append({"net": name, "signal": base})

        for bus in buses:
            net = bus["net"]
            pullups = []
            for designator, (props, pins) in by_designator.items():
                if not designator.upper().startswith("R"):
                    continue
                if net not in [str(v or "").strip() for v in pins.values()]:
                    continue
                # The other end has to reach a supply. A resistor in
                # series with the bus touches it too, and calling that
                # a pull-up would report the bus as fine.
                if any(_is_supply(str(v or "")) for v in pins.values()):
                    pullups.append({
                        "designator": designator,
                        "value": str(props.get("Value") or "").strip(),
                        "rail": next(
                            (str(v).strip() for v in pins.values()
                             if _is_supply(str(v or ""))), ""),
                    })
            bus["pullups"] = pullups
            if not pullups:
                findings.append({
                    "net": net,
                    "signal": bus["signal"],
                    "severity": "error",
                    "problem": ("an open drain net with no resistor to a "
                                "supply; the line cannot return high"),
                })
                continue

            for pullup in pullups:
                ohms = _resistance_ohms(pullup["value"])
                if ohms is None or ohms <= 0:
                    pullup["unreadable_value"] = True
                    continue
                pullup["ohms"] = ohms
                # The capacitance at which this resistor exactly meets
                # the rise time. Above it the line is too slow. This is
                # the useful number when the real bus capacitance is
                # not yet known, because it is what the layout has to
                # come in under.
                crossover_pf = (rise_ns * 1e-9) / (
                    _I2C_RC_FACTOR * ohms) * 1e12
                pullup["crossover_capacitance_pf"] = round(crossover_pf, 1)
                pullup["rp_max_at_spec_ceiling_ohms"] = round(
                    (rise_ns * 1e-9)
                    / (_I2C_RC_FACTOR * cb_ceiling * 1e-12))

                if stated_cb is not None:
                    rp_max = (rise_ns * 1e-9) / (
                        _I2C_RC_FACTOR * stated_cb * 1e-12)
                    pullup["rp_max_ohms"] = round(rp_max)
                    if ohms > rp_max:
                        findings.append({
                            "net": net,
                            "designator": pullup["designator"],
                            "value": pullup["value"],
                            "severity": "error",
                            "bus_speed_khz": speed,
                            "bus_capacitance_pf": stated_cb,
                            "rp_max_ohms": round(rp_max),
                            "problem": (
                                f"{pullup['value']} exceeds the "
                                f"{round(rp_max)} ohm ceiling for a "
                                f"{rise_ns:.0f}ns rise into {stated_cb}pF, "
                                f"so the line cannot return high in time"),
                            "reference": ("UM10204 section 7.1 equation 1 "
                                          "and Table 10"),
                        })
                elif crossover_pf < cb_ceiling:
                    findings.append({
                        "net": net,
                        "designator": pullup["designator"],
                        "value": pullup["value"],
                        "severity": "warning",
                        "bus_speed_khz": speed,
                        "crossover_capacitance_pf": round(crossover_pf, 1),
                        "problem": (
                            f"{pullup['value']} meets the {rise_ns:.0f}ns "
                            f"rise time only while bus capacitance stays "
                            f"under {round(crossover_pf)}pF. The "
                            f"specification allows up to "
                            f"{cb_ceiling:.0f}pF, so this depends on the "
                            f"layout rather than being safe by design"),
                        "reference": ("UM10204 section 7.1 equation 1 and "
                                      "Table 10"),
                    })

                # The floor is set by the sink current the bus driver
                # must be able to swallow, 3mA up to Fast mode and 20mA
                # for Fast mode Plus, against a 0.4V output low.
                rail_volts = _rail_volts(pullup.get("rail", ""))
                if rail_volts is not None:
                    sink = 0.020 if speed >= 1000 else 0.003
                    rp_min = (rail_volts - 0.4) / sink
                    pullup["rp_min_ohms"] = round(rp_min)
                    if ohms < rp_min:
                        findings.append({
                            "net": net,
                            "designator": pullup["designator"],
                            "value": pullup["value"],
                            "severity": "error",
                            "rp_min_ohms": round(rp_min),
                            "problem": (
                                f"{pullup['value']} draws more than the "
                                f"{sink * 1000:.0f}mA a bus driver is "
                                f"required to sink from a "
                                f"{rail_volts}V rail"),
                            "reference": ("UM10204 section 7.1 "
                                          "equation 2"),
                        })

        return {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "bus_speed_khz": speed,
            "rise_time_ns": rise_ns,
            "bus_capacitance_pf": stated_cb,
            "buses_found": buses,
            "bus_count": len(buses),
            "examined": len(buses),
            "violation_count": len(findings),
            "finding_count": len(findings),
            "findings": findings,
            "note": ("buses are recognised by net name, so one named "
                     "outside the convention is not seen at all. Sizing "
                     "follows UM10204 section 7.1"),
            **_schematic_scope(),
        }

    @mcp.tool()
    async def easyeda_audit_capacitor_voltage_margin(
            minimum_ratio: float = 2.0) -> dict[str, Any]:
        """Capacitors rated too close to the rail they sit on.

        A ceramic capacitor loses capacitance under DC bias, and an
        X5R or X7R part run near its rating can be down to a fraction
        of its marked value. The part meets its specification and the
        circuit still misbehaves, which is why this is worth checking
        on the schematic rather than discovering on the bench.

        The default asks for twice the rail voltage. That is the
        common working rule for ceramics rather than a figure from any
        one datasheet, so it is a parameter: a tantalum or an
        electrolytic is usually derated harder, a film part less.

        WHAT IS NOT CHECKED. The actual capacitance under bias, which
        needs the manufacturer's bias curve and cannot be derived from
        a description. This flags the parts whose curve is worth
        reading, and does not pretend to have read it.

        Rails are only judged when their NAME states a voltage. A rail
        called +VBAT or +VSYS has a voltage set by the design, and
        inventing one would produce a confident wrong verdict, so those
        are reported as unknown instead.
        """
        try:
            ratio = float(minimum_ratio)
        except (TypeError, ValueError):
            return {"ok": False,
                    "reason": f"minimum_ratio must be a number, "
                              f"got {minimum_ratio!r}"}
        if ratio <= 0:
            return {"ok": False,
                    "reason": "minimum_ratio must be greater than zero"}

        rows, reply = _netlist_entries()
        if rows is None:
            return reply

        findings = []
        checked = 0
        unknown_rail = []
        unknown_rating = []
        for designator, props, pins, unique_id in rows:
            if not designator.upper().startswith("C"):
                continue
            rails = [str(v or "").strip() for v in pins.values()
                     if _is_supply(str(v or ""))]
            if not rails:
                continue
            rated = _rated_volts(props.get("Description"))
            if rated is None:
                unknown_rating.append(designator)
                continue
            for rail in rails:
                volts = _rail_volts(rail)
                if volts is None:
                    unknown_rail.append({"designator": designator,
                                         "rail": rail, "rated_volts": rated})
                    continue
                checked += 1
                if rated < volts * ratio:
                    findings.append({
                        "designator": designator,
                        "value": str(props.get("Value") or "").strip(),
                        "rail": rail,
                        "rail_volts": volts,
                        "rated_volts": rated,
                        "ratio": round(rated / volts, 2),
                        "severity": "error" if rated <= volts else "warning",
                        "problem": (
                            f"rated {rated}V on a {volts}V rail, a margin "
                            f"of {round(rated / volts, 2)}x against the "
                            f"{ratio}x asked for"),
                    })

        result = {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "minimum_ratio": ratio,
            "capacitor_rails_checked": checked,
            "examined": checked,
            "violation_count": len(findings),
            "finding_count": len(findings),
            "findings": findings,
            "note": ("capacitance under DC bias is not computed: that "
                     "needs the manufacturer's bias curve. This flags "
                     "the parts whose curve is worth reading"),
        }
        if unknown_rail:
            result["rails_with_no_stated_voltage"] = unknown_rail
            result["scope_warning"] = (
                f"{len(unknown_rail)} capacitor rails were NOT judged "
                f"because the rail name states no voltage")
        if unknown_rating:
            result["capacitors_with_no_stated_rating"] = sorted(
                set(unknown_rating))
        result.update(_schematic_scope())
        return result

    @mcp.tool()
    async def easyeda_audit_crystal_load_caps() -> dict[str, Any]:
        """Crystals whose load capacitors are missing or mismatched.

        A crystal oscillates against the capacitance the circuit
        presents to it. Get that wrong and the part still works, which
        is what makes it worth checking on the schematic: the oscillator
        starts, the frequency is off, and it shows up as a serial link
        that fails only against certain peers or a clock that drifts
        with temperature.

        WHAT IS CHECKED. Each crystal pin reaches a capacitor to ground,
        and the two capacitors carry the SAME value. An unbalanced pair
        pulls the crystal off frequency and is the commoner mistake,
        because both capacitors are present so nothing looks wrong.

        WHAT IS NOT CHECKED. Whether the value is RIGHT. That needs the
        crystal's specified load capacitance from its datasheet and an
        estimate of stray capacitance, neither of which is in the
        schematic. The arithmetic is CL = (C1 C2)/(C1 + C2) + Cstray, so
        the numbers here are reported for that calculation rather than
        judged against a guess.

        A two pin crystal is assumed. A three or four pin oscillator has
        a supply and an output instead of a second load pin, and is
        reported as skipped rather than judged by a rule that does not
        apply to it.
        """
        rows, reply = _netlist_entries()
        if rows is None:
            return reply

        by_net: dict[str, list] = {}
        for designator, props, pins, unique_id in rows:
            for number, net in pins.items():
                name = str(net or "").strip()
                if name:
                    by_net.setdefault(name, []).append((designator, number))

        values = {d: str(p.get("Value") or "").strip()
                  for d, p, _, _ in rows}
        pin_map = {d: pins for d, _, pins, _ in rows}

        findings = []
        crystals = []
        skipped = []
        for designator, props, pins, unique_id in rows:
            letters = "".join(c for c in designator if c.isalpha()).upper()
            if letters not in ("Y", "X", "XTAL"):
                continue
            signal_pins = [(n, str(v or "").strip())
                           for n, v in pins.items()
                           if str(v or "").strip()
                           and not _is_ground(str(v or ""))
                           and not _is_supply(str(v or ""))]
            if len(signal_pins) != 2:
                skipped.append({
                    "designator": designator,
                    "pin_count": len(pins),
                    "reason": ("not a two pin crystal, so the load capacitor "
                               "rule does not apply"),
                })
                continue

            caps = []
            for number, net in signal_pins:
                found = None
                for other, other_pin in by_net.get(net, []):
                    if other == designator:
                        continue
                    if not other.upper().startswith("C"):
                        continue
                    own = pin_map.get(other) or {}
                    if any(_is_ground(str(v or "")) for v in own.values()):
                        found = other
                        break
                caps.append({"pin": number, "net": net, "capacitor": found,
                             "value": values.get(found or "", "")})

            crystals.append({"designator": designator,
                             "device": str(props.get("DeviceName")
                                           or props.get("Device") or ""),
                             "load_capacitors": caps})

            missing = [c["pin"] for c in caps if not c["capacitor"]]
            if missing:
                findings.append({
                    "designator": designator,
                    "severity": "error",
                    "pins_without_a_load_capacitor": missing,
                    "problem": ("a crystal pin with no capacitor to ground; "
                                "the oscillator may not start, and if it "
                                "does the frequency is not the marked one"),
                })
                continue

            sizes = {c["value"] for c in caps}
            if len(sizes) > 1:
                findings.append({
                    "designator": designator,
                    "severity": "error",
                    "capacitors": [c["capacitor"] for c in caps],
                    "values": [c["value"] for c in caps],
                    "problem": ("the two load capacitors differ; an "
                                "unbalanced pair pulls the crystal off "
                                "frequency while looking correct, because "
                                "both parts are present"),
                })

        result = {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "examined": len(crystals),
            "crystals": crystals,
            "violation_count": len(findings),
            "finding_count": len(findings),
            "findings": findings,
            "note": ("the VALUE is reported, not judged: the right one "
                     "needs the crystal's specified load capacitance and "
                     "an estimate of stray, via CL = (C1 C2)/(C1 + C2) "
                     "+ Cstray"),
        }
        if skipped:
            result["skipped"] = skipped
        result.update(_schematic_scope())
        return result

    @mcp.tool()
    async def easyeda_audit_power_port_orientation() -> dict[str, Any]:
        """Power and ground glyphs pointing the wrong way.

        A ground symbol drawn upside down, or a rail flag turned
        sideways, is invariably an editing accident. It matters beyond
        tidiness: a VCC glyph pointing down reads as a ground at a
        glance, and one wrong-looking symbol holds the eye long enough
        to hide a real wiring fault underneath it.

        REPORTED AS INCONSISTENCY, NOT AGAINST A FIXED CONVENTION, and
        the difference is deliberate. The Altium check asserts absolute
        angles because Altium's power symbols carry a style
        (``ePowerBar``, ``ePowerGndPower``) that says which way each is
        meant to face. EasyEDA has no such style: a net flag is a net
        flag, and which rotation value points down has never been
        measured here. Asserting one would be a guess, and a guess in an
        audit produces confident findings about nothing.

        So this compares each glyph against the OTHERS OF ITS OWN KIND
        on the same sheet. Grounds are judged against grounds and rails
        against rails, because the two point opposite ways by
        convention. Where a group agrees except for one or two, those
        are reported. Where a group is evenly split, nothing is
        reported and the split is stated: with no majority there is no
        evidence of which way is right.

        Mirroring is reported alongside rotation, since a mirrored
        glyph can read wrongly at the same angle.

        Returns:
            Dict with ``checked``, ``violations``, ``items`` (each with
            ``net``, ``kind``, ``rotation``, ``mirror``, ``expected``
            and ``x``/``y``), and ``groups`` describing what each kind
            agreed on.
        """
        reply = _call("sch.components", timeout=60.0)
        if not reply.get("ok"):
            return reply
        parts = reply.get("components") or []

        # netflag and netport are the two glyph kinds that carry a net
        # and face a direction; part, sheet, block_symbol and
        # short_symbol are the rest of ESCH_PrimitiveComponentType.
        glyphs = [c for c in parts
                  if str(c.get("componentType", "")).lower()
                  in ("netflag", "netport")]
        if not glyphs:
            return {"ok": True, "checked": 0, "violations": 0,
                    "items": [], "groups": {},
                    "note": ("no net flags or ports on this sheet, so "
                             "there is nothing to compare")}

        buckets: dict[str, list] = {}
        for g in glyphs:
            net = str(g.get("net") or "")
            kind = "ground" if _is_ground_net(net) else "rail"
            buckets.setdefault(kind, []).append(g)

        items, groups = [], {}
        for kind, members in sorted(buckets.items()):
            poses: dict[tuple, int] = {}
            for g in members:
                key = (g.get("rotation"), bool(g.get("mirror")))
                poses[key] = poses.get(key, 0) + 1
            ranked = sorted(poses.items(), key=lambda kv: -kv[1])
            top, top_count = ranked[0]
            # A majority is required, not merely a plurality. Two
            # against two says nothing about which pair is wrong, and
            # reporting either would be inventing a convention.
            majority = top_count > len(members) / 2
            groups[kind] = {
                "count": len(members),
                "orientations": {f"rotation={k[0]},mirror={k[1]}": n
                                 for k, n in ranked},
                "agreed": (f"rotation={top[0]},mirror={top[1]}"
                           if majority else None),
            }
            if not majority:
                continue
            for g in members:
                key = (g.get("rotation"), bool(g.get("mirror")))
                if key == top:
                    continue
                items.append({
                    "net": str(g.get("net") or ""),
                    "kind": kind,
                    "rotation": g.get("rotation"),
                    "mirror": bool(g.get("mirror")),
                    "expected": f"rotation={top[0]},mirror={top[1]}",
                    "x": g.get("x"), "y": g.get("y"),
                })

        undecided = [k for k, v in groups.items() if v["agreed"] is None]
        out = {
            "ok": True,
            "checked": len(glyphs),
            "violations": len(items),
            "items": items,
            "groups": groups,
        }
        if undecided:
            out["note"] = (
                f"no majority orientation among the {', '.join(undecided)} "
                f"glyphs, so none were judged: an even split is not "
                f"evidence that either side is wrong")
        return out

    @mcp.tool()
    async def easyeda_audit_placeholder_values_schematic() -> dict[str, Any]:
        """Parts still carrying a placeholder instead of a real value.

        Two kinds, and the first is the one that hides.

        An UNRESOLVED FORMULA is a field left as "=Partnumber" or
        "=HelpURL", where the parameter it points at was never
        supplied. The editor shows the formula rather than an error, so
        it reads as filled in, and it survives all the way into a BOM
        as a part number nobody can order.

        A PLACEHOLDER WORD is TBD, TODO or similar, left during design
        and never revisited.

        A blank Value is reported only for parts whose value is their
        identity, which is resistors, capacitors, inductors and beads.
        A connector or a test point has no value and never will, so
        reporting those would bury the ones that matter.

        The sibling ``placeholder_values`` asks this of the BOARD. This
        reads the schematic, where the parameter is actually set and
        where the fix belongs.
        """
        rows, reply = _netlist_entries()
        if rows is None:
            return reply

        fields = ("Value", "DeviceName", "Partnumber", "PartNumber",
                  "Manufacturer", "Footprint", "Description", "Datasheet")

        # Fields where a library template routinely leaves a formula on
        # EVERY part. Counted rather than itemised: a real board came
        # back with 111 identical ComponentLink1URL findings, which
        # buried the one part that had a genuinely unresolved value.
        # The datasheet link is already judged by missing_datasheets,
        # which requires the slot to hold a real URL.
        bulk_fields = ("ComponentLink1URL", "PP Comment")
        bulk: dict[str, int] = {}

        findings = []
        checked = 0
        for designator, props, pins, unique_id in rows:
            checked += 1
            for field in bulk_fields:
                if str(props.get(field) or "").strip().startswith("="):
                    bulk[field] = bulk.get(field, 0) + 1
            problems = []
            for field in fields:
                if field not in props:
                    continue
                text = str(props.get(field) or "").strip()
                if text.startswith("="):
                    problems.append({
                        "field": field,
                        "value": text,
                        "kind": "unresolved formula",
                    })
                elif text.upper() in _PLACEHOLDER_WORDS:
                    problems.append({
                        "field": field,
                        "value": text,
                        "kind": "placeholder text",
                    })
            letters = "".join(c for c in designator if c.isalpha()).upper()
            if (letters in _VALUE_BEARING
                    and not str(props.get("Value") or "").strip()):
                problems.append({
                    "field": "Value",
                    "value": "",
                    "kind": "blank on a part whose value is its identity",
                })
            if problems:
                findings.append({
                    "designator": designator or "(unnamed)",
                    "device": str(props.get("DeviceName")
                                  or props.get("Device") or ""),
                    "severity": "error",
                    "problems": problems,
                })

        findings.sort(key=lambda f: f["designator"])
        result = {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "examined": checked,
            "fields_examined": list(fields),
            "violation_count": len(findings),
            "finding_count": len(findings),
            "findings": findings,
            "note": ("a formula shows in the editor as text rather than "
                     "an error, so it reads as filled in and reaches the "
                     "BOM as a part number nobody can order"),
        }
        if bulk:
            result["formula_fields_counted_not_itemised"] = bulk
            result["scope_note_fields"] = (
                "these fields carry a template formula on most parts, so "
                "they are counted rather than listed one by one. "
                "ComponentLink1URL is judged properly by the "
                "missing_datasheets audit, which requires a real URL")
        result.update(_schematic_scope())
        return result

    @mcp.tool()
    async def easyeda_audit_duplicate_designators() -> dict[str, Any]:
        """Two parts sharing one designator.

        An unambiguous error rather than a judgement call. The netlist
        keys parts by a unique id, so two entries can carry the same
        Designator, and everything downstream then treats them as one
        part: the BOM orders a single item, the board expects a single
        footprint, and the pins of the two merge into a connectivity
        picture that matches neither.

        Usually a copied block whose designators were never renumbered,
        which easyeda_increment_designators exists to fix.
        """
        rows, reply = _netlist_entries()
        if rows is None:
            return reply

        seen: dict[str, list] = {}
        unnamed = 0
        for designator, props, pins, unique_id in rows:
            if not designator:
                unnamed += 1
                continue
            seen.setdefault(designator, []).append({
                "unique_id": unique_id,
                "device": str(props.get("DeviceName")
                              or props.get("Device") or ""),
                "pin_count": len(pins),
            })

        findings = [{"designator": d, "count": len(items), "parts": items}
                    for d, items in sorted(seen.items()) if len(items) > 1]
        return {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "components_checked": len(rows) - unnamed,
            "parts_without_a_designator": unnamed,
            "violation_count": len(findings),
            "finding_count": len(findings),
            "findings": findings,
        }

    @mcp.tool()
    async def easyeda_audit_single_pin_nets_schematic() -> dict[str, Any]:
        """Nets that reach exactly one pin.

        A net with one pin connects nothing. It is usually a wire that
        stops short of its target, a label that never met a second
        wire, or a signal left over after an edit.

        A block opened on its own is the honest exception: signals
        crossing its boundary genuinely have one pin inside it, so this
        is worth running on the top schematic, where the netlist is
        flattened. The scope note in the reply says which case applies.
        """
        rows, reply = _netlist_entries()
        if rows is None:
            return reply

        members: dict[str, list] = {}
        for designator, props, pins, unique_id in rows:
            for number, net in pins.items():
                name = str(net or "").strip()
                if name:
                    members.setdefault(name, []).append(
                        f"{designator or '?'}.{number}")

        findings = [{"net": name, "pins": pins_on}
                    for name, pins_on in sorted(members.items())
                    if len(pins_on) < 2]
        result = {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "nets_checked": len(members),
            "violation_count": len(findings),
            "finding_count": len(findings),
            "findings": findings,
            "note": ("a block opened on its own reports its boundary "
                     "signals here; run this on the top schematic"),
        }
        result.update(_schematic_scope())
        return result

    @mcp.tool()
    async def easyeda_audit_unconnected_schematic_pins(
        ignore_prefixes: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Schematic pins that sit on no net.

        The schematic counterpart of the board's unconnected-pad check,
        and until now there was none: every audit here reads the PCB,
        so a schematic review ran three checks out of twenty-four and
        none of them looked at connectivity.

        Built on the netlist, because that is the only schematic read
        that returns pins at all. Measured: the per-pin and
        per-component APIs all fail on a live schematic, while the
        netlist carries pin number to net name for every part.

        GROUPED BY PART, which is what a reviewer acts on: an IC with
        four floating pins is one thing to look at, not four.

        REPORTS, does not judge. A deliberately unused pin, a no-connect
        and a forgotten wire look identical here, and nothing in the
        netlist distinguishes them.

        Args:
            ignore_prefixes: designator prefixes to skip, e.g.
                ["TP", "H"] for test points and mounting holes.
        """
        reply = _call("sch.netlist", timeout=60.0)
        if not reply.get("ok"):
            return reply

        raw = reply.get("netlist")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError) as exc:
                return {"ok": False,
                        "reason": f"the netlist did not parse: {exc}"}
        if not isinstance(raw, dict) or not raw:
            return {"ok": False, "reason": (
                "the netlist is empty, so nothing was checked. That is "
                "not the same as a schematic with no loose pins")}

        skip = tuple(str(x).strip() for x in (ignore_prefixes or [])
                     if str(x).strip())
        findings = []
        examined = 0
        skipped = 0
        pins_seen = 0
        for entry in raw.values():
            if not isinstance(entry, dict):
                continue
            table = entry.get("pins")
            if not isinstance(table, dict):
                continue
            props = entry.get("props") if isinstance(entry.get("props"),
                                                     dict) else {}
            designator = str(props.get("Designator") or "").strip()
            if skip and designator.startswith(skip):
                skipped += 1
                continue
            examined += 1
            pins_seen += len(table)
            loose = sorted(str(number) for number, net in table.items()
                           if not str(net or "").strip())
            if loose:
                findings.append({
                    "designator": designator or "(unnamed)",
                    # DeviceName first: Device carries the library's
                    # internal id, so reading it first put a 32 digit
                    # uuid where the part name belongs and made the
                    # finding unreadable.
                    "device": str(props.get("DeviceName")
                                  or props.get("Device") or ""),
                    "unconnected_count": len(loose),
                    "pins": loose,
                    "pin_count": len(table),
                })

        findings.sort(key=lambda f: -f["unconnected_count"])
        result = {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "components_checked": examined,
            "components_skipped": skipped,
            "pins_checked": pins_seen,
            "violation_count": len(findings),
            "finding_count": len(findings),
            # BOTH UNITS, because the headline counts COMPONENTS and
            # everything around it counts pins. Four violations beside
            # 332 pins checked reads as four loose pins; the design had
            # thirteen, across four parts. Reporting one number without
            # the other made the audit look like it disagreed with
            # easyeda_get_schematic_pins when the two agreed exactly.
            "unconnected_pin_count": sum(
                f["unconnected_count"] for f in findings),
            "counts_note": ("violation_count counts COMPONENTS holding at "
                            "least one loose pin; unconnected_pin_count "
                            "counts the pins themselves"),
            "findings": findings,
            "note": ("a loose pin is a place to look, not a verdict: a "
                     "deliberate no-connect looks the same here"),
        }
        result.update(_schematic_scope())
        return result

    @mcp.tool()
    async def easyeda_audit_unlocked_components() -> dict[str, Any]:
        """Placed components that are not locked against being moved.

        An unlocked part is one stray click and drag away from moving,
        and nothing warns you. The gerbers still look plausible, so this
        is a class of error found at assembly rather than at review:
        connectors that no longer line up with the enclosure, a mounting
        hole that has drifted, an antenna keepout no longer where the
        layout was tuned for.

        REPORTS, does not judge. Most parts are unlocked for most of a
        layout and that is normal work in progress. What makes this
        worth running is the LAST pass before release, and the parts
        whose position was chosen for a mechanical reason rather than an
        electrical one, which is why the count matters less than which
        designators appear.

        ONE read, the same pcb.components every other placement audit
        makes, so adding it to a review costs nothing extra.

        Field provenance: ``primitiveLock`` was measured on a live
        111-component board and is recorded field for
        field in the snapshot fixture. A component that does not report
        it is counted unreadable rather than assumed locked: assuming
        would turn a missing field into a clean bill of health, which is
        the failure this project keeps finding.
        """
        reply = _call("pcb.components", timeout=60.0)
        if not reply.get("ok"):
            return reply

        findings = []
        examined = 0
        unreadable = 0
        for item in reply.get("components") or []:
            if not isinstance(item, dict):
                continue
            locked = item.get("primitiveLock")
            if not isinstance(locked, bool):
                # Neither locked nor unlocked: not examined.
                unreadable += 1
                continue
            examined += 1
            if locked:
                continue
            designator = ""
            for key in ("designator", "name"):
                found = item.get(key)
                if isinstance(found, str) and found.strip():
                    designator = found.strip()
                    break
            findings.append({
                "designator": designator or "(unnamed)",
                "primitive_id": item.get("primitiveId"),
                "layer": item.get("layer"),
                "x": item.get("x"),
                "y": item.get("y"),
            })

        findings.sort(key=lambda f: f["designator"])
        result = {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "components_checked": examined,
            "components_without_lock_state": unreadable,
            "violation_count": len(findings),
            "finding_count": len(findings),
            "findings": findings,
            "note": ("unlocked is normal during layout: this is a "
                     "release check, and which parts appear matters "
                     "more than how many"),
        }
        if unreadable and not examined:
            # Every component withheld the field. Zero findings here
            # means nothing was looked at, and saying "ok" without
            # saying that is the false-clean shape exactly.
            result["scope_warning"] = (
                f"none of the {unreadable} components reported a lock "
                f"state, so no component was actually checked")
        return result

    @mcp.tool()
    async def easyeda_audit_off_angle_components(
        tolerance_degrees: float = 0.5,
    ) -> dict[str, Any]:
        """Components rotated off the 90-degree grid.

        A part at 47 degrees is almost always a drag that slipped, and
        it is invisible in a table of coordinates: the position is
        fine, the courtyard barely moves, and the first person to
        notice is the pick-and-place operator.

        REPORTS, does not judge: RF layouts rotate parts deliberately,
        and nothing readable here tells a tuned 45-degree feed from a
        slip. The tolerance forgives float dust from imports.

        Field is measured: every component carries
        ``rotation``. One missing it is counted unreadable rather than
        passed as aligned.

        Args:
            tolerance_degrees: how far off a right angle still counts
                as on it. Half a degree forgives conversion noise
                without forgiving a slip.
        """
        if not 0 <= tolerance_degrees < 45:
            return {"ok": False, "reason": (
                "tolerance_degrees must be at least 0 and below 45")}

        reply = _call("pcb.components", timeout=60.0)
        if not reply.get("ok"):
            return reply

        findings = []
        unreadable = 0
        counted = 0
        for item in reply.get("components") or []:
            if not isinstance(item, dict):
                continue
            counted += 1
            rotation = item.get("rotation")
            if not isinstance(rotation, (int, float)):
                unreadable += 1
                continue
            nearest = round(float(rotation) / 90.0) * 90.0
            off_by = abs(float(rotation) - nearest)
            if off_by > tolerance_degrees:
                designator = ""
                for key in ("designator", "name"):
                    found = item.get(key)
                    if isinstance(found, str) and found.strip():
                        designator = found.strip()
                        break
                findings.append({
                    "designator": designator or "(unnamed)",
                    "primitive_id": item.get("primitiveId"),
                    "rotation": float(rotation),
                    "nearest_right_angle": nearest % 360,
                    "off_by": round(off_by, 3),
                })

        findings.sort(key=lambda f: -f["off_by"])
        return {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "components_counted": counted,
            "unreadable": unreadable,
            "tolerance_degrees": tolerance_degrees,
            "violation_count": len(findings),
            "finding_count": len(findings),
            "findings": findings,
            "note": ("RF parts rotate on purpose; a finding is a place "
                     "to look, not a fault"),
        }

    @mcp.tool()
    async def easyeda_audit_footprint_vs_datasheet(
        spec_json: Any,
    ) -> dict[str, Any]:
        """Audit the OPEN footprint against the manufacturer's land pattern.

        The counterpart to ``lib_audit_footprint_vs_datasheet``. Every
        board-side audit on this backend checks the design; this is the
        one that checks the LIBRARY, and it catches the defect none of
        the others can see: a land pattern that does not match the part
        it is named after. A board can be perfectly routed onto a
        footprint that will not solder.

        Open the footprint first with ``easyeda_open_footprint``; the
        pads are read from the document in front of you.

        DATASHEET DISCIPLINE: the spec must be transcribed from the
        manufacturer datasheet fetched in this conversation, and
        ``spec.source`` must cite it (url + figure/page + part number).
        Distributor drawings, symbol metadata and memory of a package
        are not acceptable sources, and there are no built-in package
        tables here on purpose.

        The comparison itself is the SAME code the Altium side uses, so
        the two backends cannot drift into disagreeing about whether a
        given footprint matches a given datasheet. Only the reading and
        the units differ: EasyEDA reports PCB geometry in mils and the
        land-pattern spec is in mm, so the pads are converted here.

        Args:
            spec_json: the land-pattern spec, as an object or its JSON
                text. Same schema as the Altium tool: ``source``
                (required), plus explicit ``pads`` or a ``dual_row`` /
                ``quad`` generator. Spans are pad centre to pad centre
                (C), never the outer extent Z or a package lead span.

        Whatever the spec says, overlapping copper between pads of
        different names is an error and a gap under 0.1 mm a warning
        (``pad_clearance``), so a footprint matching a misread spec still
        fails.

        Returns:
            ``{ok, rotation_applied_deg, findings: [...]}``; ok is true
            only when nothing error-severity was found.
        """
        import json as _json

        from eda_agent.design.footprint_audit import (
            LandPatternSpec,
            audit_footprint_against_spec,
        )

        if isinstance(spec_json, str):
            try:
                spec_json = _json.loads(spec_json)
            except _json.JSONDecodeError as exc:
                return {"ok": False, "reason": (
                    f"spec_json is not valid JSON ({exc}); pass the "
                    f"land-pattern spec object or its JSON text")}
        try:
            spec = LandPatternSpec.model_validate(spec_json)
        except Exception as exc:                       # noqa: BLE001
            return {"ok": False, "reason": (
                f"spec_json does not match the land-pattern spec "
                f"schema: {exc}")}

        reply = _call("pcb.pads")
        if not reply.get("ok"):
            return reply

        raw = reply.get("pads")
        if not isinstance(raw, list) or not raw:
            return {"ok": False, "reason": (
                "the open document reports no pads. Open the footprint "
                "with easyeda_open_footprint first; auditing an empty "
                "read would report every datasheet pad as missing, "
                "which says nothing about the footprint")}

        # Measured shape: pads carry `padNumber`, and `pad` is a list
        # like ["RECT", w, h, r] rather than separate width and height
        # fields. Reading `width`/`height` off a pad returns nothing and
        # every dimension compares as zero, which reports a perfect
        # footprint as catastrophically wrong. The parsing is shared with
        # the package footprint tool's readback.
        pads = _easyeda_pad_rows(raw)

        report = audit_footprint_against_spec(spec, {"pads": pads})
        report["pad_count_read"] = len(pads)
        report["spec_source"] = spec.source.model_dump()
        report["units_note"] = (
            "pad geometry was read in mils and converted to mm to match "
            "the datasheet spec")
        return report

    @mcp.tool()
    async def easyeda_audit_footprint_vs_package(
        package: Any,
        density: str = "N",
    ) -> dict[str, Any]:
        """Audit the OPEN footprint against its package drawing, pads only.

        The EasyEDA twin of ``lib_audit_footprint_vs_package``, running the
        same comparison on the pads read from the document in front of
        you (open it with ``easyeda_open_footprint``): pad count,
        numbering, pin 1 and mirror images, pitch, row span, land sizes
        and centres against the IPC-7351B pattern, land over terminal,
        holes, paste and mask expansion fields, and the origin. Silkscreen,
        courtyard, assembly outline, paste windows and height are NOT read
        here: the footprint graphics are polylines and the extension has
        no read for them, so those checks are listed under
        ``not_examined`` rather than passed.

        Args:
            package: the PackageSpec as an object or JSON text.
            density: L, N or M, the IPC pattern compared against.

        Returns:
            ``{ok, errors, warnings, findings, examined, not_examined,
            alignment, metrics, notes}``.
        """
        from eda_agent.design.landpattern.audit import (
            audit_footprint_vs_package,
        )
        from eda_agent.design.landpattern.check import read_package
        from eda_agent.design.landpattern.emit import model_from_package
        from eda_agent.design.landpattern.spec import SpecError

        try:
            spec = read_package(package)
            model = model_from_package(spec, density=density or "N")
        except SpecError as exc:
            return {"ok": False, "reason": str(exc), "findings": []}
        reply = _call("pcb.pads")
        if not reply.get("ok"):
            return reply
        raw = reply.get("pads")
        if not isinstance(raw, list) or not raw:
            return {"ok": False, "reason": (
                "the open document reports no pads. Open the footprint "
                "with easyeda_open_footprint first; an empty read says "
                "nothing about the footprint"), "findings": []}
        pads = _easyeda_pad_rows(raw)
        report = audit_footprint_vs_package(
            spec, pads, model=model, primitives=None,
            primitives_reason=(
                "not read on EasyEDA: the footprint's silkscreen, courtyard "
                "and assembly are polylines and the extension has no read "
                "for them, and a footprint has no height field"))
        report["notes"] = list(report.get("notes") or []) + [
            "EasyEDA's footprint canvas has not been measured for its Y "
            "direction; if it runs Y down, every footprint reads here as a "
            "mirror image, so audit one known-good footprint first",
            "pad geometry was read in mils and converted to mm"]
        report["pad_count_read"] = len(pads)
        return report

    return {k: v for k, v in locals().items() if callable(v)}
