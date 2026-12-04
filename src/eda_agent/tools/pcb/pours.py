# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""PCB pours, polygons, planes, regions and board regions.

Part of the pcb tools; see the package docstring.
"""

from __future__ import annotations

import math
import re
from typing import Any

from ...bridge import get_bridge
from ...layout import pad_relief
from ...units import format_length
from ..library import _angle_text, _edge_arc, _mils
from . import _pour_choice, _pour_params, _teardrops


def register(mcp):
    """Register these 30 pcb tools."""

    @mcp.tool()
    async def pcb_grow_pour(
        name: str = "",
        distance_mils: float = 0,
        index: int | None = None,
    ) -> dict[str, Any]:
        """Move a pour's outline out by a distance all round, or in with a
        negative distance, as Altium's own Grow does: to pull a pour back
        from the board edge or spread it to a new keepout.

        The copper is not repoured: call pcb_repour_polygons afterwards.

        Args:
            name: The pour's name (pcb_get_polygons lists them). It must
                belong to one pour only (AMBIGUOUS_NAME lists the
                candidates); give ``index`` too to pick one of them.
            distance_mils: How far to move the outline; negative shrinks.
            index: The pour's index, alone or with the name (the pour
                there must then carry it).

        Returns:
            ``name``, ``index``, ``distance_mils``, ``bounds_before`` and
            ``bounds_after`` (left, bottom, right, top in mils).
        """
        refused = _pour_choice(index, name)
        if refused:
            return refused
        if distance_mils == 0:
            return {"ok": False, "reason": "distance_mils is not 0"}
        ask = _pour_params(index, name)
        ask["distance_mils"] = repr(float(distance_mils))
        return await get_bridge().send_command_async("pcb.grow_pour", ask)

    @mcp.tool()
    async def pcb_plane_connections(
        designator: str = "",
        pad: str = "",
        kind: str = "",
        net: str = "",
        limit: int = 500,
    ) -> dict[str, Any]:
        """How pads and vias meet the internal planes.

        Per object: the connection the board's rules give it (relief,
        direct or none) with the relief and clearance values, the ruling
        rule names, ``manual_reliefs`` (a hand-edited thermal relief; the
        rule's values do not show one) and ``plane_contacts``: the planes
        the object really passes through, each with the plane's net (on
        a split plane, the region under the object) and ``joins`` (same net) -- an SMD pad has none, a hole spans every
        plane, a blind / buried via only the planes it reaches.

        Use it to check that a power pad or via joins its plane, and that
        a signal via only clears the planes it passes.

        Args:
            designator: One part's pads, e.g. "U1".
            pad: One pad name of that part; empty lists every pad.
            kind: Without a designator, "via" for the board's free vias or
                "pad" for its free pads.
            net: Only objects on this net.
            limit: Most objects reported (``truncated`` says when more
                matched; ``matched`` counts them all).

        Returns:
            ``plane_layers``, ``planes`` (layer, name, net), ``matched``,
            ``truncated`` and ``pads`` or ``vias``, each with ``net``,
            ``connection`` (``rule_style`` is Altium's number), the relief
            values in mils, ``rule``, ``clearance_rule``,
            ``manual_reliefs`` and ``plane_contacts``; free objects also
            carry ``x`` / ``y`` in mils from the board origin.
        """
        kind = kind.strip().lower()
        if not designator.strip() and kind not in ("via", "pad"):
            return {
                "ok": False,
                "reason": 'designator is required, or kind="via" / "pad" for the free vias / pads',
            }
        params: dict[str, Any] = {}
        if designator.strip():
            params["designator"] = designator.strip()
            if pad.strip():
                params["pad"] = pad.strip()
        else:
            params["kind"] = kind
        if net.strip():
            params["net"] = net.strip()
        if limit != 500:
            params["limit"] = str(int(limit))
        reply = await get_bridge().send_command_async("pcb.plane_connections", params)
        if isinstance(reply, dict):
            for item in (reply.get("pads") or []) + (reply.get("vias") or []):
                style = item.get("rule_style")
                # Measured on AD 26.11 by switching the rule.
                item["connection"] = {0: "relief", 1: "direct", 2: "none"}.get(style, str(style))
        return reply

    def _relief_target(
        designator: str,
        pad: str,
        x: float | None,
        y: float | None,
        kind: str = "pad",
        layer: str = "",
        footprint: str = "",
    ) -> dict[str, str]:
        params: dict[str, str] = {}
        if footprint.strip():
            params["footprint_name"] = footprint.strip()
        if kind.strip().lower() == "via":
            params["kind"] = "via"
        if layer.strip():
            params["layer"] = layer.strip()
        if designator.strip():
            params["designator"] = designator.strip()
        if pad.strip():
            params["pad"] = pad.strip()
        if x is not None and y is not None and not designator.strip():
            params["x"] = repr(float(x))
            params["y"] = repr(float(y))
        return params

    @mcp.tool()
    async def pcb_pad_relief(
        designator: str = "",
        pad: str = "",
        x: float | None = None,
        y: float | None = None,
        style: str = "",
        spokes: int = 0,
        width: float | None = None,
        gap: float | None = None,
        rotation: int = 0,
        custom: bool | None = None,
        read_spokes: bool = False,
        kind: str = "pad",
        layer: str = "",
        footprint: str = "",
    ) -> dict[str, Any]:
        """Read or set ONE pad's or free via's own thermal relief.

        This is the pad's Properties > Thermal Relief, not a design rule.
        With a PcbLib in front it acts on a footprint's pad or via instead
        (the current footprint, or ``footprint``), which carries the relief
        onto every board the footprint is placed on.
        With no value given it reads; with any value it writes the pad
        (thru-hole pads per layer, as vias) and reads it back. The pour shows a pad's own
        relief only where the polygon connect rule lets the pad decide;
        repour afterwards (pcb_repour_polygons).

        Args:
            designator: The part, e.g. "C12"; empty for a free pad.
            pad: The pad name, e.g. "1"; a free pad by name or by x / y.
            x: A free pad's centre in mils from the board origin (with y).
            y: See x.
            style: "rule" (drop the pad's own values), "relief", "direct"
                or "none" (no connection).
            spokes: Standard spokes, 2 or 4.
            width: Spoke (conductor) width in mils.
            gap: Air gap in mils.
            rotation: Standard spokes at 45 or 90 degrees.
            custom: False switches custom spokes off; set them with
                pcb_pad_relief_spokes.
            read_spokes: Also list the custom spoke points. Marks the
                board modified (one undo step): a spoke is added and
                removed first, as reading a list never made stops the
                script.
            kind: "via" for a free via, named by x / y. A simple via has
                one record for every layer; on a top-middle-bottom via the
                record reached is the MIDDLE one (every inner layer) --
                ``record_scope`` in the reply says which.
            layer: For a via or a thru-hole pad: which layer's spoke list
                and outline to read ("top" by default, "mid", "bottom" or a
                layer name). A thru-hole pad's record behaves like a via's
                (``mode`` / ``record_scope`` in the reply). On a simple
                stack ONE spoke list serves every layer (``spoke_scope``
                "all layers"); a top-middle-bottom stack has one each for
                top, inner and bottom, a full stack one per copper layer,
                planes included ("per layer").
            footprint: With a PcbLib in front: the footprint to act on
                (made current); empty = the current one. x / y are then
                mils from the library's origin.

        Returns:
            The pad (``x`` / ``y``, ``layer``, ``side``, ``pad_rotation``,
            ``shape``, ``net``), its relief (``defined`` rule / manual,
            ``style``, ``spokes``, ``width``, ``gap``, ``rotation``,
            ``custom``), ``manual_reliefs``, the relief ``outline``
            (segments: a line's start, or an arc's centre / radius /
            angles) and, when read, ``custom_spokes``.
        """
        params = _relief_target(designator, pad, x, y, kind, layer, footprint)
        values: dict[str, str] = {}
        if style.strip():
            values["style"] = style.strip().lower()
        if spokes:
            values["spokes"] = str(int(spokes))
        if width is not None:
            values["width"] = repr(float(width))
        if gap is not None:
            values["gap"] = repr(float(gap))
        if rotation:
            values["rotation"] = str(int(rotation))
        if custom is not None:
            values["custom"] = "true" if custom else "false"
        params.update(values)
        params["action"] = "set" if values else "read"
        if read_spokes and not values:
            params["read_spokes"] = "true"
        return await get_bridge().send_command_async("pcb.pad_relief", params)

    @mcp.tool()
    async def pcb_pad_relief_spokes(
        spokes: list[str] | str,
        designator: str = "",
        pad: str = "",
        x: float | None = None,
        y: float | None = None,
        frame: str = "pad",
        width: float | None = None,
        gap: float | None = None,
        dry_run: bool = False,
        kind: str = "pad",
        layer: str = "",
        footprint: str = "",
    ) -> dict[str, Any]:
        """Place ONE pad's or free via's custom relief spokes, by direction.

        Replaces the pad's custom spoke list and switches the pad to its
        own relief with custom spokes. Each spoke is resolved from the
        pad's relief outline, read in the same call; a spoke the outline
        cannot carry is refused with the reason and nothing is written.
        The pour shows the spokes only where the polygon connect rule
        lets the pad decide; repour afterwards.

        Args:
            spokes: A list (or comma-separated text) of: a side "N", "E",
                "S", "W", optionally with an offset from -1 to +1 along it
                ("N:+0.5"; + is east on N / S and north on E / W; 1 puts
                the spoke's edge at the end of the straight part); a
                corner "NE", "SE", "SW", "NW"; an angle in degrees
                ("30"; 0 = east, counter-clockwise), the way for round
                pads and oblong ends; or "segment:fraction" ("3:0" = the
                start vertex of outline segment 3), the exact point, for
                a custom pad's corners. A spoke leaves square to the
                outline at its point; one on a concave corner is refused.
                tool_guide "custom relief spokes" says where each lands.
            designator: The part, e.g. "C12"; empty for a free pad.
            pad: The pad name; a free pad by name or by x / y.
            x: A free pad's centre in mils from the board origin (with y).
            y: See x.
            frame: "pad" (the names turn with the pad) or "board" (north
                is the top of the screen).
            width: Spoke width in mils (also the offset limit's width).
            gap: Air gap in mils.
            dry_run: Only resolve where each spoke would go.
            kind: "via" for a free via, named by x / y.
            layer: For a via or a thru-hole pad: the layer whose spoke list is replaced
                ("top" by default, "mid" for every inner layer of a
                top-middle-bottom via, "bottom", or a layer name); the
                other layers keep theirs. Width and gap go to the via's
                record (see pcb_pad_relief ``record_scope``).
            footprint: With a PcbLib in front: the footprint whose pad or
                via is meant (see pcb_pad_relief).

        Returns:
            ``planned`` (per spoke: ``segment``, ``fraction`` and the
            board point ``x`` / ``y``) and, when written, the pad read
            back with ``custom_spokes``.
        """
        if isinstance(spokes, str):
            spokes = [s for s in re.split(r"[,\s]+", spokes) if s]
        if not spokes:
            return {"ok": False, "reason": "spokes is required"}
        frame = frame.strip().lower()
        params = _relief_target(designator, pad, x, y, kind, layer, footprint)
        read = await get_bridge().send_command_async("pcb.pad_relief", dict(params, action="read"))
        if not isinstance(read, dict):
            return read
        try:
            planned = pad_relief.resolve(read, list(spokes), frame, width)
        except pad_relief.SpokeError as exc:
            return {"ok": False, "reason": str(exc), "outline": read.get("outline")}
        if dry_run:
            return {"ok": True, "dry_run": True, "planned": planned, "pad": read}
        params["action"] = "spokes"
        params["points"] = pad_relief.points(planned)
        if width is not None:
            params["width"] = repr(float(width))
        if gap is not None:
            params["gap"] = repr(float(gap))
        reply = await get_bridge().send_command_async("pcb.pad_relief", params)
        if isinstance(reply, dict):
            reply["planned"] = planned
        return reply

    async def _board_regions(params: dict[str, Any]) -> dict[str, Any]:
        return await get_bridge().send_command_async("pcb.board_regions", params)

    def _points(x1: float, y1: float, x2: float, y2: float) -> dict[str, str]:
        return {
            "x1": repr(float(x1)),
            "y1": repr(float(y1)),
            "x2": repr(float(x2)),
            "y2": repr(float(y2)),
        }

    @mcp.tool()
    async def pcb_get_board_regions() -> dict[str, Any]:
        """Read the active board's rigid-flex setup: its board regions
        (index, name, layer stack, 3D lock and bend lines), the split
        lines that divide it, and the layer stacks with their copper
        layers and whether each is flex.

        Returns:
            ``regions`` (each with its ``bend_lines``: ``from``, ``to``
            in mils, ``radius_mils``, ``angle``, ``fold_index``),
            ``split_lines`` (by index) and ``layer_stacks``. A region is
            named in the other tools by its name or by "#<index>".
        """
        return await _board_regions({"action": "read"})

    @mcp.tool()
    async def pcb_split_board(x1: float, y1: float, x2: float, y2: float) -> dict[str, Any]:
        """Divide the board into layer stack regions along a split line
        from (x1, y1) to (x2, y2), in mils from the board origin, as
        Board Planning Mode's Define Split Line does. Draw it across the
        board, past the outline at both ends.

        Both halves may come back with the same name: tell them apart by
        index and give each its own (pcb_set_board_region), then a layer
        stack (pcb_layer_stacks assign).

        Returns:
            The rigid-flex setup afterwards, with ``changed`` true when a
            split line was added.
        """
        return await _board_regions({"action": "split", **_points(x1, y1, x2, y2)})

    @mcp.tool()
    async def pcb_remove_split_line(index: int) -> dict[str, Any]:
        """Remove a split line (its index from pcb_get_board_regions); the
        regions on either side join again.
        """
        if index < 0:
            return {"ok": False, "reason": "index is 0 or more"}
        return await _board_regions({"action": "unsplit", "index": str(index)})

    @mcp.tool()
    async def pcb_add_bend_line(
        region: str,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        radius_mils: float,
        angle: float,
        fold_index: int = 0,
    ) -> dict[str, Any]:
        """Add a bend line across a flex board region, from (x1, y1) to
        (x2, y2) in mils from the board origin, with its bend radius, bend
        angle in degrees and fold order (the order bends are folded in 3D).
        The region is named as pcb_get_board_regions lists it, or
        "#<index>". Altium stretches the line to the region's edges; a
        line that does not cross the region is refused.

        Returns:
            The rigid-flex setup afterwards, the new line in
            ``bend_lines``.
        """
        if radius_mils < 0:
            return {"ok": False, "reason": "radius_mils is 0 or more"}
        if not -360 <= angle <= 360:
            return {"ok": False, "reason": "angle is from -360 to 360 degrees"}
        if fold_index < 0:
            return {"ok": False, "reason": "fold_index is 0 or more"}
        if not region.strip():
            return {"ok": False, "reason": "region is required"}
        return await _board_regions(
            {
                "action": "add_bend",
                "region": region.strip(),
                **_points(x1, y1, x2, y2),
                "radius_mils": repr(float(radius_mils)),
                "angle": repr(float(angle)),
                "fold_index": str(fold_index),
            }
        )

    @mcp.tool()
    async def pcb_modify_bend_line(
        region: str,
        index: int,
        radius_mils: float | None = None,
        angle: float | None = None,
        fold_index: int | None = None,
    ) -> dict[str, Any]:
        """Change a bend line's radius, angle or fold order: the region it
        belongs to and its index there, as pcb_get_board_regions lists
        them. Read back in the region's ``bend_lines``.
        """
        if index < 0:
            return {"ok": False, "reason": "index is 0 or more"}
        if not region.strip():
            return {"ok": False, "reason": "region is required"}
        params: dict[str, Any] = {
            "action": "modify_bend",
            "region": region.strip(),
            "index": str(index),
        }
        if radius_mils is not None:
            if radius_mils < 0:
                return {"ok": False, "reason": "radius_mils is 0 or more"}
            params["radius_mils"] = repr(float(radius_mils))
        if angle is not None:
            if not -360 <= angle <= 360:
                return {"ok": False, "reason": "angle is from -360 to 360 degrees"}
            params["angle"] = repr(float(angle))
        if fold_index is not None:
            if fold_index < 0:
                return {"ok": False, "reason": "fold_index is 0 or more"}
            params["fold_index"] = str(fold_index)
        if len(params) == 3:
            return {"ok": False, "reason": "give radius_mils, angle or fold_index"}
        return await _board_regions(params)

    @mcp.tool()
    async def pcb_delete_bend_line(region: str, index: int) -> dict[str, Any]:
        """Delete a bend line: the region it belongs to and its index there,
        as pcb_get_board_regions lists them."""
        if index < 0:
            return {"ok": False, "reason": "index is 0 or more"}
        if not region.strip():
            return {"ok": False, "reason": "region is required"}
        return await _board_regions(
            {"action": "delete_bend", "region": region.strip(), "index": str(index)}
        )

    @mcp.tool()
    async def pcb_set_board_region(
        region: str,
        name: str = "",
        locked_3d: bool | None = None,
    ) -> dict[str, Any]:
        """Rename a board region, or lock it in 3D (folding the board then
        moves the other regions around it) or unlock it.

        Args:
            region: The region, by name or "#<index>" (pcb_get_board_regions).
            name: Its new name.
            locked_3d: Lock (True) or unlock (False).
        """
        if not region.strip():
            return {"ok": False, "reason": "region is required"}
        if not name.strip() and locked_3d is None:
            return {"ok": False, "reason": "give name or locked_3d"}
        reply: dict[str, Any] = {}
        if name.strip():
            reply = await _board_regions(
                {"action": "rename", "region": region.strip(), "name": name.strip()}
            )
            if not (isinstance(reply, dict) and "regions" in reply):
                return reply
            region = name.strip()
        if locked_3d is not None:
            reply = await _board_regions(
                {
                    "action": "lock_3d",
                    "region": region.strip(),
                    "locked": "true" if locked_3d else "false",
                }
            )
        return reply

    @mcp.tool()
    async def pcb_pours_at(x: float, y: float) -> dict[str, Any]:
        """Which pours on the active board have a point inside their
        outline, with each pour's net and layer: is this via inside the
        GND pour, which pours overlap here.

        The outline, not the poured copper: a point in a gap of a poured
        pour still counts.

        Args:
            x: X in mils, from the board origin.
            y: Y in mils, from the board origin. ``obj_query``,
                ``pcb_get_vias`` and ``pcb_get_copper`` give ABSOLUTE
                positions: subtract the board origin first.

        Returns:
            ``pours`` (``name``, ``net``, ``layer``), ``found`` and
            ``pours_examined``.
        """
        return await get_bridge().send_command_async(
            "pcb.pours_at", {"x": repr(float(x)), "y": repr(float(y))}
        )

    @mcp.tool()
    async def pcb_add_teardrops(
        scope: str = "all",
        via_th_pads: bool | None = None,
        smd_pads: bool | None = None,
        tracks: bool | None = None,
        t_junctions: bool | None = None,
        force: bool | None = None,
        adjust_size: bool | None = None,
    ) -> dict[str, Any]:
        """Add teardrops through Altium's Teardrops dialog.

        With Dialogs Automatic (Config tab) the tool sets Add, the scope
        and the options given, then OK; None keeps the dialog's value.
        Otherwise the dialog waits for the user. A repour can delete them.
        The board is put in 2D view first: Altium runs no Teardrops in 3D.

        Args:
            scope: "all" or "selected".
            via_th_pads, smd_pads, tracks, t_junctions: Objects to treat.
                Altium's dialog starts with T-junctions off: pass
                ``t_junctions=True`` for teardrops where tracks meet.
            force: Place even where a rule is broken.
            adjust_size: Shrink one that would not fit.

        Returns:
            ``teardrops_before``, ``teardrops_after``, ``view``, ``dialog``;
            ``ok`` false with a ``reason`` when the dialog did not come up.
        """
        return await _teardrops(
            "Add",
            scope,
            {
                "Via/TH Pad": via_th_pads,
                "SMD Pad": smd_pads,
                "Tracks": tracks,
                "T-Junction": t_junctions,
                "Force teardrops": force,
                "Adjust teardrop size": adjust_size,
            },
        )

    @mcp.tool()
    async def pcb_remove_teardrops(scope: str = "all") -> dict[str, Any]:
        """Remove teardrops, as pcb_add_teardrops with Remove.

        Args:
            scope: "all" or "selected".
        """
        return await _teardrops("Remove", scope, {})

    @mcp.tool()
    async def pcb_place_thieving_pads(
        layer: str = "TopLayer",
        pad_size_mils: float = 20,
        pitch_mils: float = 50,
        clearance_mils: float = 15,
        margin_mils: float = 100,
    ) -> dict[str, Any]:
        """Fill bare copper area with a grid of isolated thieving pads.

        Drops a regular grid of small round pads on `layer`, inside the board
        outline minus `margin_mils`. A grid point is skipped whenever any
        existing primitive (track, arc, via, pad, fill, region, polygon, or
        component body) sits within half-pad + clearance of it, so pads land
        only in genuinely empty regions. Pads carry no net. Evens out plating
        current on sparse boards. Capped at 5000 pads per run.

        Args:
            layer: Copper layer to populate (default TopLayer).
            pad_size_mils: Pad diameter (default 20).
            pitch_mils: Grid spacing (default 50).
            clearance_mils: Keep-out from existing copper (default 15).
            margin_mils: Inset from board edge (default 100).

        Returns:
            {"placed", "scanned", "layer"}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.place_thieving_pads",
            {
                "layer": layer,
                "pad_size_mils": str(pad_size_mils),
                "pitch_mils": str(pitch_mils),
                "clearance_mils": str(clearance_mils),
                "margin_mils": str(margin_mils),
            },
            timeout=180.0,
        )

    @mcp.tool()
    async def pcb_bevel_polygon_corners(
        index: int = 0,
        net_name: str = "",
        bevel_mils: float = 25,
    ) -> dict[str, Any]:
        """Chamfer the corners of a copper polygon pour.

        Replaces each sharp vertex with two points set back along its edges by
        bevel_mils (auto-clamped so neighbouring bevels never overlap), giving
        every corner a straight 45-style cut. Only straight-outline polygons
        are handled, a polygon containing arc segments is left untouched. The
        polygon is repoured after the edit.

        Args:
            index: Which polygon to bevel (0-based, in board iteration order).
            net_name: If set, count only polygons on this net when applying
                index.
            bevel_mils: Set-back distance per edge (default 25).

        Returns:
            {"beveled", "index", "orig_vertices", "new_vertices", "bevel_mils"},
            or an error code (NOT_FOUND / BAD_POLYGON / HAS_ARC).
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.bevel_polygon_corners",
            {"index": str(index), "net_name": net_name, "bevel_mils": str(bevel_mils)},
        )

    @mcp.tool()
    async def pcb_repour_polygons(
        names: list[str] | None = None,
        indices: list[int] | None = None,
        exclude: list[str] | None = None,
        board_path: str = "",
        timeout: float = 60.0,
        clean_first: bool = False,
        empty_only: bool = False,
        restore_shelved: bool = False,
    ) -> dict[str, Any]:
        """Repour poured polygons on the open PCB, in pour order.

        Each polygon is rebuilt through the API, so a changed clearance
        or board-edge rule takes effect. Shelved polygons stay shelved
        unless ``restore_shelved=True``.
        ``repoured`` is true only when at least one polygon was rebuilt
        and none failed; each item reports its copper pieces and poured
        area before and after, so a repour that changed nothing shows.

        With no filter every polygon is repoured. ``names`` and
        ``indices`` (places in the board's polygon order, as
        pcb_modify_polygon counts them) pick polygons and add up;
        ``exclude`` drops names and wins. Use them to redo many small
        pours quickly and a slow hatched one once, at the end.

        A large hatched pour can take minutes. The call waits up to 30
        times ``timeout`` while Altium reports it is still working, so
        the default of 60 s allows 30 minutes.

        Args:
            names: Polygon names to repour (any case).
            indices: Polygon indices to repour.
            exclude: Polygon names to leave alone.
            board_path: The .PcbDoc to act on. Empty uses the open board;
                a path is refused unless that file is the board opened.
            timeout: Seconds per wait window, see above.
            clean_first: Empty every selected poured polygon before any
                is rebuilt. Use it after polygons were moved: otherwise
                an early pour flows around later pours' stale copper and
                a later one can then fill the space it left.
            empty_only: Empty the selected poured polygons and rebuild
                none, leaving them with no copper until the next repour.
                For a command that avoids pour copper, such as
                Teardrops, so that the pours are poured around its result.
            restore_shelved: Restore shelved polygons on the board before
                repouring (Altium restores all shelved polygons at once).

        Returns:
            ``repoured``, counts of ``polygons`` (selected), ``skipped``,
            ``rebuilt``, ``shelved``, ``restored_shelved`` and ``failed``,
            ``clean``, ``empty`` and ``cleared_primitives``, per-polygon
            ``items``, and ``not_found``: requested names no polygon has.
        """
        for name in (names or []) + (exclude or []):
            if "|" in str(name):
                return {
                    "repoured": False,
                    "error": f"polygon name {name!r} holds '|', which the request cannot carry",
                }
        params: dict[str, Any] = {}
        if names:
            params["names"] = "|".join(str(n) for n in names)
        if indices:
            params["indices"] = "|".join(str(int(i)) for i in indices)
        if exclude:
            params["exclude"] = "|".join(str(n) for n in exclude)
        if board_path:
            params["board_path"] = board_path
        if clean_first:
            params["clean"] = "true"
        if empty_only:
            params["empty"] = "true"
        if restore_shelved:
            params["restore_shelved"] = "true"
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.repour_polygons", params, timeout=timeout)
        if isinstance(result, dict) and names:
            found = {str(it.get("name", "")).upper() for it in result.get("items") or []}
            dropped = {str(n).upper() for n in exclude or []}
            result["not_found"] = [
                n for n in names if str(n).upper() not in found and str(n).upper() not in dropped
            ]
        return result

    @mcp.tool()
    async def pcb_polygon_repour_mode(mode: str = "") -> dict[str, Any]:
        """Read or set Altium's "Repour Polygons After Modification" preference.

        With ``always``, editing anything a pour touches rebuilds that pour
        after the edit, and a large hatched pour (tens of thousands of
        pieces) can then take minutes per edit. Set ``never`` before a run
        of geometry edits and repour once at the end with
        pcb_repour_polygons, which rebuilds whatever this is set to. Put
        the user's setting back afterwards: it is an application
        preference, not a board property, and it stays until changed.

        Args:
            mode: "" reads only; "never", "threshold" or "always" sets it.

        Returns:
            {"mode_before", "mode", "before", "after"}: names and Altium's
            raw values (0 never, 1 threshold, 2 always).
        """
        names = {0: "never", 1: "threshold", 2: "always"}
        mode = (mode or "").strip().lower()
        if mode and mode not in names.values():
            return {
                "success": False,
                "error": f"mode must be never, threshold or always; got {mode!r}",
            }
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.polygon_repour_mode", {"mode": mode} if mode else {}
        )
        if isinstance(result, dict) and "after" in result:
            result["mode_before"] = names.get(result.get("before"), "unknown")
            result["mode"] = names.get(result.get("after"), "unknown")
        return result

    @mcp.tool()
    async def pcb_place_polygon_rect(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        net: str = "",
        layer: str = "TopLayer",
        pour_over: bool = True,
        remove_dead: bool = True,
        pour: bool = True,
    ) -> dict[str, Any]:
        """Drop a copper polygon pour on a rectangular area.

        Useful for placing a ground plane or power plane: pass the board's
        corners, the layer, and the net name (typically "GND"). Set
        pour_over=False to force the pour around same-net tracks/pads
        instead of covering them.

        On a board that is not a rectangle (round, flanged), draw the
        outline as a keep-out first (pcb_keepout_board_outline) and make
        the rectangle larger than the board: the pour stops at the
        keep-out, and copper left outside it, joined to nothing, is
        removed as dead copper.

        Args:
            x1: First corner X in mils
            y1: First corner Y in mils
            x2: Opposite corner X in mils
            y2: Opposite corner Y in mils
            net: Net name to assign (empty = no-net fill, unusual)
            layer: Copper layer (default "TopLayer")
            pour_over: Pour over same-net objects (default True)
            remove_dead: Remove copper islands joined to nothing
                (default True).
            pour: Pour it now (default True). False skips the pour, so
                its hatch, grid or thresholds can be set first and it is
                poured once, with pcb_repour_polygons by the ``name`` in
                the reply. Altium may pour it anyway: ``poured`` reports
                the copper that is there.

        Returns:
            Dictionary confirming the polygon placement, with
            ``pour_skipped``, ``poured``, ``repour_mode`` and ``name``.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.place_polygon_rect",
            {
                "x1": _mils(x1),
                "y1": _mils(y1),
                "x2": _mils(x2),
                "y2": _mils(y2),
                "net": net,
                "layer": layer,
                "pour_over": "true" if pour_over else "false",
                "remove_dead": "true" if remove_dead else "false",
                "pour": "true" if pour else "false",
            },
        )
        return result

    @mcp.tool()
    async def pcb_place_polygon(
        points: list[Any],
        net: str = "",
        layer: str = "TopLayer",
        name: str = "",
        pour_over: bool = True,
        remove_dead: bool = True,
        pour: bool = True,
    ) -> dict[str, Any]:
        """Drop a copper polygon pour on an outline of straight edges.

        As pcb_place_polygon_rect, on any shape: a zone from another tool,
        an L-shaped plane. The pour keeps its clearance from other nets
        by the board's rules.

        Args:
            points: The outline, three or more ``[x, y]`` (or ``{x, y}``)
                in mils, in order; it closes by itself.
            net: Net of the pour; it must exist on the board.
            layer: Copper layer (default "TopLayer").
            name: The pour's name, to pour or find it again by.
            pour_over: Pour over same-net objects (default True).
            remove_dead: Remove islands joined to nothing (default True).
            pour: Pour it now (default True); False leaves it for one
                pcb_repour_polygons after the rest of the board is drawn.

        Returns:
            ``placed``, ``vertices`` read back, ``name``, ``layer``,
            ``net``, ``poured`` and ``repour_mode``.
        """
        try:
            verts = [
                (float(p["x"]), float(p["y"]))
                if isinstance(p, dict)
                else (float(p[0]), float(p[1]))
                for p in points or []
            ]
        except (KeyError, IndexError, TypeError, ValueError):
            return {"ok": False, "reason": "each point is [x, y] or {x, y} in mils"}
        while len(verts) > 1 and verts[0] == verts[-1]:
            verts.pop()
        if len(verts) < 3:
            return {"ok": False, "reason": "an outline needs three or more points"}
        params = {
            "points": "/".join(f"{_mils(x)},{_mils(y)}" for x, y in verts),
            "net": net,
            "layer": layer,
            "pour_over": "true" if pour_over else "false",
            "remove_dead": "true" if remove_dead else "false",
            "pour": "true" if pour else "false",
        }
        if name:
            params["name"] = name
        return await get_bridge().send_command_async("pcb.place_polygon_rect", params)

    @mcp.tool()
    async def pcb_place_polygon_board(
        net: str,
        layer: str = "TopLayer",
        edge_clearance_mils: float = 10,
        pour_over: bool = True,
        remove_dead: bool = True,
        pour: bool = True,
    ) -> dict[str, Any]:
        """Pour copper over the whole board shape, following its outline.

        The pour takes the board outline's own vertices, arcs included, so
        it fits a round or flanged board exactly. The outline is drawn on
        the Keep-Out layer first (pcb_keepout_board_outline, twice
        ``edge_clearance_mils`` wide), which keeps the copper that far
        plus the clearance rule from the edge. Pour every copper layer
        that wants it, then stitch them with pcb_place_stitching_vias.

        Args:
            net: Net of the pour, typically "GND". Must exist on the board.
            layer: Copper layer (default "TopLayer").
            edge_clearance_mils: Copper-free band inside the board edge
                (default 10; 0 draws no keep-out).
            pour_over: Pour over same-net objects (default True).
            remove_dead: Remove copper islands joined to nothing
                (default True).
            pour: Pour it now (default True); False skips the pour, to
                pour once with pcb_repour_polygons (by the ``name`` in the
                reply) after its settings are made. Altium may pour it
                anyway: ``poured`` reports the copper that is there.

        Returns:
            The pour (``vertices``, ``name``, ``layer``, ``net``,
            ``remove_dead``, ``pour_skipped``, ``poured``,
            ``repour_mode``) and ``keepout`` (what the keep-out outline
            added).
        """
        if type(edge_clearance_mils) not in (int, float) or not 0 <= edge_clearance_mils < math.inf:
            return {"success": False, "error": "edge_clearance_mils must be a number, 0 or more"}
        bridge = get_bridge()
        keepout: Any = None
        if edge_clearance_mils > 0:
            # The keep-out track is centred on the edge, so twice as wide.
            keepout = await bridge.send_command_async(
                "pcb.keepout_board_outline", {"width": _mils(edge_clearance_mils * 2)}
            )
            if isinstance(keepout, dict) and keepout.get("success") is False:
                return {
                    "success": False,
                    "error": "the keep-out outline failed",
                    "keepout": keepout,
                }
        result = await bridge.send_command_async(
            "pcb.place_polygon_board",
            {
                "net": net,
                "layer": layer,
                "pour_over": "true" if pour_over else "false",
                "remove_dead": "true" if remove_dead else "false",
                "pour": "true" if pour else "false",
            },
        )
        if isinstance(result, dict):
            result["keepout"] = keepout
        return result

    @mcp.tool()
    async def pcb_place_fill(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        layer: str = "TopLayer",
        net_name: str = "",
    ) -> dict[str, Any]:
        """Place a rectangular copper fill on the active PCB.

        Creates a solid copper rectangle. Useful for thermal pads,
        ground planes, and copper pours in specific areas.

        Args:
            x1: First corner X in mils
            y1: First corner Y in mils
            x2: Second corner X in mils
            y2: Second corner Y in mils
            layer: PCB layer name (default "TopLayer")
            net_name: Net name to assign (optional, empty = no net)

        Returns:
            Dictionary with placed fill coordinates and layer
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "x1": str(x1),
            "y1": str(y1),
            "x2": str(x2),
            "y2": str(y2),
            "layer": layer,
        }
        if net_name:
            params["net_name"] = net_name
        result = await bridge.send_command_async("pcb.place_fill", params)
        return result

    @mcp.tool()
    async def pcb_start_polygon_placement(
        layer: str = "TopLayer",
        net_name: str = "",
    ) -> dict[str, Any]:
        """Start INTERACTIVE polygon pour placement on the active PCB.

        Starts Altium's polygon placement mode; a person then draws the
        outline in Altium. It does NOT make a polygon from coordinates
        (pcb_place_polygon_rect and pcb_place_polygon_board do).

        Args:
            layer: Target copper layer (default "TopLayer")
            net_name: Net to assign to the polygon pour (optional)

        Returns:
            Dictionary confirming polygon placement mode was initiated
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"layer": layer}
        if net_name:
            params["net_name"] = net_name
        result = await bridge.send_command_async("pcb.start_polygon_placement", params)
        return result

    @mcp.tool()
    async def pcb_calc_polygon_area(
        net: str = "",
        layer: str = "",
    ) -> dict[str, Any]:
        """Report the area of each copper polygon on the active board.

        Returns each polygon's overall boundary area in square mils and
        square millimetres, optionally filtered by net and/or layer.
        Useful for estimating copper coverage / plane area.

        Args:
            net: Only polygons on this net (optional).
            layer: Only polygons on this layer name (optional).

        Returns:
            Dict with ``polygons`` (each: name, net, layer, area_sq_mils,
            area_sq_mm) and ``count``.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if net:
            params["net"] = net
        if layer:
            params["layer"] = layer
        return await bridge.send_command_async("pcb.calc_polygon_area", params)

    @mcp.tool()
    async def pcb_set_via_soldermask_relief(
        expansion_mils: float = 4,
        net: str = "",
    ) -> dict[str, Any]:
        """Open the solder mask round each via's barrel, measured from the
        hole edge, on both sides.

        The opening is the hole plus ``expansion_mils``, written as a
        manual value on both sides (a linked via still stores the bottom
        one) and read back into ``vias_verified``. Vias inside footprints
        are written too (``pcb_set_via_tenting`` leaves them alone). A rule scoped
        ``IsVia`` also covers vias placed later:
        ``pcb_create_design_rule(rule_type="solder_mask_expansion",
        scope="IsVia", value=<mils>)``.

        Args:
            expansion_mils: Mask expansion from the hole edge, in mils.
                Default 4.
            net: Only vias on this net. Empty means every via.

        Returns:
            ``vias_matched``, ``vias_verified``, ``expansion_mils``,
            ``net``, ``from_hole_edge``.
        """
        params: dict[str, Any] = {"expansion_mils": format_length(expansion_mils)}
        if net.strip():
            params["net"] = net.strip()
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.set_via_soldermask_relief", params)

    @mcp.tool()
    async def pcb_get_polygons() -> dict[str, Any]:
        """Get all polygon pours on the active PCB with copper area.

        Outlines with true arcs: ``pcb_get_copper(kinds="polygon")``; one
        pour's poured copper: ``pcb_get_pour_copper``.

        Each row: ``index``, ``name``, ``net``, ``layer``,
        ``hatch_style``, ``pour_over``, ``poured`` (false when shelved),
        ``vertex_count``, ``bbox_mm2``, and:
          - ``area_sqmils`` / ``area_mm2``: the OUTLINE's area, unchanged
            by the pour and including copper cut away by clearances.
          - ``copper_area_mm2``: copper actually poured (regions minus
            their holes). A hatched pour is tracks, so its region area
            is 0.
          - ``copper_area_exact``: false when holes could not be read;
            the area then overstates the copper.
          - ``copper_pieces``: 0 on a poured polygon means nothing
            poured.

        Returns:
            Dict with ``{polygons: [...], count: N}``.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_polygons", {})
        return result

    @mcp.tool()
    async def pcb_get_pour_outline(index: int, name: str = "") -> dict[str, Any]:
        """The outline one pour fills (not the copper it poured), arcs included,
        as Altium holds it.

        Args:
            index: The pour's ``index`` from pcb_get_polygons.
            name: Its ``name`` there. Positions shift as pours are added or
                removed, so a pour at ``index`` with another name is refused
                (POUR_CHANGED).

        Returns:
            ``index``, ``name``, ``net``, ``layer``, ``corners``, ``outline``
            (each ``at`` [x, y], and ``arc`` with ``centre``, ``radius``,
            ``from_deg``, ``to_deg`` where the edge is an arc), the
            ``closing_vertex`` and ``closes_on_first`` (a closing vertex off
            the first spikes the poured shape).
        """
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            return {"ok": False, "reason": "index counts from 0"}
        ask = {"index": str(index)}
        if name.strip():
            ask["name"] = name.strip()
        return await get_bridge().send_command_async("pcb.pour_outline", ask)

    @mcp.tool()
    async def pcb_get_pour_copper(index: int, name: str = "") -> dict[str, Any]:
        """The copper one pour poured: every piece with its outline and holes.

        Args:
            index: The pour's ``index`` from pcb_get_polygons.
            name: Its ``name`` there. Positions shift as pours are added or
                removed, so a pour at ``index`` with another name is refused
                (POUR_CHANGED). Names repeat on many boards, so the index
                is what picks the pour.

        Returns:
            ``index``, ``name``, ``net``, ``layer``, ``pieces``, ``holes``,
            ``vertices``, ``area_sqmils`` (copper less its holes) and
            ``copper``: one entry per poured region with ``outlines`` and
            ``holes`` (each a list of [x, y] in mils, arcs as Altium
            flattened them) and its ``area_sqmils``. ``strokes`` counts the
            tracks and arcs of a hatched pour, which pcb_get_copper reads.
        """
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            return {"ok": False, "reason": "index counts from 0"}
        ask = {"index": str(index)}
        if name.strip():
            ask["name"] = name.strip()
        return await get_bridge().send_command_async("pcb.pour_copper", ask)

    @mcp.tool()
    async def pcb_modify_polygon(
        index: int | None = None,
        name: str = "",
        net: str = "",
        layer: str = "",
        hatch_style: str = "",
        remove_dead: bool | None = None,
        remove_narrow_necks: bool | None = None,
        remove_islands_by_area: bool | None = None,
    ) -> dict[str, Any]:
        """Modify a polygon pour's properties and its pour options.

        Name the pour by ``name``, ``index`` or both, from
        ``pcb_get_polygons``. Indices shift after every modify and repour,
        so prefer the name: a name alone must belong to exactly one pour
        (AMBIGUOUS_NAME lists the candidates); with an index too, the pour
        at that index must carry the name (POUR_CHANGED). Nothing here
        repours: run ``pcb_repour_polygons`` after (``repour_needed`` says
        so).

        Args:
            index: Polygon index (from pcb_get_polygons output).
            name: Polygon name, case ignored.
            net: New net; an unknown name goes to ``not_applied``.
            layer: New layer name.
            hatch_style: "Solid", "NoHatch", "45Degree" or "90Degree".
            remove_dead: Remove copper islands off the net. None leaves
                it unchanged, as for the next two.
            remove_narrow_necks: Remove necks under the threshold.
            remove_islands_by_area: Remove islands under the area
                threshold.

        Returns:
            ``modified`` (something changed), ``success``, ``index``
            (where the pour was), ``name`` (its name now), ``changed``,
            ``not_applied``, ``repour_needed``, ``note``.
        """
        refused = _pour_choice(index, name)
        if refused:
            return refused
        bridge = get_bridge()
        params: dict[str, Any] = _pour_params(index, name)
        if net:
            params["net"] = net
        if layer:
            params["layer"] = layer
        if hatch_style:
            params["hatch_style"] = hatch_style
        # Sent as words rather than omitted-when-false: False is a real
        # request to clear the flag, and `if remove_dead:` would drop it.
        if remove_dead is not None:
            params["remove_dead"] = "true" if remove_dead else "false"
        if remove_narrow_necks is not None:
            params["remove_narrow_necks"] = "true" if remove_narrow_necks else "false"
        if remove_islands_by_area is not None:
            params["remove_islands_by_area"] = "true" if remove_islands_by_area else "false"
        result = await bridge.send_command_async("pcb.modify_polygon", params)
        return result

    @mcp.tool()
    async def pcb_place_region(
        x1: float = 0,
        y1: float = 0,
        x2: float = 0,
        y2: float = 0,
        layer: str = "TopLayer",
        net: str = "",
        points: list[Any] | None = None,
        name: str = "",
    ) -> dict[str, Any]:
        """Place a solid copper region on a rectangle or a polygon outline.

        A solid shape, connected only if given a net. For a ground pour
        use pcb_place_polygon_rect.

        Args:
            x1, y1, x2, y2: Opposite corners in mils (any order); not used
                when points is given
            layer: Copper or mech layer (default "TopLayer")
            net: Optional net assignment
            points: Optional outline, ``[{x, y}]`` (or ``[[x, y]]``) in
                mils, three or more vertices in order, decimals kept; the
                outline closes by itself. A vertex given as ``{x, y, sweep}``
                (or ``[x, y, sweep]``) makes the edge from it to the next a
                true arc of ``sweep`` degrees, counterclockwise when
                positive, as in lib_add_footprint_regions
            name: Optional region Name, a tag to find the region again by
                (``obj_query`` filter ``Name=...``); avoid ``=`` and ``|``,
                which split a filter

        Returns:
            Dictionary confirming the region placement, with the ``name``
            read back from the region; with points, also ``vertices`` and
            ``points``, the outline read back from the placed region in mils;
            with arcs, ``arc_edges`` and ``shape``, ``[x, y, sweep]`` per
            vertex read back
        """
        params: dict[str, Any] = {
            "x1": str(x1),
            "y1": str(y1),
            "x2": str(x2),
            "y2": str(y2),
            "layer": layer,
            "net": net,
        }
        if points:
            try:
                verts = [
                    (float(p["x"]), float(p["y"]), float(p.get("sweep") or 0))
                    if isinstance(p, dict)
                    else (float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0)
                    for p in points
                ]
            except (KeyError, IndexError, TypeError, ValueError):
                return {
                    "ok": False,
                    "reason": "each point is {x, y} or [x, y] in mils, with an optional sweep",
                }
            if len(verts) < 3:
                return {"ok": False, "reason": "an outline needs three or more points"}
            params["points"] = "/".join(f"{x},{y}" for x, y, _ in verts)
            # The same arc form lib_add_footprint_regions sends (#119).
            arcs: list[str] = []
            for k, (x, y, sweep) in enumerate(verts):
                if not sweep:
                    continue
                nx, ny, _ = verts[(k + 1) % len(verts)]
                arc = _edge_arc(x, y, nx, ny, sweep)
                if isinstance(arc, str):
                    return {"ok": False, "reason": f"point {k}: {arc}"}
                cx, cy, r, a1, a2 = arc
                arcs.append(
                    f"{k + 1},{format_length(cx)},{format_length(cy)},"
                    f"{format_length(r)},{_angle_text(a1)},{_angle_text(a2)}"
                )
            if arcs:
                params["arcs"] = "/".join(arcs)
        if name:
            params["name"] = name
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.place_region", params)
