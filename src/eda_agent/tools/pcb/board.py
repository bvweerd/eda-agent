# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Board

Part of the pcb tools; see the package docstring.
"""

from __future__ import annotations

import math
from typing import Any

from ...bridge import get_bridge
from ..library import _mils
from . import _encode_bindings_param, _outline_vertices, derive_netlist_build, parse_tabular_netlist


def register(mcp):
    """Register these 8 pcb tools."""

    @mcp.tool()
    async def pcb_build_from_project(
        netlist_csv_path: str = "",
    ) -> dict[str, Any]:
        """Build the PCB's net set and pad connectivity from the netlist.

        The scripted stand-in for the ECO's netlist transfer: creates the
        missing nets and binds every pad from the compiled netlist, in two
        calls. It does NOT place footprints: place parts with
        `pcb_place_components` first, then run this, then check with
        `proj_compare_sch_pcb`.

        Args:
            netlist_csv_path: Optional path to a tabular netlist CSV
                written by ``proj_export_netlist(net_format="tabular")``
                (``component,pin,pin_name,net`` rows). Empty (default) =
                pull the compiled netlist from the open project directly.

        Returns:
            Dict with ``components`` (distinct designators in the
            netlist), ``nets_created``, ``nets_existing``, ``pads_bound``,
            ``failed``, plus the ``missing_components`` /
            ``missing_pads`` / ``missing_nets`` lists from the bind step.
        """
        from pathlib import Path

        if netlist_csv_path:
            p = Path(netlist_csv_path)
            if not p.is_file():
                return {"error": f"netlist CSV not found: {netlist_csv_path}", "pads_bound": 0}
            parsed = parse_tabular_netlist(p.read_text(encoding="utf-8-sig"))
            if not parsed["ok"]:
                return {"error": parsed["reason"], "pads_bound": 0}
            nodes = parsed["nodes"]
        else:
            bridge = get_bridge()
            data = await bridge.send_command_async("project.get_nets", {"limit": "100000"})
            pins = data.get("pins", []) if isinstance(data, dict) else []
            nodes = []
            for pin_rec in pins:
                comp = str(pin_rec.get("component", "")).strip()
                pin = str(pin_rec.get("pin", "")).strip()
                pin_name = str(pin_rec.get("pin_name", "")).strip()
                net = str(pin_rec.get("net", "")).strip()
                if comp and pin and net:
                    nodes.append((comp, pin, pin_name, net))

        if not nodes:
            return {
                "error": "netlist has no pin-net nodes (is the "
                "project compiled / the CSV non-empty?)",
                "pads_bound": 0,
            }

        work = derive_netlist_build(nodes)
        bridge = get_bridge()
        net_result = await bridge.send_command_async(
            "pcb.create_nets_from_list", {"nets": "|".join(work["nets"])}
        )
        bind_result = await bridge.send_command_async(
            "pcb.bind_pad_nets",
            {"bindings": _encode_bindings_param(work["bindings"])},
        )
        return {
            "components": len(work["components"]),
            "nets_created": net_result.get("created", 0),
            "nets_existing": net_result.get("existing", 0),
            "pads_bound": bind_result.get("bound", 0),
            "failed": bind_result.get("failed", 0),
            "missing_components": bind_result.get("missing_components", []),
            "missing_pads": bind_result.get("missing_pads", []),
            "missing_nets": bind_result.get("missing_nets", []),
        }

    @mcp.tool()
    async def pcb_auto_size_board_outline(margin_mils: float = 100) -> dict[str, Any]:
        """Fit the board outline around the embedded-board array(s) plus a margin.

        Use after `pcb_panelize` (or any embedded-board layout) to size the
        panel outline to its content. Unions the embedded boards' extents, adds
        `margin_mils` on every side, and converts the result to the board
        outline.

        Args:
            margin_mils: border added on each side (default 100).

        Returns:
            {"width_mils", "height_mils"}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.auto_size_board_outline", {"margin_mils": margin_mils}
        )

    @mcp.tool()
    async def pcb_get_differential_pairs() -> dict[str, Any]:
        """Enumerate every ``IPCB_DifferentialPair`` on the active PCB
        and report each pair's two halves with length skew.

        Compare ``skew_mils`` with the limit in the interface's own
        specification or the part's datasheet. One row per pair:
          - ``name``: pair name (e.g. ``"USB_DATA"`` if the SCH had
            ``.DiffPair`` directives ``USB_DATA_P`` / ``USB_DATA_N``)
          - ``positive_net`` / ``negative_net``: the two member nets
          - ``pos_length_mils`` / ``neg_length_mils``: summed track +
            arc length for each half (signal layers only)
          - ``skew_mils``: absolute difference
          - ``both_routed``: false means a half is unrouted and the
            lengths mean little

        Returns:
            Dict with ``{count, pairs: [...]}``.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.get_differential_pairs",
            {},
            timeout=30.0,
        )

    @mcp.tool()
    async def pcb_object_outline(
        expansion: float = 0, layer: str = "", limit: int = 200
    ) -> dict[str, Any]:
        """The outline of each SELECTED board object, grown by a clearance.

        Altium's own outline of the object's copper on one layer: a pad or
        via by its shape there, a track or arc with its round ends, text by
        its strokes, a region or pour by its edge. Grown by ``expansion``
        it is the area a clearance of that size keeps free, ready to place
        as a keepout or cutout region. Select the objects first with
        obj_select. Arcs come back as short straight segments.

        Args:
            expansion: Mils to grow each outline by (negative shrinks).
            layer: Layer to take the outline on. Empty: each object's own
                layer, top copper for a through-hole pad or via.
            limit: The most objects to return (default 200).

        Returns:
            ``expansion``, ``selected``, ``listed``, ``failed``,
            ``truncated`` and ``objects``, each with ``kind``, ``layer``,
            ``outlines`` and ``holes`` (point lists in mils),
            ``area_sqmils`` and ``problem`` (empty when it worked).
            NOTHING_SELECTED when no object is selected.
        """
        if limit < 1:
            return {"ok": False, "reason": "limit is 1 or more"}
        params = {"expansion": str(expansion), "limit": str(int(limit))}
        if layer.strip():
            params["layer"] = layer.strip()
        return await get_bridge().send_command_async("pcb.object_outline", params)

    @mcp.tool()
    async def pcb_get_board_outline() -> dict[str, Any]:
        """Get the board outline vertices and bounding rectangle.

        Returns outline geometry as a list of vertices (line segments and
        arcs) plus the bounding rectangle dimensions.

        Returns:
            Dictionary with "point_count", "vertices" array (each with
            index, kind, x, y, and optionally cx, cy, angle1, angle2 for arcs),
            "closing" (the vertex saved after the last, which must equal
            the first) with "closed", and "bounding_rect" (left, bottom,
            right, top in mils)
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_board_outline", {})
        return result

    @mcp.tool()
    async def pcb_set_board_shape(
        x1: float = 0,
        y1: float = 0,
        x2: float = 0,
        y2: float = 0,
        shape: str = "rectangle",
        center_x: float = 0,
        center_y: float = 0,
        radius: float = 0,
        points: list[Any] | None = None,
    ) -> dict[str, Any]:
        """Define the physical PCB board outline: a rectangle, a circle or
        a polygon.

        Overwrites the current board shape. Use this right after creating a
        new PCB document to establish the board size before placing parts.
        Coordinates are in mils.

        Args:
            x1: rectangle: first corner X.
            y1: rectangle: first corner Y.
            x2: rectangle: opposite corner X (corners in any order).
            y2: rectangle: opposite corner Y.
            shape: "rectangle" (default), "circle" or "polygon".
            center_x: circle: centre X.
            center_y: circle: centre Y.
            radius: circle: radius.
            points: polygon: the vertices in order, three or more, not
                repeating the first at the end. Each is ``[x, y]`` (a
                straight edge to the next vertex) or ``{"x", "y",
                "arc_center": [cx, cy], "clockwise": false}`` (an arc
                about that centre to the next vertex, counter-clockwise
                unless ``clockwise``). A round board with mounting tabs
                is arcs of the board circle between straight tab sides
                and an arc around each hole.

        Returns:
            ``success`` and the shape as written.
        """
        bridge = get_bridge()
        kind = str(shape or "rectangle").strip().lower()
        if kind == "circle":
            if radius <= 0:
                return {"success": False, "error": "a circle needs a positive radius"}
            return await bridge.send_command_async(
                "pcb.set_board_shape",
                {
                    "shape": "circle",
                    "cx": _mils(center_x),
                    "cy": _mils(center_y),
                    "radius": _mils(radius),
                },
            )
        if kind == "polygon":
            encoded, problem = _outline_vertices(points or [])
            if problem:
                return {"success": False, "error": problem}
            return await bridge.send_command_async(
                "pcb.set_board_shape", {"shape": "polygon", "points": encoded}
            )
        if kind != "rectangle":
            return {
                "success": False,
                "error": f"shape {shape!r} is not rectangle, circle or polygon",
            }
        result = await bridge.send_command_async(
            "pcb.set_board_shape",
            {"x1": _mils(x1), "y1": _mils(y1), "x2": _mils(x2), "y2": _mils(y2)},
        )
        return result

    @mcp.tool()
    async def pcb_keepout_board_outline(width_mils: float = 20) -> dict[str, Any]:
        """Draw the board outline on the Keep-Out layer.

        Every outline edge, arcs included, becomes a keep-out track or arc
        of ``width_mils`` centred on the edge. Copper on every layer (a
        pour, a route) then stays half that width plus the clearance rule
        from the board edge, and a pour larger than the board stops there.
        Edges already drawn on the Keep-Out layer are left alone, so a
        second call adds nothing.

        Args:
            width_mils: Keep-out width (default 20, so copper keeps 10 mil
                plus clearance from the edge).

        Returns:
            ``edges``, ``added``, ``already_there`` and ``width_mils``.
        """
        # Sent through _mils, so 12.5 mil stays 12.5 rather than 12.
        if type(width_mils) not in (int, float) or not 0 < width_mils < math.inf:
            return {"success": False, "error": "width_mils must be a number above 0"}
        return await get_bridge().send_command_async(
            "pcb.keepout_board_outline", {"width": _mils(width_mils)}
        )

    @mcp.tool()
    async def pcb_delete_object(
        x: float,
        y: float,
        layer: str = "",
        object_type: str = "track",
    ) -> dict[str, Any]:
        """Delete a PCB object closest to specific coordinates on a layer.

        Finds the nearest matching object within 100 mils of the given
        coordinates and removes it from the board. Distance is to the
        object itself: a track by its segment less half its width, an arc
        by its curve, a via by its centre less its radius, anything else
        by its bounding rectangle (0 inside it). A point anywhere on a
        track finds that track.

        Args:
            x: Target X position in mils
            y: Target Y position in mils
            layer: PCB layer name to search; empty searches every layer,
                which is where a through via, a through-hole pad or a part
                is found (they sit on the multi-layer).
            object_type: Type of object to delete. Options:
                "track" - Track segment
                "via" - Via
                "fill" - Copper fill
                "text" - Text string
                "pad" - Free pad
                "arc" - Arc
                "polygon" - Copper polygon pour
                "region" - Region / split-plane
                "component" - Placed component
                (for bulk/filter-based deletes use ``obj_delete``)

        Returns:
            Dictionary with deleted status, object_type, distance_mils,
            the deleted object's net, layer and bbox_mils, and others_as_close:
            how many other objects were exactly as near, so a pick among
            equals is visible.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.delete_object",
            {"x": _mils(x), "y": _mils(y), "layer": layer, "object_type": object_type},
        )
        return result
