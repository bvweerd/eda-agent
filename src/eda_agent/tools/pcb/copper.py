# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""PCB copper: tracks, vias, arcs, pads, routing and cleanup.

Part of the pcb tools; see the package docstring.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from ...bridge import get_bridge
from ...bridge.payload import payload_safe
from ...units import MILS_PER_MM, format_length, length_in, normalise_units
from ..library import _angle_text, _custom_pads_payload, _mils
from . import (
    _GEOMETRY_MAP_TIMEOUT,
    _grid_points,
    _inside_ring,
    _list_field,
    _map_summary,
    _outline_ring,
    apply_geometry_map,
    items_from_file,
)


def register(mcp):
    """Register these 28 pcb tools."""

    @mcp.tool()
    async def pcb_tune_length(
        net: str,
        add_length_mils: float,
        x_mils: float,
        y_mils: float,
        layer: str = "TopLayer",
        amplitude_mils: float = 40,
        width_mils: float = 6,
    ) -> dict[str, Any]:
        """Add approximate routed length to a net with a square serpentine.

        Lays a square meander on `net` at (x_mils, y_mils) sized to add about
        `add_length_mils`, then reports the net's routed length before and
        after.

        Open-loop and NOT DRC-checked: you choose where the meander goes and
        check clearance afterwards (`pcb_run_drc`). Finish in Altium's
        interactive tuner if needed; that one cannot be scripted.

        Args:
            net: net name.
            add_length_mils: target length to add (mils).
            x_mils, y_mils: anchor point of the meander (mils).
            layer: routing layer (default TopLayer).
            amplitude_mils: meander height; bump count = add_length / (2*amplitude).
            width_mils: track width.

        Returns:
            {"length_before_mils", "length_after_mils", "added_mils", "bumps",
             "drc_checked": false}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.tune_length",
            {
                "net": net,
                "add_length_mils": add_length_mils,
                "x_mils": x_mils,
                "y_mils": y_mils,
                "layer": layer,
                "amplitude_mils": amplitude_mils,
                "width_mils": width_mils,
            },
        )

    @mcp.tool()
    async def pcb_delete_invalid_objects() -> dict[str, Any]:
        """Remove degenerate primitives from the active PCB.

        Deletes zero-length tracks and zero-area regions (board hygiene that
        accumulates from edits and imports). Returns the count removed.
        Free objects only: primitives of a placed component, a polygon pour
        or a dimension belong to their owner and are left alone (a
        zero-length track in a footprint is a round dot, often a pin-1
        mark).

        Returns:
            {"removed": N}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.delete_invalid_objects", {})

    @mcp.tool()
    async def pcb_audit_pad_center_connected() -> dict[str, Any]:
        """Find pads whose center has no copper entering it (acid-pad check).

        For every netted pad, checks that a track / arc / via on the same net
        reaches the pad centroid. A pad connected only at its edge (an "acid
        pad") can fail in fab. Read-only; reports offenders with designator,
        pad, net, and location.

        Returns:
            {"checked": N, "offenders": M, "items": [...]}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.audit_pad_center_connected", {})

    @mcp.tool()
    async def pcb_normalize_vias(
        size_mils: float | None = None,
        hole_mils: float | None = None,
        net: str = "",
        from_size_mils: float | None = None,
        from_hole_mils: float | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Set free vias to their Routing Via rule's sizes, or to given ones.

        Without ``size_mils``/``hole_mils``, each via takes its dominant
        Routing Via rule's preferred diameter and hole. A rule in template
        mode ("Templates Used To Check Via") is refused for its vias, since
        its size fields are not what it checks: use pcb_apply_via_template.
        Any target without an annular ring is refused.
        Refused vias are left as they were.

        Args:
            size_mils, hole_mils: An explicit diameter and hole, together.
            net: Only vias on this net.
            from_size_mils, from_hole_mils: Only vias at this size now
                (within 0.05 mil), e.g. to fix one group.
            dry_run: Report what would change and change nothing.

        Returns:
            ``changed``, ``unchanged``, ``failed`` (did not read back), the
            refusal counts, and ``before``/``after``: vias counted by
            "diameter/hole" in mils. ``success`` is false when any via was
            refused or failed.
        """
        if (size_mils is None) != (hole_mils is None):
            return {"ok": False,
                    "reason": "give size_mils and hole_mils together, or neither"}
        params: dict[str, str] = {"dry_run": "true" if dry_run else "false"}
        for key, val in (("size_mils", size_mils), ("hole_mils", hole_mils),
                         ("from_size_mils", from_size_mils),
                         ("from_hole_mils", from_hole_mils)):
            if val is not None:
                if not val > 0:
                    return {"ok": False, "reason": f"{key} must be above zero"}
                params[key] = str(float(val))
        if size_mils is not None and not size_mils > hole_mils:
            return {"ok": False,
                    "reason": "size_mils must be larger than hole_mils (annular ring)"}
        if net:
            params["net"] = net
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.normalize_vias", params)

    @mcp.tool()
    async def pcb_apply_via_template(
        source_x: float,
        source_y: float,
        net: str = "",
        from_size_mils: float | None = None,
        from_hole_mils: float | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Make free vias match a source via: its via template, hole and diameter.

        Point at a via using the wanted template; every other free via, or
        those matching the filters, takes its template link, mode, hole
        and diameter, e.g. to meet a template-mode Routing Via rule
        (AD22+). Diameter and hole are read back, the link cannot be, so
        check one via in Properties. Larger vias can break clearance: run
        DRC.

        Args:
            source_x, source_y: A point on the source via, in mils.
            net: Only vias on this net.
            from_size_mils, from_hole_mils: Only vias at this size now.
            dry_run: Report what would change and change nothing.

        Returns:
            ``source`` (position, size, hole, net), ``changed``, ``failed``,
            ``before``/``after`` counted by "diameter/hole" in mils.
            Refused with LOCAL_STACK for a source with a per-layer stack
            and NO_ANNULAR_RING for a source without a ring.
        """
        params: dict[str, str] = {
            "source_x": str(float(source_x)),
            "source_y": str(float(source_y)),
            "dry_run": "true" if dry_run else "false",
        }
        for key, val in (("from_size_mils", from_size_mils),
                         ("from_hole_mils", from_hole_mils)):
            if val is not None:
                if not val > 0:
                    return {"ok": False, "reason": f"{key} must be above zero"}
                params[key] = str(float(val))
        if net:
            params["net"] = net
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.apply_via_template", params)

    @mcp.tool()
    async def pcb_trim_extend_track(
        from_x: float,
        from_y: float,
        to_x: float,
        to_y: float,
        tolerance_mils: float = 5,
    ) -> dict[str, Any]:
        """Trim or extend one track endpoint along the track's own slope.

        Finds the track endpoint nearest (from_x, from_y), then slides it to
        the perpendicular projection of (to_x, to_y) onto that track's line.
        The track stays collinear (no bend introduced) and the opposite end
        stays put, so this cleanly lengthens a track up to a target or pulls
        it back. All coordinates in mils.

        Args:
            from_x, from_y: Picks which endpoint moves (nearest one wins).
            to_x, to_y: Target the moving end is projected toward.
            tolerance_mils: How close (from_x, from_y) must be to a real
                endpoint (default 5).

        Returns:
            {"moved_end", "old_x", "old_y", "new_x", "new_y", "layer"}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.trim_extend_track",
            {
                "from_x": str(from_x),
                "from_y": str(from_y),
                "to_x": str(to_x),
                "to_y": str(to_y),
                "tolerance_mils": str(tolerance_mils),
            },
        )

    @mcp.tool()
    async def pcb_cleanup_tracks(
        mode: str = "slivers",
        min_length_mils: float = 1,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Tidy stray track geometry: delete slivers and/or merge collinear runs.

        Modes:
        - "slivers" (default): delete every track shorter than
          min_length_mils. Catches the zero/near-zero stubs left behind by
          editing.
        - "merge": join two collinear, same-layer, same-width, same-net tracks
          that meet end to end into a single track. The merge only fires when
          the shared point is a clean degree-2 junction (exactly those two
          track ends, with no via, pad, arc, or third track present), so it is
          safe to run on routed copper without breaking connectivity.
        - "both": slivers pass, then merge pass.

        A straight chain of any number of tracks becomes one track. Free
        tracks on every layer are taken; a footprint's own, a pour's and a
        dimension's are not. The whole change is one edit in Altium.
        Stepped runs are pcb_tidy_tracks' work, not this tool's.

        Args:
            mode: "slivers", "merge", or "both" (default "slivers").
            min_length_mils: Sliver threshold (default 1).
            dry_run: Work the change out and match it to the board
                without writing it.

        Returns:
            {"slivers_deleted", "merged", "mode", "tracks" (looked at),
            "joints_kept" (straight joints left alone, by why: junction,
            pad, via, arc, third_track, net_unknown), "map" (what was
            matched and applied)}.
        """
        import asyncio
        from pathlib import Path

        from ...config import get_config
        from ...geometry_map import COORD_PER_MIL, _norm_layer, parse_dump
        from ...layout import cleanup
        from ...layout.read_altium import board_stamp, read_live_board

        if mode not in ("slivers", "merge", "both"):
            return {"success": False, "error": "mode is slivers, merge or both"}
        bridge = get_bridge()
        stamp = await asyncio.to_thread(
            board_stamp, lambda cmd, params: bridge.send_command(cmd, params, timeout=60.0))
        board_path = str((stamp or {}).get("file") or "")
        if not board_path:
            return {"success": False, "error": "NO_PCB: no board is in front"}
        workspace = Path(bridge.config.workspace_dir)
        dump_path = workspace / "cleanup_tracks_dump.tsv"
        dumped = await bridge.send_command_async(
            "pcb.dump_free_primitives",
            {"out_path": str(dump_path), "board_path": board_path, "kinds": "track"},
            timeout=_GEOMETRY_MAP_TIMEOUT)
        if not isinstance(dumped, dict) or "tracks" not in dumped:
            return dumped
        import locale
        dump = parse_dump(dump_path.read_text(
            encoding=locale.getpreferredencoding(False), errors="replace"))

        # A net is known for copper only, from the board read; a merge
        # needs it, a sliver does not.
        nets: dict[tuple, Optional[str]] = {}
        block = None
        others: list = []
        copper: set[str] = set()
        if mode != "slivers":
            try:
                board = await asyncio.to_thread(read_live_board, board_path)
            except Exception as exc:  # noqa: BLE001 - reported to the caller
                return {"success": False, "error": f"board read failed: {exc}"}
            copper = {_norm_layer(n) for n in board.copper_layers()}
            for t in board.tracks:
                if t.comp:
                    others.append(cleanup.Piece(_norm_layer(t.layer), t.x1, t.y1,
                                                t.x2, t.y2, t.width, t.net))
                    continue
                key = (_norm_layer(t.layer),
                       frozenset(((round(t.x1, 2), round(t.y1, 2)),
                                  (round(t.x2, 2), round(t.y2, 2)))))
                # Two tracks on the same ends with different nets: not known.
                nets[key] = t.net if nets.get(key, t.net) == t.net else None
            found = cleanup.blockers(board)

            def block(layer, s):
                return found(names.get(layer, layer), s)
            names = {_norm_layer(n): n for n in board.copper_layers()}

        pieces = []
        for _ord, lyr, w, x1, y1, x2, y2 in dump.tracks:
            layer = _norm_layer(dump.layers.get(lyr, str(lyr)))
            ends = [v / COORD_PER_MIL for v in (x1, y1, x2, y2)]
            net: Optional[str] = ""
            if layer in copper:
                net = nets.get((layer, frozenset(((round(ends[0], 2), round(ends[1], 2)),
                                                  (round(ends[2], 2), round(ends[3], 2))))))
            pieces.append(cleanup.Piece(layer, *ends, w / COORD_PER_MIL, net))
        todo = cleanup.plan(pieces, mode, float(min_length_mils), block, others)
        out: dict[str, Any] = {
            "slivers_deleted": len(todo.slivers), "merged": todo.merged, "mode": mode,
            "tracks": len(pieces), "joints_kept": todo.kept_joints, "dry_run": dry_run}
        if not todo.slivers and not todo.merges:
            return out

        def key(t):
            return [t.x1, t.y1, t.x2, t.y2]
        geometry_map = {
            "tracks": [{"layer": t.layer, "width": t.width, "key": key(t), "new": new}
                       for t, new, _gone in todo.merges],
            "delete": [{"kind": "track", "layer": t.layer, "width": t.width, "key": key(t)}
                       for t in todo.slivers + [g for _t, _n, gone in todo.merges for g in gone]]}
        map_path = get_config().workspace_dir / "cleanup_tracks_map.json"
        map_path.write_text(json.dumps(geometry_map), encoding="utf-8")
        out["map"] = _map_summary(await pcb_apply_geometry_map(
            map_path=str(map_path), board_path=board_path, kinds="track",
            dry_run=dry_run, repour=False))
        return out

    @mcp.tool()
    async def pcb_unroute(
        expect_file: str,
        nets: Optional[list[str]] = None,
        include_locked: bool = False,
        checkpoint: bool = True,
    ) -> dict[str, Any]:
        """Take up the focused board's routing: its tracks, arcs and vias.

        Removes the free tracks and arcs on signal layers, and the free
        vias, that carry a net. Never removes a footprint's own copper,
        polygons or their hatching, dimensions, keepouts, or copper with
        no net (an antenna, a logo, a heat spreader): those are drawn,
        not routed. Locked routing stays unless ``include_locked``, since
        locking is how a designer keeps a route. Polygons are not
        repoured; ``pcb_repour_polygons`` does that.

        Refuses unless the focused board is ``expect_file``. With
        ``checkpoint`` (default), first snapshots the board's folder as it
        is ON DISK, so it can be restored with ``app_restore_checkpoint``;
        unsaved edits in the editor are not in it, so save first if there
        are any.

        For other selections of board copper, ``obj_delete`` (one filter
        or a list as ``items``) takes a board type with a filter, e.g.
        ``eTrackObject`` with ``Layer=TopLayer|InComponent=false``.

        Args:
            expect_file: full path of the board to un-route.
            nets: take up only these nets' routing. None takes every
                net's. A name that is not a net on the board refuses the
                whole call and nothing is removed.
            include_locked: take locked routing as well (default False).
            checkpoint: take a checkpoint first (default True).

        Returns:
            ``{"tracks", "arcs", "vias", "nets", "kept_locked", "failed",
            "checkpoint"}``: how many of each were removed, how many nets
            they were on, and how many locked primitives stayed. Or
            ``{"error": ...}``.
        """
        from pathlib import Path

        from ...layout.read_altium import _same_file

        if nets is not None and not nets:
            return {"error": "nets is empty; pass None to take up every net's routing"}
        bad = [n for n in (nets or []) if "," in n]
        if bad:
            return {"error": f"a net name with a comma cannot be sent: {bad}"}
        bridge = get_bridge()
        head = await bridge.send_command_async("pcb.get_layout_model", {"section": "board"},
                                                timeout=120.0)
        focused = str((head or {}).get("file", ""))
        if not _same_file(focused, expect_file):
            return {"error": f"the focused board is {focused or '(none)'}, not {expect_file}; "
                             "nothing was removed"}
        out: dict[str, Any] = {}
        if checkpoint:
            from ...checkpoint import CheckpointStore, take
            from ...config import get_config
            cp = CheckpointStore(get_config().workspace_dir / "checkpoints")
            info = await take(bridge, cp, Path(expect_file).parent, label="before pcb_unroute")
            out["checkpoint"] = info.summary()
        # The board's own spelling of its path, so the script's check
        # compares like with like.
        res = await bridge.send_command_async(
            "pcb.unroute",
            {"expect_file": focused, "nets": ",".join(nets or []),
             "include_locked": "true" if include_locked else "false"},
            timeout=600.0,
        )
        if isinstance(res, dict):
            out.update(res)
        return out

    @mcp.tool()
    async def pcb_renumber_pads(
        order: str = "lr_tb",
        start: int = 1,
        increment: int = 1,
        prefix: str = "",
    ) -> dict[str, Any]:
        """Renumber the current PcbLib footprint's pads in spatial order.

        Pads are sorted by position and numbered in sequence; rows and
        columns are banded by a small tolerance so a grid numbers cleanly.
        A pad's position is its copper centre, not its origin, so a custom
        pad numbers where it is drawn.
        Acts on the active PCB library's current footprint.

        Args:
            order: ``lr_tb`` (default) numbers rows top-to-bottom,
                left-to-right within a row; ``tb_lr`` numbers columns
                left-to-right, top-to-bottom within a column.
            start: First designator number (default 1).
            increment: Step between successive pads (default 1).
            prefix: Optional string prefixed to each number (e.g. ``A`` ->
                ``A1``, ``A2``).

        Returns:
            {"renumbered", "order", "mapping": [{old, new}, ...]} or an error.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.renumber_pads",
            {
                "order": order,
                "start": str(start),
                "increment": str(increment),
                "prefix": prefix,
            },
        )

    @mcp.tool()
    async def pcb_copy_tracks_radial(
        center_x: float,
        center_y: float,
        count: int,
        angle_step: Optional[float] = None,
    ) -> dict[str, Any]:
        """Array the selected tracks/arcs/vias radially about a center point.

        Replicates the current selection ``count - 1`` more times, each rotated
        a further ``angle_step`` degrees about ``(center_x, center_y)``.
        Copies are added unselected so the source set stays put.

        Args:
            center_x: Rotation-center X in mils.
            center_y: Rotation-center Y in mils.
            count: Total instances including the original (>= 2).
            angle_step: Degrees between instances. Defaults to ``360 / count``
                (a full even ring).

        Returns:
            {"copied", "count", "angle_step"} or an error.
        """
        bridge = get_bridge()
        args: dict[str, Any] = {
            "center_x": str(center_x),
            "center_y": str(center_y),
            "count": str(count),
        }
        if angle_step is not None:
            args["angle_step"] = str(angle_step)
        return await bridge.send_command_async("pcb.copy_tracks_radial", args)

    @mcp.tool()
    async def pcb_apply_geometry_map(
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
        """Move and reshape thousands of free primitives in ONE pass, from a
        JSON map of each object's CURRENT geometry and its new one.

        Use it past a few hundred objects, where obj_modify with items is
        slow.
        Each entry is matched to exactly one object within the tolerance;
        none, several, or one object named twice is reported, never
        guessed, and an object changed since the dump is left alone. Free
        primitives only (not in a component, pour or dimension): move
        components with pcb_move_components.

        The map (mils, absolute board coordinates)::

            {"tracks":   [{"layer", "width", "key": [x1,y1,x2,y2],
                           "new": [x1,y1,x2,y2], "new_width"?}],
             "arcs":     [{"layer", "width", "key": [cx,cy,r,start,end],
                           "new": [cx,cy,r,start,end], "new_width"?}],
             "vias":     [{"key": [x,y], "new": [x,y]}],
             "texts":    [{"layer", "key": [x,y,text], "new": [x,y,text?]}],
             "fills":    [{"layer", "key": [x1,y1,x2,y2], "new": [...]}],
             "regions":  [{"layer", "key": {"n", "first": [x,y], "holes"},
                           "contour": [[x,y],...], "holes": [[[x,y],...],...]}],
             "polygons": [{"layer", "key_first": [vx,vy], "segments": [seg]}],
             "board_outline": [seg] or {"segments": [seg]},
             "delete":   [{"kind": "track"|"arc", "layer", "width", "key"}
                          | {"kind": "region", "layer", "key": {"n", "first", "holes"}}
                          | {"kind": "via", "key": [x,y]}
                          | {"kind": "polygon", "layer", "key_first": [vx,vy]}],
             "create":   [{"kind": "track"|"arc", "layer", "width",
                           "geom": [x1,y1,x2,y2] | [cx,cy,r,start,end],
                           "net"?, "keepout"? (default true on KeepOutLayer), "stub"?}
                          | {"kind": "region", "layer", "contour": [[x,y],...],
                           "net"?, "teardrop"?, "keepout"?}
                          | {"kind": "via", "x", "y", "size", "hole", "net"?}
                          | {"kind": "polygon", "layer", "contour": [[x,y],...],
                           "net"?, "name"?, "order"?, "pour_over"? (true)}]}

        A seg is {"kind": 0, "vx", "vy"} (line) or {"kind": 1, "vx", "vy",
        "cx", "cy", "r", "sa", "ea"} (arc). Track ends match in either
        order. A region's outline and holes are replaced whole: any
        number of holes, each of any vertex count. Polygons match by layer and
        first vertex. A repour also deletes free regions lying in the pour,
        teardrops included, so create those after the last repour. ``components`` entries
        are counted and ignored. A delete is matched like a move (an
        object both moved and deleted is refused). Identical objects need
        one identical entry per copy; fewer entries than copies is
        ambiguous and deletes none. Creates are free, on
        the layer named, each with an optional ``net``; a net the board
        lacks creates nothing and is listed in ``apply.create_refused``
        with the map ``entry``. A via is a through via. A polygon pour is made but NOT poured: pour many
        with pcb_repour_polygons afterwards (small ones first); ``order``
        sets its pour index (``pour_order_off`` counts any that did not
        take). Copper fills that are rotated or not rectangular are best
        sent as regions. A created region takes, with ``teardrop``,
        Altium's teardrop flag. THIS IS THE BULK COPPER CREATE: one file,
        one transaction. A value past +/-214,748 mil (an arc's
        centre plus radius included) stops the whole apply before anything
        is sent, since Altium's coordinates cannot hold it; ``out_of_range``
        counts them per kind. Draw a near-straight arc as a line.

        Args:
            map_path: The JSON map.
            board_path: The .PcbDoc to change (required; refused unless
                that file is the board Altium opens).
            tolerance_mil: Allowed distance per coordinate and width.
            angle_tolerance_deg: The same for arc angles, modulo 360.
            dry_run: Dump and match only. Run this first.
            repour: Repour each reshaped polygon. False leaves pours for
                pcb_repour_polygons (small ones first, big hatched once).
            region_shape: For regions that carry shape segments (what
                Altium draws): "rebuild" (default) rewrites them from the
                new outline; "clear" drops them; "keep" leaves the OLD
                shape on screen.
            kinds: Dump only these kinds, comma-separated (track, arc,
                via, text, fill, region, polygon); empty is every kind.
                A map that edits one layer's tracks need not have the
                whole board dumped first.
            layer: Dump only these layers, comma-separated (any layer
                name, Mechanical17 and up included); empty is every layer.
                The apply pass walks the same kinds and layers, so
                entries outside them are unmatched, never applied
                elsewhere.
            nets: Dump only objects on these nets, comma-separated (an
                object with no net is left out).
            selected: Dump only selected objects.
            name: Dump only polygons of this name (exact, or a prefix
                ending in ``*``); other kinds are not affected.
            bounds: Dump only objects whose box touches this area,
                ``"x1,y1,x2,y2"``.
            nets, selected, name and bounds only decide what is written
            of the walk: the ordinals still count every walked object, so
            the apply pass needs nothing for them.

        Returns:
            {"board", "dry_run", "match": {kind: {entries, matched,
            unmatched, ambiguous, refused, samples?}}, "apply": {applied,
            stale, missing, region_readback_off, track_arc_readback_off,
            region_bbox_off, region_shapes_changed, deleted, created,
            create_failed, create_readback_off, teardrops_created,
            by_kind}}. Any nonzero ``*_off`` means something did not read
            back as written (a track's or arc's ends, radius or width
            included); ``by_kind.O.open`` 1 means the
            outline's closing vertex did not read back on its first. A dry run keyed on the new
            geometry shows what landed.
        """
        return await apply_geometry_map(
            map_path=map_path,
            board_path=board_path,
            tolerance_mil=tolerance_mil,
            angle_tolerance_deg=angle_tolerance_deg,
            dry_run=dry_run,
            repour=repour,
            region_shape=region_shape,
            kinds=kinds,
            layer=layer,
            nets=nets,
            selected=selected,
            name=name,
            bounds=bounds,
        )

    @mcp.tool()
    async def pcb_tidy_tracks(
        board_path: str,
        nets: Optional[list[str]] = None,
        layers: Optional[list[str]] = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Lay the board's free tracks again as the shortest clean 45/90 runs.

        Each run between fixed points (pads, vias, arcs, junctions, width
        changes) becomes the shortest octilinear path that turns 90 degrees
        or less, leaves and enters a surface pad from its centre along a pad
        axis, crosses no other pad of its net, keeps every join it had, and
        clears every other net, the board edge and keep-outs by the board's
        rules. A run is changed only when it gets shorter, or as short with
        fewer bends. The board's pcb_route_brief holds too: its areas,
        spacings and barriers, and each net's region and keep-outs. Footprint tracks and arcs are left as they are. Altium's
        own Gloss is pcb_gloss.

        Args:
            board_path: The .PcbDoc; refused if another board is focused.
            nets: Only these nets (default every net).
            layers: Only these copper layers (default every signal layer).
            dry_run: Work out and match the changes without writing them.

        Returns:
            ``gloss`` (runs, relaid, length and bends before and after,
            nets), ``removed`` and ``added`` track counts, and ``map``:
            what matched on the board and, when written, what was applied.
        """
        import asyncio
        import json

        from ...config import get_config
        from ...layout.read_altium import WrongBoard, read_live_board
        from ...layout.route.gloss import gloss

        try:
            board = await asyncio.to_thread(read_live_board, board_path)
        except WrongBoard as exc:
            return {"error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - reported to the caller
            return {"error": f"board read failed: {exc}"}
        # The board's routing brief holds here as it does for the router:
        # its spacings, barriers and areas, and each net's region and
        # keep-outs.
        from ...layout.route import brief as brief_mod
        brief = brief_mod.load(board_path)
        fences = {n: (e.region, e.keep_out) for n, e in brief.of.items()
                  if e.region or e.keep_out}
        before = list(board.tracks)
        report = await asyncio.to_thread(
            gloss, board, None, nets, layers, spacing=brief.spacing_pairs(board),
            barriers=brief.barrier_sides(board), areas=brief.areas, fences=fences)
        now = {id(t) for t in board.tracks}
        was = {id(t) for t in before}
        removed = [t for t in before if id(t) not in now]
        added = [t for t in board.tracks if id(t) not in was]
        told = report.as_dict()
        # A whole board's net names are a long list: the count and the first few.
        told["net_count"] = len(told["nets"])
        told["nets"] = told["nets"][:25]
        out: dict[str, Any] = {"gloss": told, "removed": len(removed),
                               "added": len(added)}
        if not removed:
            return {**out, "dry_run": dry_run}
        from ...layout.staircase import landed_stubs
        stubs = landed_stubs(added, board.pads, board.vias)
        create_rows = []
        for idx, t in enumerate(added):
            row: dict[str, Any] = {
                "kind": "track", "layer": t.layer, "width": t.width,
                "geom": [t.x1, t.y1, t.x2, t.y2], "net": t.net}
            if idx in stubs:
                row["stub"] = True
            create_rows.append(row)
        geometry_map = {
            "delete": [{"kind": "track", "layer": t.layer, "width": t.width,
                        "key": [t.x1, t.y1, t.x2, t.y2]} for t in removed],
            "create": create_rows}
        map_path = get_config().workspace_dir / "tidy_tracks_map.json"
        map_path.write_text(json.dumps(geometry_map), encoding="utf-8")
        out["map"] = _map_summary(await pcb_apply_geometry_map(
            map_path=str(map_path), board_path=board_path, kinds="track",
            dry_run=dry_run, repour=False))
        return out

    @mcp.tool()
    async def pcb_place_stitching_vias(
        net: str,
        x1_mils: float = 0,
        y1_mils: float = 0,
        x2_mils: float = 0,
        y2_mils: float = 0,
        spacing_mils: float = 50,
        via_size_mils: float = 30,
        via_hole_mils: float = 14,
        clearance_mils: float = 10,
        dry_run: bool = True,
        within_board: bool = True,
        edge_clearance_mils: float = 30,
        avoid_parts: bool = True,
    ) -> dict[str, Any]:
        """Place a grid of stitching vias on a named net.

        The grid covers the rectangle, or the whole board when no
        rectangle is given. With ``within_board`` (default) only grid
        points inside the board outline, at least ``edge_clearance_mils``
        from its edge, are tried, so a round or flanged board gets vias
        only on the board. A point is skipped when any pad or via (any
        net: no via in a pad), a part's 3D body (``avoid_parts``), or a
        track, arc or keep-out of another net lies within
        ``via_size_mils/2 + clearance_mils``; the rest get a through via
        on the net. Dry run by default: check ``placed`` and
        ``skipped``, then call again with ``dry_run=False``.

        Args:
            net: Target net (must already exist on the board).
            x1_mils, y1_mils, x2_mils, y2_mils: Inclusive rectangle for
                the grid; all zero (default) uses the board's extent.
            spacing_mils: Grid spacing (default 50).
            via_size_mils: Via pad diameter (default 30).
            via_hole_mils: Via drill diameter (default 14).
            clearance_mils: Min gap to a blocking primitive (default 10).
            dry_run: When True (default), only count would-be
                placements without mutating the board.
            within_board: Keep to the board outline (default True).
            edge_clearance_mils: Minimum distance from a via centre to
                the board edge when ``within_board`` (default 30).
            avoid_parts: Keep out from under every part's 3D body
                (default True). False stitches under bodies too, as under
                a QFN's thermal area.

        Returns:
            Dict with ``{net, dry_run, placed, skipped, spacing_mils,
            clearance_mils}``, plus ``outside_board`` (grid points left out).
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "net": net,
            "x1_mils": _mils(x1_mils),
            "y1_mils": _mils(y1_mils),
            "x2_mils": _mils(x2_mils),
            "y2_mils": _mils(y2_mils),
            "spacing_mils": _mils(spacing_mils),
            "via_size_mils": _mils(via_size_mils),
            "via_hole_mils": _mils(via_hole_mils),
            "clearance_mils": _mils(clearance_mils),
            "dry_run": "true" if dry_run else "false",
            "avoid_parts": "1" if avoid_parts else "0",
        }
        no_rect = not any((x1_mils, y1_mils, x2_mils, y2_mils))
        outside = 0
        if within_board or no_rect:
            outline = await bridge.send_command_async("pcb.get_board_outline", {})
            ring = _outline_ring(outline)
            if not ring:
                return {"success": False,
                        "error": "the board outline could not be read",
                        "outline": outline}
            if no_rect:
                xs = [p[0] for p in ring]
                ys = [p[1] for p in ring]
                x1_mils, y1_mils, x2_mils, y2_mils = min(xs), min(ys), max(xs), max(ys)
            grid = _grid_points(x1_mils, y1_mils, x2_mils, y2_mils, spacing_mils)
            inside = ([p for p in grid if _inside_ring(p, ring, edge_clearance_mils)]
                      if within_board else grid)
            outside = len(grid) - len(inside)
            if not inside:
                return {"net": net, "dry_run": dry_run, "placed": 0, "skipped": 0,
                        "outside_board": outside,
                        "note": "no grid point lies inside the board"}
            params["points"] = ";".join(f"{x},{y}" for x, y in inside)
        result = await bridge.send_command_async(
            "pcb.place_stitching_vias", params, timeout=120.0)
        if isinstance(result, dict):
            result["outside_board"] = outside
        return result

    @mcp.tool()
    async def pcb_apply_dnp_paste_exclusion(
        designators: Optional[list[str]] = None,
        restore: bool = False,
        dry_run: bool = False,
        use_current_variant: bool = False,
    ) -> dict[str, Any]:
        """Suppress stencil paste on Not-Fitted (DNP) components, so no
        paste lands on empty pads. Each surface pad gets a paste expansion
        of minus its larger size; through-hole pads are skipped.

        Apply with no ``designators`` uses the current variant's
        Not-Fitted list. RESTORE THE SAME LIST YOU APPLIED: restore
        refuses without ``designators``, because restoring from a
        different variant would silently leave a fitted part without
        paste. Pass back the ``items`` the apply returned.

        Args:
            designators: Components to treat (apply default: the current
                variant's Not-Fitted list; required for restore).
            restore: Remove the override so the design rules apply again.
            dry_run: Report what would change, change nothing (use first).
            use_current_variant: Let a restore with no designators use the
                current variant (you own that choice).

        Returns:
            ``restored``, ``components_requested`` vs
            ``components_matched``, ``pads_changed``,
            ``pads_skipped_through_hole``, ``items``; a dry run gives
            ``designators`` and ``source``; a refused restore gives
            {"ok": False, "reason"} and touches nothing.
        """
        bridge = get_bridge()

        source = "explicit"
        variant = ""
        names = [str(d).strip() for d in (designators or []) if str(d).strip()]

        # Refuse BEFORE asking the bridge anything. A restore that
        # resolves from whatever variant happens to be open is the one
        # way this tool can leave a fitted part with no paste, and the
        # result is indistinguishable from success.
        if restore and not names and not use_current_variant:
            return {
                "ok": False,
                "reason": (
                    "restore needs the designators that were excluded. "
                    "Resolving them from the variant open right now "
                    "would restore the wrong components if the variant "
                    "changed since the apply, leaving a fitted part "
                    "with no stencil aperture. Pass the designators "
                    "from the apply reply's 'items', or set "
                    "use_current_variant=True to accept that risk "
                    "deliberately."
                ),
            }

        if not names:
            source = "variant_not_fitted"
            found = await bridge.send_command_async(
                "audit.variant_not_fitted", {})
            items = (found or {}).get("items") or []
            names = [str(i.get("designator", "")).strip()
                     for i in items if isinstance(i, dict)]
            names = [n for n in names if n]
            variant = str((found or {}).get("variant", ""))
            if not names:
                return {
                    "ok": True,
                    "components_matched": 0,
                    "pads_changed": 0,
                    "source": source,
                    "variant": (found or {}).get("variant", ""),
                    "note": "no Not-Fitted components in the current "
                            "variant; nothing to exclude",
                }

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "restore": restore,
                "source": source,
                "variant": variant,
                "designators": names,
                "note": "nothing was changed; re-run with dry_run=False "
                        "to apply",
            }

        # The designator list rides ONE field, so a designator containing
        # the separator would silently split into two names and treat a
        # component nobody asked for. This used to STRIP the separator,
        # which prevents the split but can produce a DIFFERENT valid
        # name: 'R|1' became 'R1', a real component, whose paste this
        # tool then changes. Refusing tells the caller what happened.
        bad = [n for n in names if "|" in payload_safe(n)]
        if bad:
            return {"ok": False, "reason":
                    f"designators {bad} contain '|', which is the "
                    "wire-format separator; stripping it could target a "
                    "different real component, so the call is refused"}
        safe = [s for s in (payload_safe(n) for n in names) if s]
        result = await bridge.send_command_async(
            "pcb.apply_dnp_paste_exclusion",
            {
                "designators": "|".join(safe),
                "restore": "true" if restore else "false",
            },
        )
        # Report WHERE the list came from. An apply and a later restore
        # that resolved against different variants is the failure mode
        # that leaves a fitted part with no paste, and without these two
        # keys the two replies are indistinguishable.
        if isinstance(result, dict):
            result.setdefault("source", source)
            if variant:
                result.setdefault("variant", variant)
        return result

    @mcp.tool()
    async def pcb_place_via_array(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        pitch: float = 50,
        net: str = "",
        size: float = 30,
        hole_size: float = 12,
        low_layer: str = "TopLayer",
        high_layer: str = "BottomLayer",
    ) -> dict[str, Any]:
        """Stitch vias in a regular grid across a rectangle.

        Typical use: GND stitching between top and bottom layer copper
        pours. Places vias at every (pitch × pitch) grid intersection
        inside the rectangle.

        Args:
            x1: First corner X in mils
            y1: First corner Y in mils
            x2: Opposite corner X in mils
            y2: Opposite corner Y in mils
            pitch: Grid spacing in mils (default 50)
            net: Net to assign (typically "GND"; empty = no net)
            size: Via pad diameter in mils (default 30)
            hole_size: Drill hole diameter in mils (default 12)
            low_layer: Start layer (default "TopLayer")
            high_layer: End layer (default "BottomLayer")

        Returns:
            Dictionary with count of vias placed and rectangle/pitch echo
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.place_via_array",
            {
                "x1": _mils(x1),
                "y1": _mils(y1),
                "x2": _mils(x2),
                "y2": _mils(y2),
                "pitch": _mils(pitch),
                "net": net,
                "size": _mils(size),
                "hole_size": _mils(hole_size),
                "low_layer": low_layer,
                "high_layer": high_layer,
            },
        )
        return result

    @mcp.tool()
    async def pcb_place_via(
        x: float,
        y: float,
        net: str = "",
        size: float = 50,
        hole_size: float = 28,
        low_layer: str = "TopLayer",
        high_layer: str = "BottomLayer",
        size_mm: float | None = None,
        hole_size_mm: float | None = None,
    ) -> dict[str, Any]:
        """Place a via at specific coordinates on the active PCB.

        Sizes take fractions of a mil, or millimetres through ``size_mm``
        and ``hole_size_mm``. A hole as wide as the pad is refused.

        Args:
            x: Via X position in mils
            y: Via Y position in mils
            net: Net name to assign (optional, empty = no net)
            size: Via pad diameter in mils (default 50)
            hole_size: Drill hole diameter in mils (default 28)
            low_layer: Start layer (default "TopLayer")
            high_layer: End layer (default "BottomLayer")
            size_mm: pad diameter in mm, used instead of ``size``
            hole_size_mm: hole diameter in mm, used instead of
                ``hole_size``

        Returns:
            Dictionary with placed via position and size (mils)
        """
        if size_mm is not None:
            size = float(size_mm) * MILS_PER_MM
        if hole_size_mm is not None:
            hole_size = float(hole_size_mm) * MILS_PER_MM
        bridge = get_bridge()
        params: dict[str, Any] = {
            "x": _mils(x),
            "y": _mils(y),
            "size": _mils(size),
            "hole_size": _mils(hole_size),
            "low_layer": low_layer,
            "high_layer": high_layer,
        }
        if net:
            params["net"] = net
        result = await bridge.send_command_async("pcb.place_via", params)
        return result

    @mcp.tool()
    async def pcb_place_tracks(
        tracks: Optional[list[dict[str, Any]]] = None,
        board_path: str = "",
        file: str = "",
    ) -> dict[str, Any]:
        """Place many track segments on the active PCB in ONE IPC round-trip.

        One Altium transaction for the whole list. Past a few hundred,
        pass ``file`` instead, or create them with pcb_apply_geometry_map.

        Args:
            tracks: List of track dicts. Each dict supports:
                x1, y1, x2, y2 (required, in the session's unit,
                length_units; decimals are kept)
                width (the session's unit, default 10 mil; decimals are
                kept, so a 0.1 mm rule stays 0.1 mm), layer (default "TopLayer"; "current" =
                the editor's current layer, see pcb_layer_view),
                net_name (optional, empty = no net; a net the board does
                not have skips the track), stub (true marks a track
                shorter than its width as a real stub into a pad or via)
            board_path: The board to place on, taken by its path and
                refused when it is not open; empty acts on the board in
                front, which another session can change between calls.
            file: A JSON file holding the same list, or an object with it
                under "tracks"; in place of tracks.

            Example:
                [
                  {"x1": 5010, "y1": 4785, "x2": 5070, "y2": 4785,
                   "width": 10, "net_name": "NetC8_2"},
                  {"x1": 5070, "y1": 4785, "x2": 5070, "y2": 4862,
                   "width": 10, "net_name": "NetC8_2"},
                ]

        Returns:
            Dictionary with "placed" and "failed" counts, "zero_length"
            (tracks not placed because both ends are the same point),
            "unknown_layers" and "unknown_nets" naming what did not
            resolve, and, when any track took "current", "current_layer"
            and "on_current_layer". Nothing is placed, with error
            STAIRCASE_TRACKS or SHORT_TRACKS, when the tracks on a net
            hold a run drawn as a chain of tiny steps, or a track shorter
            than its own width that is not marked a stub.
        """
        tracks, refusal = items_from_file(tracks, file, "tracks")
        if refusal:
            return refusal
        from ...layout import staircase
        # Routing is judged by its shape; a drawing with no net (a curve
        # on the overlay, a dot) is not.
        routed = [t for t in tracks if str(t.get("net_name") or "").strip()]
        stairs = staircase.find(routed)
        if stairs["staircase_count"]:
            return staircase.refusal(stairs, "The list")
        shorts = staircase.short(routed)
        if shorts["short_track_count"]:
            return staircase.short_refusal(shorts, "The list")
        parts = []
        for t in tracks:
            x1 = _mils(t["x1"])
            y1 = _mils(t["y1"])
            x2 = _mils(t["x2"])
            y2 = _mils(t["y2"])
            width = _mils(t.get("width", 10))
            layer = str(t.get("layer", "TopLayer"))
            net = str(t.get("net_name", ""))
            parts.append(f"{x1},{y1},{x2},{y2},{width},{layer},{net}")
        bridge = get_bridge()
        params = {"tracks": "|".join(parts)}
        if board_path:
            params["board_path"] = board_path
        return await bridge.send_command_async("pcb.place_tracks", params)

    @mcp.tool()
    async def pcb_place_vias(
        vias: Optional[list[dict[str, Any]]] = None,
        board_path: str = "",
        file: str = "",
    ) -> dict[str, Any]:
        """Place many vias on the active PCB in ONE IPC round-trip.

        One Altium transaction for the whole list; a list of one places
        a single via. Coordinates and sizes keep their decimals. Past a
        few hundred, pass ``file`` instead, or use pcb_apply_geometry_map.

        Args:
            vias: List of via dicts. Each dict supports:
                x, y (required, mils), size (default 50), hole_size
                (default 28), low_layer (default "TopLayer"), high_layer
                (default "BottomLayer"), net (optional, empty = no net);
                size_mm and hole_size_mm in place of size and hole_size
            board_path: The board to place on, taken by its path and
                refused when it is not open; empty acts on the board in
                front, which another session can change between calls.
            file: A JSON file holding the same list, or an object with it
                under "vias"; in place of vias.

        Returns:
            Dictionary with "placed" and "failed" counts, "unknown_layers"
            naming any layer pair and "unknown_nets" any net that did not
            resolve; a via on an unknown net is not placed. Error BAD_VIA,
            with nothing placed, when an entry has a key that is not read
            or a hole that is not smaller than its pad.
        """
        vias, refusal = items_from_file(vias, file, "vias")
        if refusal:
            return refusal
        parts = []
        known = {"x", "y", "size", "hole_size", "size_mm", "hole_size_mm",
                 "low_layer", "high_layer", "net"}
        for n, v in enumerate(vias):
            strange = sorted(set(v) - known)
            if strange:
                return {"success": False, "error": "BAD_VIA",
                        "reason": f"via {n} has {', '.join(strange)}, which is not read; a "
                                  f"via takes {', '.join(sorted(known))}. Nothing was placed."}
            size = v.get("size", 50)
            hole = v.get("hole_size", 28)
            if v.get("size_mm") is not None:
                size = float(v["size_mm"]) * MILS_PER_MM
            if v.get("hole_size_mm") is not None:
                hole = float(v["hole_size_mm"]) * MILS_PER_MM
            try:
                sized = 0 < float(hole) < float(size)
            except (TypeError, ValueError):
                sized = False
            if not sized:
                return {"success": False, "error": "BAD_VIA",
                        "reason": f"via {n} has size {size} and hole {hole}: the hole must "
                                  "be above 0 and smaller than the pad. Nothing was placed."}
            parts.append(",".join([
                _mils(v["x"]), _mils(v["y"]),
                _mils(size), _mils(hole),
                str(v.get("low_layer", "TopLayer")),
                str(v.get("high_layer", "BottomLayer")),
                str(v.get("net", "")),
            ]))
        bridge = get_bridge()
        params = {"vias": "|".join(parts)}
        if board_path:
            params["board_path"] = board_path
        return await bridge.send_command_async("pcb.place_vias", params)

    @mcp.tool()
    async def pcb_place_arc(
        x_center: float,
        y_center: float,
        radius: float,
        start_angle: float = 0,
        end_angle: float = 360,
        width: float = 10,
        layer: str = "TopLayer",
        keepout: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Place an arc on the active PCB.

        Creates a circular arc segment defined by center, radius, and
        angular range. For many arcs ``pcb_place_arcs`` takes the list
        and resolves each layer and net once.

        Args:
            x_center: Arc center X position in mils
            y_center: Arc center Y position in mils
            radius: Arc radius in mils
            start_angle: Start angle in degrees (default 0)
            end_angle: End angle in degrees (default 360 = full circle)
            width: Arc line width in mils (default 10)
            layer: PCB layer name (default "TopLayer")
            keepout: Mark the arc a keep-out, which routing and pours
                keep clear of. Omitted: on for "KeepOutLayer", off
                elsewhere; True on a copper layer keeps that layer
                clear only.

        Returns:
            Dictionary with placed arc geometry, layer and ``keepout``
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "x_center": str(x_center),
            "y_center": str(y_center),
            "radius": str(radius),
            "start_angle": str(start_angle),
            "end_angle": str(end_angle),
            "width": str(width),
            "layer": layer,
        }
        if keepout is not None:
            params["keepout"] = "1" if keepout else "0"
        result = await bridge.send_command_async("pcb.place_arc", params)
        return result

    @mcp.tool()
    async def pcb_place_arcs(
        arcs: list[dict[str, Any]],
        width: float = 10,
        layer: str = "",
        net: str = "",
        keepout: Optional[bool] = None,
        board_path: str = "",
    ) -> dict[str, Any]:
        """Place many arcs on the active PCB in ONE call and one Altium edit.

        Each layer and net name is looked up once for the whole list. Mils,
        decimals kept.

        Args:
            arcs: List of arc dicts. Each dict supports:
                x_center, y_center, radius (required),
                start_angle (default 0), end_angle (default 360),
                and optionally its own width, layer, net, keepout
            width: Line width for every arc that gives none (default 10)
            layer: Layer for every arc that gives none (default
                "TopLayer"). "current" = the editor's CURRENT layer, set
                with pcb_layer_view current_layer; it is read once per call
                and named in the reply, since a click on another layer tab
                between calls moves it.
            net: Net for every arc that gives none (empty = no net); an
                arc on a net the board does not have is skipped
            keepout: Mark the arcs keep-outs. Omitted: on for
                "KeepOutLayer", off elsewhere.
            board_path: The board to place on, taken by its path and
                refused when it is not open; empty acts on the board in
                front, which another session can change between calls.

        Returns:
            "placed" and "failed" counts, "bad_geometry" (radius not above
            0 or a negative width), "unknown_layers" and "unknown_nets";
            "current_layer" / "on_current_layer" when arcs went there.
        """
        parts = []
        for a in arcs:
            own_keep = a.get("keepout")
            parts.append(",".join([
                _mils(a["x_center"]), _mils(a["y_center"]), _mils(a["radius"]),
                _angle_text(a.get("start_angle", 0)),
                _angle_text(a.get("end_angle", 360)),
                _mils(a["width"]) if a.get("width") is not None else "",
                _list_field(a.get("layer", ""), "layer"),
                _list_field(a.get("net", ""), "net"),
                "" if own_keep is None else ("1" if own_keep else "0"),
            ]))
        params: dict[str, Any] = {"arcs": "|".join(parts),
                                  "width": _mils(width)}
        if layer:
            params["layer"] = _list_field(layer, "layer")
        if net:
            params["net"] = _list_field(net, "net")
        if keepout is not None:
            params["keepout"] = "1" if keepout else "0"
        if board_path:
            params["board_path"] = board_path
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.place_arcs", params)

    @mcp.tool()
    async def pcb_place_pads(
        pads: list[dict[str, Any]],
        shape: str = "round",
        x_size: Optional[float] = None,
        y_size: Optional[float] = None,
        corner_radius: int = 25,
        hole_size: float = 0,
        hole_length: float = 0,
        hole_rotation: float = 0,
        plated: bool = True,
        mask_expansion: Optional[float] = None,
        paste_expansion: Optional[float] = None,
        layer: str = "",
        net: str = "",
        units: str = "mil",
        board_path: str = "",
    ) -> dict[str, Any]:
        """Place many free pads that are all ONE pad, moved, turned and
        named, in ONE call and one Altium edit.

        The pad is described once by the arguments; each item of ``pads``
        only says where it goes. Use for pad arrays, test point rows,
        fiducials, mounting holes.

        Args:
            pads: List of dicts: x, y (required), rotation (degrees,
                default 0), name, and optionally its own layer and net
            shape: "round" (default) / "rect" / "oct" / "roundrect";
                "rectangular", "octagonal", "rounded_rectangular" taken too
            x_size, y_size: Pad size (default 60 mil)
            corner_radius: roundrect corner, percent of half the shorter
                side (default 25)
            hole_size: Drill (0 = SMD). A pad with a hole goes on
                MultiLayer.
            hole_length: Slot length; above hole_size the hole is a slot
                along the pad's X, turned by hole_rotation
            plated: False for a non-plated hole
            mask_expansion, paste_expansion: Manual solder / paste mask
                expansion (omitted = the board's rules)
            layer: Copper layer of an SMD pad (default "TopLayer").
                "current" = the editor's CURRENT layer, read once and named
                in the reply.
            net: Net for every pad that gives none; a pad on a net the
                board does not have is skipped
            units: "mil" (default) or "mm" for every length
            board_path: The board to place on, taken by its path and
                refused when it is not open; empty acts on the board in
                front, which another session can change between calls.

        Returns:
            "placed", "failed", "total", "slots", "unplated",
            "expansions", "property_failures", "unknown_layers",
            "unknown_nets"; "current_layer" / "on_current_layer" when pads
            went there.
        """
        if normalise_units(units) is None:
            return {"error": f"units must be 'mil' or 'mm', not {units!r}"}
        rows = []
        for p in pads:
            rows.append(",".join([
                format_length(p["x"]), format_length(p["y"]),
                _angle_text(p.get("rotation", 0)),
                _list_field(p.get("name", ""), "name"),
                _list_field(p.get("layer", ""), "layer"),
                _list_field(p.get("net", ""), "net"),
            ]))
        params: dict[str, Any] = {
            "pads": "|".join(rows),
            "shape": shape,
            "x_size": format_length(
                length_in(units, 60) if x_size is None else x_size),
            "y_size": format_length(
                length_in(units, 60) if y_size is None else y_size),
            "corner_radius": str(int(corner_radius)),
            "hole_size": format_length(hole_size),
        }
        if hole_length:
            params["hole_length"] = format_length(hole_length)
            params["hole_rotation"] = _angle_text(hole_rotation)
        if not plated:
            params["plated"] = "false"
        if mask_expansion is not None:
            params["mask_expansion"] = format_length(mask_expansion)
        if paste_expansion is not None:
            params["paste_expansion"] = format_length(paste_expansion)
        if layer:
            params["layer"] = _list_field(layer, "layer")
        if net:
            params["net"] = _list_field(net, "net")
        if normalise_units(units) == "mm":
            params["units"] = "mm"
        if board_path:
            params["board_path"] = board_path
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.place_pads", params)

    @mcp.tool()
    async def pcb_place_custom_pads(
        pads: list[dict[str, Any]],
        units: str = "mil",
        board_path: str = "",
    ) -> dict[str, Any]:
        """Place free pads on a board whose copper is an outline (Altium's
        custom pad shape), in ONE call and one Altium edit. The same pads
        lib_add_footprint_pads makes with shape "custom", on a board.

        Args:
            pads: List of dicts, each with:
                - outline (required): board points as in
                  lib_add_footprint_regions, [x, y] or [x, y, sweep] for
                  an arc edge. An outline of plain corners is rounded
                  with corner_radius_length (every convex corner) and
                  inside_radius (every concave one), both lengths.
                - x, y: the pad's anchor, where a track is routed to; it
                  must lie inside the copper (default: a point well
                  inside it, also for a U or L whose box middle is not)
                - name (or designator), net (one the board does not have
                  skips the pad and is named in ``unknown_nets``)
                - layer: SMD side, "TopLayer" (default) or "BottomLayer"
                - hole_size: a thru-hole pad on the multi-layer, the hole
                  at the anchor and inside the copper
            units: "mil" (default) or "mm" for every length, kept exact.
            board_path: The board to place on, taken by its path and
                refused when it is not open; empty acts on the board in
                front, which another session can change between calls.

        Returns:
            "added", "failed", "custom" (pads read back holding the
            shape), "unknown_layers", "unknown_nets", and per pad in
            ``pads`` its designator, custom, layer, hole, net and
            ``arc_edges``, the arc edges its shape kept (-1 unread).
        """
        if normalise_units(units) is None:
            return {"error": f"units must be 'mil' or 'mm', not {units!r}"}
        if not pads:
            return {"ok": False, "reason": "pads is empty", "added": 0}
        payload, problems = _custom_pads_payload(pads, board=True)
        if problems:
            return {"ok": False, "reason": "; ".join(problems), "added": 0,
                    "total": len(pads)}
        params: dict[str, Any] = {"pads": payload}
        if normalise_units(units) == "mm":
            params["units"] = "mm"
        if board_path:
            params["board_path"] = board_path
        return await get_bridge().send_command_async("pcb.place_custom_pads", params)

    @mcp.tool()
    async def pcb_get_vias(net: str = "", offset: int = 0, limit: int = 0) -> dict[str, Any]:
        """Get the vias on the active PCB board.

        Returns via position, pad size, hole size, net assignment, and
        start/end layer. Positions are absolute (not from the board origin).

        Args:
            net: Only this net's vias (exact name). Empty is every via.
                Every via is still looked at; ``obj_query("eViaObject",
                ..., filter="Net=GND")`` reads only the net's own.
            offset, limit: Page a large board; limit 0 returns every match.

        Returns:
            Dictionary with "vias" array (each with x, y, size, hole_size,
            net, low_layer, high_layer), "count" (every via that matches),
            "returned" (on this page), "offset" and "more".
        """
        if offset < 0 or limit < 0:
            return {"ok": False, "reason": "offset and limit are 0 or more"}
        ask: dict[str, Any] = {}
        if net:
            ask["net"] = net
        if offset:
            ask["offset"] = str(offset)
        if limit:
            ask["limit"] = str(limit)
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_vias", ask)
        return result

    @mcp.tool()
    async def pcb_set_via_tenting(
        points: Optional[list[dict[str, float]]] = None,
        net: str = "",
        top: Optional[bool] = None,
        bottom: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Set a board via's own Tenting Top / Bottom flags.

        Tenting holds only on a manual solder mask expansion, so a
        rule-driven via is switched to a manual mask at the values it
        already has (``mask_made_manual``). Every flag is read back. Vias inside
        footprints are skipped: use ``lib_set_via_properties`` in the
        PcbLib.

        Args:
            points: ``[{x, y}]`` in the session's unit (length_units);
                each picks the via whose pad
                covers that point (nearest centre wins).
            net: Without points, every free via on this net; with points,
                only vias on this net are considered.
            top, bottom: True tents that side, False opens it; leave one
                out to keep it as it is.

        Returns:
            ``matched``, ``changed``, ``failed``, ``points_without_a_via``,
            ``footprint_vias_skipped`` and ``vias`` [{x_mils, y_mils, net,
            tenting_top, tenting_bottom, mask_made_manual, ok}].
        """
        if top is None and bottom is None:
            return {"ok": False, "reason": "top and/or bottom say what to set"}
        if not points and not net.strip():
            return {"ok": False, "reason": "points or net say which vias"}
        params: dict[str, Any] = {}
        if points:
            try:
                params["points"] = ";".join(
                    f"{float(p['x'])},{float(p['y'])}" for p in points)
            except (KeyError, TypeError, ValueError):
                return {"ok": False, "reason": "each point is {x, y}"}
        if net.strip():
            params["net"] = net.strip()
        if top is not None:
            params["top"] = "true" if top else "false"
        if bottom is not None:
            params["bottom"] = "true" if bottom else "false"
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.set_via_tenting", params)

    @mcp.tool()
    async def pcb_get_pad_properties(
        net: str = "",
        designator: str = "",
    ) -> dict[str, Any]:
        """Get detailed pad information filtered by net or component.

        Returns pad shape, size, hole, thermal relief, and solder/paste
        mask expansion details. Provide at least one filter (net or
        designator) to avoid returning all pads on the board. AT MOST 500
        pads come back, with nothing to say more were left, and every pad
        is looked at: for one part ``pcb_get_component_pads``; for one net
        ``obj_query("ePadObject", ..., filter="Net=GND")``.

        Args:
            net: Filter by net name (e.g., "GND", "VCC"). Optional.
            designator: Filter by component designator (e.g., "U1"). Optional.

        Returns:
            Dictionary with "pads" array (each with name, component, x, y,
            net, layer, shape, top_x_size, top_y_size, hole_size, rotation,
            is_smd, solder_mask_expansion, solder_mask_bottom_expansion,
            solder_mask_separate, paste_mask_expansion) and "count".
            solder_mask_expansion is the TOP side when
            solder_mask_separate is true and both sides when it is false;
            the bottom value is stored either way and takes effect once
            the sides are unlinked. Expansions read 0 when the pad follows
            the board's rule.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if net:
            params["net"] = net
        if designator:
            params["designator"] = designator
        result = await bridge.send_command_async("pcb.get_pad_properties", params)
        return result

    @mcp.tool()
    async def pcb_set_track_width(
        net_name: str,
        width_mils: float,
    ) -> dict[str, Any]:
        """Modify track width for all tracks on a specific net.

        Changes the width of every routed track segment assigned to
        the given net. Useful for adjusting power or signal trace widths.
        Tracks only: arcs keep their width (``obj_modify`` on eArcObject
        with ``Net=``). Footprint, pour and dimension tracks are left.

        Args:
            net_name: Name of the net whose tracks to modify (e.g., "VCC")
            width_mils: New track width in mils (e.g., 10, 20, 50)

        Returns:
            Dictionary with net_name, width_mils, and tracks_modified count
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.set_track_width",
            {"net_name": net_name, "width_mils": str(width_mils)},
        )
        return result

    @mcp.tool()
    async def pcb_get_copper(
        kinds: str = "",
        layer: str = "",
        selected: bool = False,
        offset: int = 0,
        limit: int = 1500,
    ) -> dict[str, Any]:
        """Read the board's tracks, arcs, vias, regions, fills and pours with
        their geometry, a page at a time. Pours carry their outline in
        ``pts`` (``[x, y]`` per vertex, ``[x, y, cx, cy, r, a1, a2]`` where
        the edge is an arc). Unlike the other tools, lengths here are in
        Altium's internal units: divide by ``coord_per_mil`` in the reply
        (``coord_per_mm`` in a mm session).
        ``v`` is, per kind: track ``[x1, y1, x2, y2, width]``; arc ``[cx,
        cy, r, a1, a2, width]``; via ``[x, y, size, hole]`` with ``low``,
        ``high``, ``sizes`` per layer and its mask; fill ``[x1, y1, x2,
        y2, rotation]``. ``in_polygon``, ``pour`` and ``pour_net`` name the
        pour a piece was poured by.

        The fast bulk board reader: one layer of one kind reads in a
        second or two, where all copper of a busy board takes minutes.
        Narrow it with kinds and layer; every page walks the board again.

        Args:
            kinds: Comma list of track, arc, via, region, fill, polygon;
                read in that order. Empty reads every kind in one pass. An
                unknown kind is refused (BAD_KINDS).
            layer: One layer name, Mechanical17 and up included. Unknown is
                refused (UNKNOWN_LAYER) with the board's layer names.
            selected: Only the selected objects; offset and limit page
                through the selection.
            offset, limit: Paging; ``more`` says whether another page is
                left.

        Returns:
            ``copper`` (one entry per object: ``k`` its kind, ``layer``,
            ``net``, ``comp``, ``keepout`` and its geometry), ``offset``,
            ``count`` and ``more``.
        """
        if offset < 0 or limit <= 0:
            return {"ok": False, "reason": "offset is 0 or more and limit more than 0"}
        ask = {"section": "copper", "offset": str(offset), "limit": str(limit)}
        if kinds.strip():
            ask["kinds"] = kinds.strip()
        if layer.strip():
            ask["layer"] = layer.strip()
        if selected:
            ask["selected"] = "true"
        return await get_bridge().send_command_async("pcb.get_layout_model", ask)

    @mcp.tool()
    async def pcb_place_pad(
        x: float,
        y: float,
        name: str = "",
        net: str = "",
        shape: str = "round",
        x_size: Optional[float] = None,
        y_size: Optional[float] = None,
        hole_size: float = 0,
        layer: str = "TopLayer",
        units: str = "mil",
    ) -> dict[str, Any]:
        """Place a standalone pad on the active PCB.

        Not part of any component. Use for fiducials, test points,
        mounting holes. Set hole_size=0 for surface-mount pads,
        nonzero for through-hole. For many pads ``pcb_place_pads``
        takes the list and resolves each layer and net once.

        Args:
            x, y: Position in mils
            name: Pad designator / label (optional)
            net: Net to connect to (optional); one the board does not
                have is refused and nothing is placed
            shape: "round" (default) / "rect" / "oct", or spelled out as
                the library tools take them ("rectangular", "octagonal").
                Any other word is refused.
            x_size, y_size: Pad dimensions (default 60 mil)
            hole_size: Drill diameter (0 = SMD)
            layer: Copper layer (default "TopLayer")
            units: "mil" (default) or "mm", for the position and every
                size, kept exact rather than rounded to whole mils.

        Returns:
            Dictionary confirming pad placement
        """
        if normalise_units(units) is None:
            return {"error": f"units must be 'mil' or 'mm', not {units!r}"}
        params: dict[str, Any] = {
            "x": format_length(x),
            "y": format_length(y),
            "name": name,
            "net": net,
            "shape": shape,
            "x_size": format_length(
                length_in(units, 60) if x_size is None else x_size),
            "y_size": format_length(
                length_in(units, 60) if y_size is None else y_size),
            "hole_size": format_length(hole_size),
            "layer": layer,
        }
        if normalise_units(units) == "mm":
            params["units"] = "mm"
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.place_pad", params)
        return result
