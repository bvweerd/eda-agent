# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""EasyEDA board editing: copper, components, layers, rules and placement.

Part of the easyeda tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any

from . import (
    _ALIGNMENTS,
    _DIMENSION_POINTS,
    _as_list,
    _bulk_changes,
    _call,
    _checker_result,
    _components_by_designator,
    _is_copper,
    _layer_table,
    _netlist_entries,
    _points,
)


def register(mcp):
    """Register these 41 easyeda tools; return them by name."""

    @mcp.tool()
    async def easyeda_highlight_net(net: str = "") -> dict[str, Any]:
        """Highlight one net in the editor, to show a human where it is.

        Args:
            net: exact net name.
        """
        if not str(net).strip():
            return {"ok": False, "reason": "net is required"}
        return _call("pcb.highlight_net", {"net": net})

    @mcp.tool()
    async def easyeda_run_drc() -> dict[str, Any]:
        """Run the editor's own design rule check and read the result.

        The editor's checker, never a reimplementation. A second opinion
        that disagreed with the tool the user is looking at would be
        worse than no opinion.

        A check that produced no report is reported as a FAILURE. Zero
        violations is only good news when something was actually
        examined.
        """
        return _checker_result(
            _call("design.run_drc", timeout=120.0),
            "DRC", "pcb_Drc")

    @mcp.tool()
    async def easyeda_run_erc() -> dict[str, Any]:
        """Run the editor's own electrical rule check and read it back.

        A check that produced no report is reported as a FAILURE rather
        than as a clean schematic. Measured on a live editor: the
        schematic checker answers with the boolean ``false``, which is
        not a violation list, and treating it as an empty one announced
        a clean bill of health nothing had established.
        """
        return _checker_result(
            _call("design.run_erc", timeout=120.0),
            "ERC", "sch_Drc")

    @mcp.tool()
    async def easyeda_clear_routing(confirm: bool = False) -> dict[str, Any]:
        """Remove existing routing from the current PCB.

        DESTRUCTIVE, and not undoable through this channel. Refused
        unless ``confirm`` is true, the same guard the Altium side puts
        on a delete-everything call: an agent that can erase every track
        by accident eventually will.

        Args:
            confirm: must be true for anything to happen.
        """
        if not confirm:
            return {"ok": False, "reason": (
                "clear_routing removes existing routing and is not "
                "undoable from here. Pass confirm=True if that is "
                "intended.")}
        return _call("pcb.clear_routing", {"confirm": True}, timeout=120.0)

    @mcp.tool()
    async def easyeda_navigate(x: float = 0.0, y: float = 0.0) -> dict[str, Any]:
        """Scroll the editor to a coordinate, to show a human where.

        Pairs with a violation or a net query: report the finding, then
        put it on screen.

        Args:
            x: x to centre on, in mils. A PCB coordinate, so it takes no
                unit conversion, unlike everything schematic here.
            y: y to centre on, in mils.
        """
        return _call("pcb.navigate", {"x": x, "y": y})

    @mcp.tool()
    async def easyeda_auto_route(confirm: bool = False) -> dict[str, Any]:
        """Run the editor's autorouter over the current PCB.

        Replaces existing routing decisions across the board, so it is
        refused unless ``confirm`` is true. Not destructive the way
        clearing routing is, but it overwrites human work wholesale and
        an agent should have to mean it.

        KNOWN NOT TO WORK on EasyEDA Pro with pro-api 0.2.29:
        ``pcb_Document.autoRouting`` is declared in the published types
        and absent at runtime, measured and matching
        upstream pro-api-sdk issue #28 (the method is @alpha and
        unimplemented). The call fails as "is not a function". Kept
        rather than removed so an editor update that implements it
        starts working here without a change; the capability guard in
        tests flags the day that happens.

        Args:
            confirm: must be true for anything to happen.
        """
        if not confirm:
            return {"ok": False, "reason": (
                "auto_route replaces existing routing decisions across "
                "the board. Pass confirm=True if that is intended.")}
        return _call("pcb.auto_route", {"confirm": True}, timeout=600.0)

    @mcp.tool()
    async def easyeda_mark_findings(
        markers: list | str | None = None,
        color: dict | str | None = None,
        line_width: float = 0.0,
        zoom: bool = False,
        tab_id: str = "",
    ) -> dict[str, Any]:
        """Draw review findings ON the board, where the reader is looking.

        The thing a review has been unable to do on this backend: point
        at the defect instead of describing where it is. Altium
        highlights violations in the editor; this is EasyEDA's
        equivalent, and it was left unbuilt while its arguments were
        unknown.

        AN OVERLAY, NOT GEOMETRY. Markers draw on top of the design,
        change nothing in it, and ``easyeda_clear_findings`` removes
        them all. That is why this is not confirm-guarded when
        everything else that draws is.

        Each marker needs the fields ITS OWN TYPE uses, and the wrong
        ones are refused rather than sent, because a marker the editor
        accepts and draws in the wrong place is a review pointing
        confidently at nothing:

        * ``point``     x, y
        * ``line``      startX, startY, endX, endY
        * ``rectangle`` left, right, top, bottom
        * ``circle``    x, y, r
        * ``arc``       startX, startY, endX, endY, angle

        Args:
            markers: list of shape dicts, each with ``type`` plus its
                fields. A JSON string is accepted.
            color: ``{r, g, b, alpha}``, 0-255 with alpha 0-1. The
                editor's default is used when omitted.
            line_width: stroke width in mils. Editor default when 0.
            zoom: frame the markers after drawing them.
            tab_id: which tab to draw on, from
                ``easyeda_open_document``. Defaults to the active one.

        Returns:
            Dict with ``marked`` and ``count``.
        """
        shapes = _as_list(markers, "markers")
        if isinstance(shapes, dict):
            return shapes
        if not shapes:
            return {"ok": False, "reason": (
                "markers is required: a non-empty list of shapes, each "
                "with a type of point, line, rectangle, circle or arc")}

        params: dict[str, Any] = {"markers": shapes, "zoom": bool(zoom)}
        if isinstance(color, str) and color.strip():
            parsed = _as_list(color, "color")
            if isinstance(parsed, dict):
                return parsed
        if isinstance(color, dict):
            params["color"] = color
        if line_width and float(line_width) > 0:
            params["line_width"] = float(line_width)
        if str(tab_id).strip():
            params["tab_id"] = str(tab_id).strip()
        return _call("editor.mark_findings", params, timeout=60.0)

    @mcp.tool()
    async def easyeda_clear_findings(tab_id: str = "") -> dict[str, Any]:
        """Remove every marker drawn by ``easyeda_mark_findings``.

        Clears the whole overlay rather than one marker: the API
        removes them as a set and offers no per-marker handle.

        Args:
            tab_id: which tab. Defaults to the active one.
        """
        params = {}
        if str(tab_id).strip():
            params["tab_id"] = str(tab_id).strip()
        return _call("editor.clear_findings", params, timeout=60.0)

    @mcp.tool()
    async def easyeda_zoom_to_all() -> dict[str, Any]:
        """Frame everything in the current document.

        Worth doing before easyeda_render_image: the render captures
        what the editor is showing, so a zoomed-in view produces a
        picture of one corner and nothing says the rest was cropped.
        """
        return _call("editor.zoom_to_all", timeout=30.0)

    @mcp.tool()
    async def easyeda_zoom_to_selection() -> dict[str, Any]:
        """Frame the current selection.

        Pairs with the select tools to put a finding on screen: select
        what an audit named, zoom to it, then render.
        """
        return _call("editor.zoom_to_selection", timeout=30.0)

    @mcp.tool()
    async def easyeda_clear_selection() -> dict[str, Any]:
        """Deselect everything in the editor."""
        return _call("pcb.clear_selection")

    @mcp.tool()
    async def easyeda_cross_probe(
        designators: str = "", pins: str = "", nets: str = "",
        highlight: bool = True, select: bool = True,
    ) -> dict[str, Any]:
        """Reveal parts, pins or nets in the editor by NAME.

        The counterpart to a query: having found something, put it in
        front of the human rather than describing where it is. This is
        the schematic-to-board link, so it works in the vocabulary a
        review speaks, designators and net names, rather than in
        internal ids.

        NOT BY PRIMITIVE ID. Use ``easyeda_select_primitives`` for
        those; the two identifier spaces are separate and this call
        matches nothing when handed an id. It previously passed
        primitive ids here and reported a count of whatever it was
        given, so it looked successful while selecting nothing.

        Args:
            designators: comma-separated, e.g. "U1,R4".
            pins: comma-separated ``designator_pin``, e.g. "U1_1,U1_2".
            nets: comma-separated net names.
            highlight: highlight the matches. On by default.
            select: select the matches. On by default.
        """
        def _split(raw: str) -> list[str]:
            return [i.strip() for i in str(raw).split(",") if i.strip()]

        params = {
            "designators": _split(designators),
            "pins": _split(pins),
            "nets": _split(nets),
            "highlight": highlight,
            "select": select,
        }
        if not (params["designators"] or params["pins"] or params["nets"]):
            return {"ok": False, "reason": (
                "give designators, pins or nets. Cross-probing selects by "
                "name, not by primitive id: for ids use "
                "easyeda_select_primitives")}
        return _call("pcb.cross_probe", params)

    @mcp.tool()
    async def easyeda_modify_component(
        primitive_id: str = "", changes: dict | None = None,
    ) -> dict[str, Any]:
        """Change properties of one placed component on the PCB.

        This is how a footprint is moved, rotated, flipped to the other
        side or locked: there is no separate move or rotate call, they
        are all properties.

        An empty ``changes`` is refused rather than sent. The editor
        would accept it and report success, which reads as "the change
        was applied" when nothing was.

        Args:
            primitive_id: from a component query.
            changes: property names to new values. Recognised: x, y,
                rotation, layer (TOP or BOTTOM, which is the side the
                part sits on), primitiveLock, addIntoBom, designator,
                name, uniqueId, manufacturer, manufacturerId, supplier,
                supplierId, and otherProperty for anything else.
        """
        if not str(primitive_id).strip():
            return {"ok": False, "reason": "primitive_id is required"}
        if not changes:
            return {"ok": False, "reason": (
                "changes must name at least one property; an empty change "
                "would report success while doing nothing")}
        return _call("pcb.modify_component",
                     {"primitive_id": primitive_id, "changes": changes})

    # ---- writing to the board ---------------------------------------
    #
    # Layers are named, never numbered. EasyEDA's layer ids are a numeric
    # enum and their own guidance is to use the members rather than the
    # values, so the name travels and the extension resolves it against
    # the runtime's enum. A number chosen here would be this project's
    # copy of their numbering, wrong the day they insert a layer, and
    # wrong quietly: the primitive would land on a different layer rather
    # than fail.

    @mcp.tool()
    async def easyeda_add_line(
        start_x: float, start_y: float, end_x: float, end_y: float,
        layer: str = "TOP", net: str = "", width: float | None = None,
        locked: bool = False,
    ) -> dict[str, Any]:
        """Draw one line on the current PCB.

        Copper on a copper layer, so this is also how a track is drawn:
        EasyEDA has no separate track primitive, a routed segment is a
        line on TOP, BOTTOM or an inner layer with a net on it.

        Args:
            start_x: start x, in mils. The PCB canvas counts in mils
                one to one, unlike the schematic one.
            start_y: start y.
            end_x: end x.
            end_y: end y.
            layer: layer name, e.g. TOP, BOTTOM, TOP_SILKSCREEN,
                BOARD_OUTLINE. Rejected by the editor if unknown, with
                the known names in the message.
            net: net the line belongs to. Empty for silkscreen and
                outline, which have no net.
            width: line width. The editor's default when omitted.
            locked: lock the primitive against interactive edits.
        """
        params: dict[str, Any] = {
            "start_x": start_x, "start_y": start_y,
            "end_x": end_x, "end_y": end_y,
            "layer": layer, "net": net, "locked": locked,
        }
        if width is not None:
            params["width"] = width
        return _call("pcb.add_line", params)

    @mcp.tool()
    async def easyeda_add_via(
        x: float, y: float, hole_diameter: float, diameter: float,
        net: str = "",
    ) -> dict[str, Any]:
        """Place one via on the current PCB.

        Refused when ``diameter`` does not exceed ``hole_diameter``: the
        editor would accept it and produce a via with no annular ring,
        which is an unmanufacturable board rather than anything visible
        on screen.

        Args:
            x: centre x.
            y: centre y.
            hole_diameter: drill diameter.
            diameter: pad diameter. Must exceed the hole.
            net: net the via connects.
        """
        return _call("pcb.add_via", {
            "x": x, "y": y, "hole_diameter": hole_diameter,
            "diameter": diameter, "net": net,
        })

    @mcp.tool()
    async def easyeda_delete_primitives(
        kind: str, primitive_ids: list[str], confirm: bool = False,
    ) -> dict[str, Any]:
        """Delete primitives from the current PCB by id.

        DESTRUCTIVE. Refused unless ``confirm`` is true, and the
        extension refuses independently, because that channel is
        reachable by anything speaking this protocol and cannot assume a
        caller already checked.

        Args:
            kind: which primitive class the ids belong to: line, arc,
                via, text, pad, fill, region, pour or component. Each
                class deletes only its own kind, and the caller knows
                what it created.
            primitive_ids: ids to delete.
            confirm: must be true for anything to happen.
        """
        if not confirm:
            return {"ok": False, "reason": (
                "delete_primitives removes objects and is not undoable "
                "from here. Pass confirm=True if that is intended.")}
        if not primitive_ids:
            return {"ok": False, "reason": "primitive_ids must not be empty"}
        return _call("pcb.delete_primitives", {
            "kind": kind, "primitive_ids": list(primitive_ids),
            "confirm": True,
        })

    @mcp.tool()
    async def easyeda_cleanup_track_slivers(
        min_length_mils: float = 1.0,
        confirm: bool = False,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Delete near-zero track stubs left behind by editing.

        Dragging and re-routing leaves fragments a fraction of a mil
        long. They are invisible at any sane zoom, they carry no
        current, and they generate DRC noise that hides real findings,
        which is the actual cost: a violation list nobody reads.

        DRY RUN BY DEFAULT, which is the opposite of most tools here and
        deliberate. This deletes copper. Seeing the list first, and how
        long the "slivers" actually are, is how you find out the
        threshold was wrong BEFORE the tracks are gone rather than
        after. Pass dry_run=False and confirm=True to apply.

        THE THRESHOLD IS CAPPED. Nothing above 10 mils is accepted: at
        that size a segment is real routing, and a cleanup that quietly
        removes real routing is far worse than one that leaves litter.
        A caller who wants to delete longer tracks should select them
        and say so.

        Altium offers a second mode, merging collinear runs into one
        track. That is NOT here: it creates copper as well as deleting
        it, and it needs to know that the shared point is a clean
        two-track junction with no via, pad or arc on it. Neither the
        creation nor that check is settled on this backend, and half of
        a merge is a broken net.

        Args:
            min_length_mils: delete tracks shorter than this. Default 1
                mil. Capped at 10.
            confirm: must be true to delete anything.
            dry_run: report what would go without touching the board.
                On by default.
        """
        import math

        if min_length_mils <= 0:
            return {"ok": False,
                    "reason": "min_length_mils must be positive"}
        if min_length_mils > 10:
            return {"ok": False, "reason": (
                f"min_length_mils={min_length_mils} is above the 10 mil "
                f"cap: a track that long is real routing, not a sliver. "
                f"Select what you want removed and delete it "
                f"explicitly.")}

        reply = _call("pcb.lines", timeout=60.0)
        if not reply.get("ok"):
            return reply

        slivers = []
        unreadable = 0
        examined = 0
        for line in reply.get("lines") or []:
            if not isinstance(line, dict):
                continue
            try:
                x1 = float(line["startX"])
                y1 = float(line["startY"])
                x2 = float(line["endX"])
                y2 = float(line["endY"])
            except (KeyError, TypeError, ValueError):
                # A segment whose geometry will not read has not been
                # measured, and must not be counted among those checked
                # and found fine.
                unreadable += 1
                continue
            examined += 1
            length = math.hypot(x2 - x1, y2 - y1)
            if length < min_length_mils:
                slivers.append({
                    "primitive_id": line.get("primitiveId"),
                    "length_mils": round(length, 4),
                    "net": line.get("net") or "",
                    "layer": line.get("layer"),
                    "x": x1, "y": y1,
                })

        slivers.sort(key=lambda s: s["length_mils"])
        summary = {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "min_length_mils": min_length_mils,
            "tracks_examined": examined,
            "tracks_without_readable_geometry": unreadable,
            "slivers_found": len(slivers),
            "slivers": slivers,
        }
        if unreadable and not examined:
            summary["scope_warning"] = (
                f"none of the {unreadable} tracks reported readable "
                f"geometry, so nothing was actually measured")

        if dry_run:
            summary["dry_run"] = True
            summary["next"] = (
                "re-run with dry_run=False and confirm=True to delete "
                "these" if slivers else "nothing to delete")
            return summary

        if not confirm:
            return {
                "ok": False,
                "reason": ("this deletes copper; pass confirm=True "
                           "along with dry_run=False"),
                "slivers_found": len(slivers),
            }
        if not slivers:
            summary["deleted"] = 0
            return summary

        ids = [s["primitive_id"] for s in slivers if s["primitive_id"]]
        if len(ids) != len(slivers):
            # Deleting the subset that has ids would report a number
            # that does not match what was found, and leave the rest
            # with no way to say which they were.
            return {
                "ok": False,
                "reason": (f"{len(slivers) - len(ids)} of {len(slivers)} "
                           f"slivers reported no primitive id, so they "
                           f"cannot be addressed; nothing was deleted"),
                "slivers": slivers,
            }

        outcome = _call("pcb.delete_primitives", {
            "kind": "line", "primitive_ids": ids, "confirm": True,
        }, timeout=120.0)
        if not outcome.get("ok"):
            return outcome
        summary["deleted"] = outcome.get("deleted", len(ids))
        summary["delete_result"] = outcome
        return summary

    @mcp.tool()
    async def easyeda_add_zone(
        points: list[list[float]], layer: str = "TOP", net: str = "",
        name: str = "", priority: int | None = None,
        width: float | None = None, preserve_islands: bool = False,
    ) -> dict[str, Any]:
        """Pour a copper zone over a polygon on the current PCB.

        Args:
            points: the outline, as at least three ``[x, y]`` pairs.
                Repeating the first point at the end is accepted and
                dropped: EasyEDA's own polygon example does not repeat
                its start point, so passing the closing point through
                would add a zero-length segment.
            layer: copper layer name: TOP, BOTTOM or an inner layer.
            net: net the pour connects, e.g. GND.
            priority: pour priority, where overlapping pours resolve.
                The editor's default when omitted.
            name: pour name.
            width: outline width. The editor's default when omitted.
            preserve_islands: keep copper islands the pour cuts off
                instead of removing them.
        """
        # Three points is the minimum that encloses an area. Two would
        # be a line the editor accepts as a pour bounding nothing.
        pts = _points(points, "points", 3)
        if isinstance(pts, dict):
            return pts
        params: dict[str, Any] = {
            "points": pts,
            "layer": layer, "net": net,
            "preserve_islands": preserve_islands,
        }
        if name:
            params["name"] = name
        if priority is not None:
            params["priority"] = priority
        if width is not None:
            params["width"] = width
        return _call("pcb.add_zone", params, timeout=60.0)

    @mcp.tool()
    async def easyeda_place_pcb_component(
        library_uuid: str, uuid: str, x: float, y: float,
        layer: str = "TOP", rotation: float = 0.0, locked: bool = False,
    ) -> dict[str, Any]:
        """Place a footprint on the current PCB.

        Args:
            library_uuid: the library the footprint lives in.
            uuid: the footprint.
            x: placement x.
            y: placement y.
            layer: TOP or BOTTOM.
            rotation: degrees.
            locked: lock against interactive edits.
        """
        return _call("pcb.place_component", {
            "library_uuid": library_uuid, "uuid": uuid,
            "x": x, "y": y, "layer": layer, "rotation": rotation,
            "locked": locked,
        })

    # ---- design rules -----------------------------------------------

    @mcp.tool()
    async def easyeda_create_net_class(
        name: str, nets: list[str],
        color: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """Create a net class on the current PCB.

        Args:
            name: class name.
            nets: nets to put in it.
            color: how the class is drawn, as ``{"r":.., "g":.., "b":..}``
                with an optional ``alpha``. The editor chooses when
                omitted, which is why there is no default here: a colour
                invented on this side would silently restyle a board.
        """
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        if not nets:
            return {"ok": False, "reason": "nets must not be empty"}
        params: dict[str, Any] = {"name": name, "nets": list(nets)}
        if color:
            params["color"] = dict(color)
        return _call("pcb.create_net_class", params)

    @mcp.tool()
    async def easyeda_add_nets_to_net_class(
        name: str, nets: list[str],
    ) -> dict[str, Any]:
        """Add nets to an existing net class.

        Args:
            name: the class.
            nets: nets to add.
        """
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        if not nets:
            return {"ok": False, "reason": "nets must not be empty"}
        return _call("pcb.add_nets_to_net_class",
                     {"name": name, "nets": list(nets)})

    @mcp.tool()
    async def easyeda_create_differential_pair(
        name: str, positive_net: str, negative_net: str,
    ) -> dict[str, Any]:
        """Declare a differential pair on the current PCB.

        Declaring the pair is what makes the router treat the two nets
        together. This project can also infer pairs from a netlist, but
        an inferred pair the editor has not been told about routes as two
        unrelated nets.

        Args:
            name: pair name.
            positive_net: the P net.
            negative_net: the N net. Must differ from the P net: a pair
                of one net with itself routes as a pair and is not one.
        """
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        if positive_net == negative_net:
            return {"ok": False, "reason": (
                "positive_net and negative_net must differ")}
        return _call("pcb.create_differential_pair", {
            "name": name, "positive_net": positive_net,
            "negative_net": negative_net,
        })

    @mcp.tool()
    async def easyeda_create_length_match_group(
        name: str, nets: list[str],
        color: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """Create an equal-length net group on the current PCB.

        The editor's own grouping, which is what its length tuning acts
        on. ``pcb_calc_length_match`` computes a target offline; this is
        how the board is told to hold it.

        Args:
            name: group name.
            nets: nets to match.
            color: as for a net class. The editor chooses when omitted.
        """
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        if not nets:
            return {"ok": False, "reason": "nets must not be empty"}
        params: dict[str, Any] = {"name": name, "nets": list(nets)}
        if color:
            params["color"] = dict(color)
        return _call("pcb.create_length_match_group", params)

    @mcp.tool()
    async def easyeda_add_nets_to_length_match_group(
        name: str, nets: list[str],
    ) -> dict[str, Any]:
        """Add nets to an existing equal-length group.

        Args:
            name: the group.
            nets: nets to add.
        """
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        if not nets:
            return {"ok": False, "reason": "nets must not be empty"}
        return _call("pcb.add_nets_to_length_match_group",
                     {"name": name, "nets": list(nets)})

    # ---- layers -----------------------------------------------------

    @mcp.tool()
    async def easyeda_set_copper_layer_count(
        count: int, confirm: bool = False,
    ) -> dict[str, Any]:
        """Set how many copper layers the board has.

        DESTRUCTIVE when the count goes down: anything on a layer that
        disappears goes with it. Refused unless ``confirm`` is true.

        Args:
            count: an even number from 2 to 32. EasyEDA accepts no
                others, so an odd or larger value is refused here with
                the list rather than sent.
            confirm: must be true for anything to happen.
        """
        allowed = list(range(2, 34, 2))
        if count not in allowed:
            return {"ok": False, "reason": (
                f"count must be one of: "
                f"{', '.join(str(c) for c in allowed)}")}
        if not confirm:
            return {"ok": False, "reason": (
                "changing the copper layer count restructures the stackup "
                "and discards anything on a layer that is removed. Pass "
                "confirm=True if that is intended.")}
        return _call("pcb.set_copper_layer_count",
                     {"count": count, "confirm": True}, timeout=60.0)

    @mcp.tool()
    async def easyeda_set_layer_visibility(
        layers: list[str], visible: bool = True, exclusive: bool = False,
    ) -> dict[str, Any]:
        """Show or hide layers in the editor.

        Display only. Nothing on a hidden layer is removed, and DRC still
        sees it.

        Args:
            layers: layer names, e.g. ["TOP", "TOP_SILKSCREEN"].
            visible: show them. False hides them.
            exclusive: also invert every other layer, so showing one
                layer hides the rest. What you want before a screenshot
                of a single layer.
        """
        if not layers:
            return {"ok": False, "reason": "layers must not be empty"}
        return _call("pcb.set_layer_visibility", {
            "layers": list(layers), "visible": visible,
            "exclusive": exclusive,
        })

    @mcp.tool()
    async def easyeda_set_layer_lock(
        layers: list[str], locked: bool = True,
    ) -> dict[str, Any]:
        """Lock or unlock layers against editing.

        Args:
            layers: layer names.
            locked: lock them. False unlocks.
        """
        if not layers:
            return {"ok": False, "reason": "layers must not be empty"}
        return _call("pcb.set_layer_lock",
                     {"layers": list(layers), "locked": locked})

    @mcp.tool()
    async def easyeda_select_layer(layer: str) -> dict[str, Any]:
        """Make one layer the active one in the editor.

        Args:
            layer: layer name.
        """
        if not layer.strip():
            return {"ok": False, "reason": "layer is required"}
        return _call("pcb.select_layer", {"layer": layer})

    @mcp.tool()
    async def easyeda_modify_layer(
        layer: str, name: str = "", color: str = "",
        transparency: float | None = None,
    ) -> dict[str, Any]:
        """Rename or restyle one layer.

        An empty change is refused rather than sent: the editor would
        report success, which reads as the change having been applied.

        Args:
            layer: which layer.
            name: new display name.
            color: new colour.
            transparency: new transparency.
        """
        if not layer.strip():
            return {"ok": False, "reason": "layer is required"}
        params: dict[str, Any] = {"layer": layer}
        if name:
            params["name"] = name
        if color:
            params["color"] = color
        if transparency is not None:
            params["transparency"] = transparency
        if len(params) == 1:
            return {"ok": False, "reason": (
                "give at least one of name, color or transparency; an "
                "empty change reports success while doing nothing")}
        return _call("pcb.modify_layer", params)

    @mcp.tool()
    async def easyeda_zoom_to_board() -> dict[str, Any]:
        """Fit the board outline in the editor view.

        Display only. Worth calling before ``easyeda_render_image`` so
        the picture shows the board rather than wherever the user was
        last zoomed.
        """
        return _call("pcb.zoom_to_board")

    @mcp.tool()
    async def easyeda_select_primitives(
        primitive_ids: list[str],
    ) -> dict[str, Any]:
        """Select primitives on the current PCB, by id.

        Args:
            primitive_ids: ids to select. Replaces the current
                selection rather than adding to it.
        """
        if not primitive_ids:
            return {"ok": False, "reason": "primitive_ids must not be empty"}
        return _call("pcb.select", {"primitive_ids": list(primitive_ids)})

    @mcp.tool()
    async def easyeda_place_stitching_vias(
        net: str,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        spacing: float = 50.0,
        diameter: float = 30.0,
        hole_diameter: float = 14.0,
        clearance: float = 10.0,
        dry_run: bool = True,
        max_vias: int = 400,
    ) -> dict[str, Any]:
        """Stitch a rectangle with vias on one net, usually ground.

        The standard EMC move: tie the reference planes together
        alongside a fast signal so return current has a short path, and
        around connectors and clock sources for the same reason. A
        return path that has to go the long way round is what turns a
        working board into one that fails emissions.

        DRY RUN BY DEFAULT, like the sliver cleanup and for the same
        reason: this adds copper in bulk, and seeing where before
        committing is how a wrong rectangle gets caught while it is
        still free to fix.

        A GRIDPOINT IS SKIPPED WHEN ANYTHING NOT ON THE NET IS WITHIN
        REACH. Reach is the via radius plus the clearance, measured
        against pads, other vias and track segments. Placing a ground
        via on top of a signal is not a DRC warning to clean up later;
        it is a short, and it is invisible on a plane pour.

        Same-net objects do not block, because a ground via next to a
        ground pad is the point of the exercise.

        WHAT THIS CANNOT SEE, and it matters: copper whose layer the
        editor will not resolve is left out of the check entirely and
        counted. Vias are through-holes and hit every layer, so any
        unchecked copper is a real risk rather than a formality.

        Args:
            net: the net to stitch, e.g. "GND".
            x1, y1, x2, y2: the rectangle, in mils, any corner order.
            spacing: grid pitch. A quarter of the shortest wavelength
                of interest is the usual rule; 50 mils is a common
                default for digital work.
            diameter: via pad diameter.
            hole_diameter: drill diameter. Must be smaller.
            clearance: extra space demanded around each via.
            dry_run: report the positions without placing. On by
                default.
            max_vias: refuse rather than place more than this. A
                mistyped rectangle is how a board gets a thousand vias.
        """
        import math

        if not str(net or "").strip():
            return {"ok": False, "reason": "net is required"}
        if diameter <= hole_diameter:
            return {"ok": False, "reason": (
                f"diameter {diameter} must exceed hole_diameter "
                f"{hole_diameter}, or the via has no annular ring")}
        if spacing <= 0:
            return {"ok": False, "reason": "spacing must be positive"}

        left, right = min(x1, x2), max(x1, x2)
        bottom, top = min(y1, y2), max(y1, y2)
        if right - left <= 0 or top - bottom <= 0:
            return {"ok": False,
                    "reason": "the rectangle has no area"}

        reach = diameter / 2.0 + clearance
        target = str(net).strip()

        # Everything that could be in the way. Pads and vias are points
        # with an extent; tracks are segments and need a distance to a
        # line, not to its endpoints, or a via lands mid-trace.
        table = _layer_table()
        blockers_xy: list[tuple[float, float, float]] = []
        segments: list[tuple[float, float, float, float, float]] = []
        unreadable = 0

        pads = _call("pcb.pads", timeout=60.0)
        if not pads.get("ok"):
            return pads
        for pad in pads.get("pads") or []:
            if not isinstance(pad, dict):
                continue
            if str(pad.get("net") or "").strip() == target:
                continue
            try:
                px, py = float(pad["x"]), float(pad["y"])
            except (KeyError, TypeError, ValueError):
                unreadable += 1
                continue
            shape = pad.get("pad")
            half = 0.0
            if isinstance(shape, list) and len(shape) >= 3:
                try:
                    half = max(float(shape[1]), float(shape[2])) / 2.0
                except (TypeError, ValueError):
                    half = 0.0
            blockers_xy.append((px, py, half))

        vias = _call("pcb.vias", timeout=60.0)
        for via in (vias.get("vias") or []) if vias.get("ok") else []:
            if not isinstance(via, dict):
                continue
            if str(via.get("net") or "").strip() == target:
                continue
            try:
                blockers_xy.append((
                    float(via["x"]), float(via["y"]),
                    float(via.get("size") or via.get("diameter") or 0) / 2.0))
            except (KeyError, TypeError, ValueError):
                unreadable += 1

        lines = _call("pcb.lines", timeout=60.0)
        for line in (lines.get("lines") or []) if lines.get("ok") else []:
            if not isinstance(line, dict):
                continue
            if str(line.get("net") or "").strip() == target:
                continue
            if _is_copper(line.get("layer"), table) is False:
                # Not copper, so not a short. Silkscreen under a via is
                # normal and blocking on it would refuse most of a
                # board. An UNKNOWN layer is not skipped here: it is
                # left in as a blocker, because a via is a through-hole
                # and being wrong in the permissive direction shorts a
                # board.
                continue
            try:
                segments.append((
                    float(line["startX"]), float(line["startY"]),
                    float(line["endX"]), float(line["endY"]),
                    float(line.get("width") or 0) / 2.0))
            except (KeyError, TypeError, ValueError):
                unreadable += 1

        def _clear(px: float, py: float) -> bool:
            for bx, by, half in blockers_xy:
                if math.hypot(px - bx, py - by) < reach + half:
                    return False
            for sx, sy, ex, ey, half in segments:
                dx, dy = ex - sx, ey - sy
                length2 = dx * dx + dy * dy
                if length2 <= 0:
                    near_x, near_y = sx, sy
                else:
                    # Distance to the SEGMENT, clamped to its ends. To
                    # the infinite line it would block vias nowhere
                    # near the track.
                    t = max(0.0, min(1.0, ((px - sx) * dx
                                           + (py - sy) * dy) / length2))
                    near_x, near_y = sx + t * dx, sy + t * dy
                if math.hypot(px - near_x, py - near_y) < reach + half:
                    return False
            return True

        positions = []
        blocked = 0
        y = bottom
        while y <= top:
            x = left
            while x <= right:
                if _clear(x, y):
                    positions.append({"x": round(x, 4), "y": round(y, 4)})
                else:
                    blocked += 1
                x += spacing
            y += spacing

        result = {
            "ok": True,
            "verified_live": pads.get("verified_live"),
            "net": target,
            "rectangle": {"x1": left, "y1": bottom, "x2": right, "y2": top},
            "spacing": spacing,
            "candidates": len(positions) + blocked,
            "clear": len(positions),
            "blocked": blocked,
            "unreadable_objects": unreadable,
            "positions": positions,
        }
        if unreadable:
            result["scope_warning"] = (
                f"{unreadable} objects could not be read, so they were "
                f"not checked against. A via is a through-hole and "
                f"reaches every layer, so anything unchecked is a "
                f"possible short rather than a formality")

        if not positions:
            result["note"] = (
                "every gridpoint was blocked; widen the rectangle, "
                "reduce the clearance, or check the net name")
            return result
        if len(positions) > max_vias:
            return dict(result, ok=False, reason=(
                f"{len(positions)} vias exceeds max_vias={max_vias}. "
                f"That is usually a rectangle in the wrong units or "
                f"the wrong place; raise the limit deliberately if it "
                f"is not"))
        if dry_run:
            result["dry_run"] = True
            result["next"] = "re-run with dry_run=False to place these"
            return result

        placed, failed = 0, []
        for spot in positions:
            reply = _call("pcb.add_via", {
                "x": spot["x"], "y": spot["y"],
                "hole_diameter": hole_diameter,
                "diameter": diameter, "net": target,
            }, timeout=30.0)
            if reply.get("ok"):
                placed += 1
            else:
                failed.append({"x": spot["x"], "y": spot["y"],
                               "reason": reply.get("reason")
                               or reply.get("unavailable")})
        result["placed"] = placed
        result["failed"] = failed
        if failed:
            # A partial stitch is not a stitch. Saying how far it got
            # is the difference between finishing the job and starting
            # it again from an unknown state.
            result["ok"] = False
            result["reason"] = (
                f"{placed} of {len(positions)} vias were placed; "
                f"{len(failed)} were refused")
        return result

    @mcp.tool()
    async def easyeda_add_region(
        points: list[list[float]], rules: list[str],
        layer: str = "TOP", name: str = "",
        width: float | None = None, locked: bool = False,
    ) -> dict[str, Any]:
        """Mark a keepout or constraint area on the current PCB.

        The area under a connector, beneath a mounting screw, or around
        an antenna, where something must NOT go.

        ``rules`` is required and has no default. A region with no rule
        is just an outline: it draws, it constrains nothing, and the
        board routes straight through the area somebody meant to
        protect, which looks exactly like a region that is working.

        Args:
            points: the outline, as at least three ``[x, y]`` pairs in
                mils.
            rules: one or more of NO_COMPONENTS, NO_WIRES, NO_FILLS,
                NO_POURS, NO_INNER_ELECTRICAL_LAYERS,
                FOLLOW_REGION_RULE.
            layer: layer name.
            name: a name for the region.
            width: outline width. The editor's default when omitted.
            locked: lock against interactive edits.
        """
        if len(points) < 3:
            return {"ok": False, "reason": (
                "points must be at least 3 [x, y] pairs")}
        if not rules:
            return {"ok": False, "reason": (
                "rules is required; a region with no rule constrains "
                "nothing and looks exactly like one that works")}
        params: dict[str, Any] = {
            "points": [list(p) for p in points], "rules": list(rules),
            "layer": layer, "locked": locked,
        }
        if name:
            params["name"] = name
        if width is not None:
            params["width"] = width
        return _call("pcb.add_region", params)

    @mcp.tool()
    async def easyeda_add_dimension(
        dimension_type: str, points: list[list[float]],
        layer: str = "DOCUMENT", width: float | None = None,
        precision: int | None = None,
    ) -> dict[str, Any]:
        """Draw a measured dimension on the current PCB.

        What a fabrication drawing is read from: board size, cutout
        positions, hole spacing. A board sent without them is one where
        the fab measures from the Gerbers and guesses the tolerance.

        Args:
            dimension_type: LENGTH, RADIUS or ANGLE. Each takes a
                different number of points and reads them differently,
                so they are not interchangeable.
            points: ``[x, y]`` pairs in mils. LENGTH takes four: first
                measurement end, first arrow end, second arrow end,
                second measurement end. RADIUS takes three: a point on
                the arc, the dimension line tail, the text corner.
                ANGLE takes three: one edge end, the vertex, the other
                edge end. A wrong count is refused rather than sent,
                since a dimension drawn from the wrong points still
                draws and reads as a measurement.
            layer: which layer to draw on. DOCUMENT by default, since a
                dimension is drawing rather than copper.
            width: line width. The editor's default when omitted.
            precision: decimal places on the measurement.
        """
        wanted = _DIMENSION_POINTS.get(dimension_type.upper())
        if not wanted:
            return {"ok": False, "reason": (
                f"dimension_type must be one of: "
                f"{', '.join(sorted(_DIMENSION_POINTS))}")}
        if len(points) != wanted:
            return {"ok": False, "reason": (
                f"a {dimension_type.upper()} dimension takes exactly "
                f"{wanted} points, and {len(points)} were given")}
        params: dict[str, Any] = {
            "dimension_type": dimension_type.upper(),
            "points": [list(p) for p in points],
            "layer": layer,
        }
        if width is not None:
            params["width"] = width
        if precision is not None:
            params["precision"] = precision
        return _call("pcb.add_dimension", params)

    @mcp.tool()
    async def easyeda_increment_designators(
        delta: int,
        prefix: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Offset the trailing number of schematic designators.

        delta=100 turns R5 into R105. What it is for is copying a block:
        the copy arrives with the same designators as the original, and
        moving them out of the way is what makes re-annotation possible
        without every part colliding.

        COLLISIONS ARE CHECKED BEFORE ANYTHING IS SENT. A delta that
        lands one part on another leaves two components claiming one
        designator, which the netlist then reads as one part, and it is
        the kind of error that survives to fabrication. If any target
        name is already taken by a part that is not itself moving, the
        whole operation is refused and the clashes are named.

        THE ORDER OF APPLICATION MATTERS and is handled here. Shifting
        R1 to R5 up by one has to start at R5, or R1 becomes R2 while
        the real R2 still exists. Renames go descending for a positive
        delta and ascending for a negative one, so no intermediate state
        has two parts sharing a name.

        Parts whose designator has no trailing number are left alone and
        counted, not silently skipped: a sheet of them means the delta
        did nothing and the caller should know that rather than read a
        cheerful zero.

        Args:
            delta: non-zero integer added to each designator's number.
            prefix: restrict to one letter prefix, e.g. "R". Matched
                exactly and case-sensitively, so "R" does not touch
                "RN".
            dry_run: work out the renames and report them without
                sending anything.
        """
        import re as _re

        if delta == 0:
            return {"ok": False,
                    "reason": "delta must not be zero; nothing would change"}

        reply = _call("sch.components", timeout=60.0)
        if not reply.get("ok"):
            return reply

        pattern = _re.compile(r"^([A-Za-z_]+)(\d+)$")
        moving: list[tuple[str, str, str, int]] = []
        unnumbered = 0
        occupied: set[str] = set()

        for item in reply.get("components") or []:
            if not isinstance(item, dict):
                continue
            designator = str(item.get("designator")
                             or item.get("name") or "").strip()
            if not designator:
                continue
            occupied.add(designator)
            match = pattern.match(designator)
            if not match:
                unnumbered += 1
                continue
            letters, digits = match.group(1), match.group(2)
            if prefix and letters != prefix:
                continue
            primitive_id = str(item.get("primitiveId") or "")
            if not primitive_id:
                # Without an id there is nothing to address the change
                # to, so this part cannot be renamed and must not be
                # counted among those that will be.
                unnumbered += 1
                continue
            moving.append((primitive_id, designator,
                           f"{letters}{int(digits) + delta}",
                           int(digits)))

        if not moving:
            return {
                "ok": True, "modified": 0, "delta": delta,
                "components_without_a_number": unnumbered,
                "reason": ("no designator matched"
                           + (f" the prefix {prefix!r}" if prefix else "")
                           + "; nothing to do"),
            }

        # A target is a clash only if the name is held by a part that is
        # NOT itself moving out of it. R1 and R2 both shifting by one is
        # fine; R1 shifting onto a stationary R2 is not.
        vacating = {old for _, old, _, _ in moving}
        clashes = [{"from": old, "to": new} for _, old, new, _ in moving
                   if new in occupied and new not in vacating]
        # Two movers landing on the same name is the other way to
        # collide, and it cannot happen with a uniform delta unless the
        # sheet already had duplicates. Checked anyway, because "cannot
        # happen" is how duplicates reach a netlist.
        targets: dict[str, int] = {}
        for _, _, new, _ in moving:
            targets[new] = targets.get(new, 0) + 1
        doubled = sorted(n for n, count in targets.items() if count > 1)

        if clashes or doubled:
            return {
                "ok": False,
                "reason": ("this delta would put two components on one "
                           "designator, which a netlist reads as one "
                           "part; nothing was changed"),
                "collisions": clashes,
                "duplicate_targets": doubled,
                "delta": delta,
            }

        # Descending for a positive delta, ascending for a negative one,
        # so no intermediate state has two parts sharing a name.
        moving.sort(key=lambda row: row[3], reverse=delta > 0)
        renames = [{"from": old, "to": new} for _, old, new, _ in moving]

        if dry_run:
            return {
                "ok": True, "dry_run": True, "delta": delta,
                "would_modify": len(moving), "renames": renames,
                "components_without_a_number": unnumbered,
            }

        result = _call("sch.modify_components", {
            "changes": [{"primitive_id": pid, "changes": {"designator": new}}
                        for pid, _, new, _ in moving],
        }, timeout=180.0)
        if not result.get("ok"):
            return result

        result["delta"] = delta
        result["renames"] = renames
        result["components_without_a_number"] = unnumbered
        return result

    @mcp.tool()
    async def easyeda_modify_pcb_components(
        changes: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Change properties on many PCB components at once.

        The board counterpart of the schematic bulk edit, and how a
        placement pass applies: move, rotate and flip in one call
        instead of one per part.

        Args:
            changes: a list of ``{"primitive_id": ..., "changes": {...}}``.
                The inner keys are the ones ``easyeda_modify_component``
                accepts: x, y, rotation, layer, primitiveLock and the
                rest.
        """
        if not changes:
            return {"ok": False, "reason": "changes must not be empty"}
        problem = _bulk_changes(changes)
        if problem:
            return {"ok": False, "reason": problem}
        return _call("pcb.modify_components",
                     {"changes": [dict(c) for c in changes]}, timeout=180.0)

    @mcp.tool()
    async def easyeda_place_pcb_components(
        components: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Place many footprints on the board in one call.

        The board counterpart of the schematic bulk placement, and the
        same reason: placing forty footprints one at a time is forty
        round trips over a socket.

        Coordinates are in mils and take NO conversion here. The PCB
        canvas already counts in mils, unlike the schematic one, which
        is the difference this backend keeps having to be careful about.

        Stops at the first failure and reports the rest as skipped, so a
        batch leaves the board in the same knowable state a sequence of
        single calls would.

        Args:
            components: a list of ``{"library_uuid": ..., "uuid": ...,
                "x": ..., "y": ..., "layer": "TOP"|"BOTTOM",
                "rotation": ..., "locked": ...}``.
        """
        if not components:
            return {"ok": False, "reason": "components must not be empty"}
        prepared = []
        for index, item in enumerate(components):
            if not isinstance(item, dict):
                return {"ok": False, "reason": f"entry {index} is not an object"}
            library_uuid = str(item.get("library_uuid") or "").strip()
            uuid = str(item.get("uuid") or "").strip()
            if not library_uuid or not uuid:
                return {"ok": False, "reason": (
                    f"entry {index} needs both library_uuid and uuid; there "
                    f"is no lookup by name")}
            try:
                x = float(item["x"])
                y = float(item["y"])
            except (KeyError, TypeError, ValueError):
                return {"ok": False, "reason": (
                    f"entry {index} has no usable x and y")}
            prepared.append({
                "library_uuid": library_uuid, "uuid": uuid,
                "x": x, "y": y,
                "layer": str(item.get("layer") or "TOP"),
                "rotation": float(item.get("rotation") or 0.0),
                "locked": bool(item.get("locked")),
            })
        return _call("pcb.place_components", {"components": prepared},
                     timeout=300.0)

    @mcp.tool()
    async def easyeda_find_component(
        query: str = "", scope: str = "both",
    ) -> dict[str, Any]:
        """Find components whose designator or value contains the query.

        Answers "where is R47", which otherwise means reading every
        component and filtering by hand.

        Searches the BOARD and the SCHEMATIC and says which side each
        hit came from. A part present on one and not the other is
        usually the reason someone is looking, so reporting only the
        board would answer half the question.

        Case-insensitive substring, not a pattern. A designator search
        for "R4" finds R4, R40 and R47, which is the useful behaviour
        when the exact name is what is being looked for.

        Field names are read defensively. EasyEDA's published reference
        lists methods rather than the shape of what they return, so
        several spellings are tried and a component that carries none of
        them is counted as unreadable rather than silently skipped.

        Args:
            query: substring to look for, matched against the
                designator and the value or name.
            scope: "both" (default), "pcb" or "schematic".
        """
        needle = str(query or "").strip().lower()
        if not needle:
            return {"ok": False, "reason": (
                "query is required; pass a designator or value substring "
                "such as R47 or 10k")}

        wanted = str(scope or "both").strip().lower()
        if wanted not in ("both", "pcb", "schematic"):
            return {"ok": False, "reason": (
                f"scope must be both, pcb or schematic, not {scope!r}")}

        #: The spellings a designator and a value have been seen under.
        #: Tried in order; the first present one wins.
        designator_keys = ("designator", "name", "reference", "refDes")
        value_keys = ("value", "comment", "displayValue", "text")

        def _first(item: dict, keys: tuple) -> str:
            for key in keys:
                found = item.get(key)
                if isinstance(found, str) and found.strip():
                    return found.strip()
            return ""

        matches = []
        unreadable = 0
        searched = 0
        sides = []
        if wanted in ("both", "pcb"):
            sides.append(("pcb", "pcb.components", "components"))
        if wanted in ("both", "schematic"):
            sides.append(("schematic", "sch.components", "components"))

        not_searched = []
        for side, command, key in sides:
            # THE SCHEMATIC SIDE READS THE NETLIST, not sch.components.
            #
            # sch.components describes the OPEN DOCUMENT. On a
            # hierarchical top sheet that is the page frame and the
            # block symbols, five entries where the design has a
            # hundred and eleven, so every part inside a block was
            # invisible and "where is IC1" answered "nowhere". The
            # netlist is flattened across the hierarchy and is the only
            # schematic read that sees the whole design.
            if side == "schematic":
                rows, netlist_reply = _netlist_entries()
                if rows is None:
                    not_searched.append(
                        {"side": side,
                         "reason": netlist_reply.get("reason")})
                    continue
                for designator, props, _pins, unique_id in rows:
                    searched += 1
                    value = str(props.get("Value")
                                or props.get("DeviceName") or "").strip()
                    if not designator and not value:
                        unreadable += 1
                        continue
                    if (needle in designator.lower()
                            or needle in value.lower()):
                        matches.append({
                            "side": side,
                            "designator": designator,
                            "value": value,
                            "primitive_id": unique_id,
                        })
                continue

            reply = _call(command, timeout=60.0)
            if not reply.get("ok"):
                # ONE SIDE FAILING MUST NOT LOSE THE OTHER. Asking for
                # "both" from a schematic tab refused the whole search
                # because the board half was unreachable, even though
                # the schematic half answers perfectly. A caller looking
                # for R47 got nothing and no hits, which reads as "no
                # such part".
                #
                # Both sides failing is still a failure: returning an
                # empty result then would be the search reporting that
                # the part does not exist anywhere.
                not_searched.append({"side": side,
                                     "reason": reply.get("reason")})
                continue
            for item in reply.get(key) or []:
                if not isinstance(item, dict):
                    continue
                searched += 1
                designator = _first(item, designator_keys)
                value = _first(item, value_keys)
                if not designator and not value:
                    # Neither field is readable under any spelling. Not
                    # a miss: this component could not be searched at
                    # all, and reporting it as "not found" would be a
                    # different claim from "could not look".
                    unreadable += 1
                    continue
                if needle in designator.lower() or needle in value.lower():
                    matches.append({
                        "side": side,
                        "designator": designator,
                        "value": value,
                        "primitive_id": item.get("primitiveId")
                                        or item.get("uuid"),
                    })

        if len(not_searched) == len(sides):
            return {
                "ok": False,
                "reason": ("no side could be searched, so this is not a "
                           "report that the part is absent"),
                "not_searched": not_searched,
            }

        found_on = sorted({m["side"] for m in matches})
        searched_sides = [s for s, _, _ in sides
                          if s not in [n["side"] for n in not_searched]]
        result = {
            "ok": True,
            "query": query,
            "scope": wanted,
            "sides_searched": searched_sides,
            "searched": searched,
            "unreadable_count": unreadable,
            "count": len(matches),
            "found_on": found_on,
            "components": matches,
        }
        # The "present on one side only" conclusion needs BOTH sides
        # searched. Drawing it from a half search would report a part
        # missing from a board nobody looked at.
        if wanted == "both" and not not_searched and len(found_on) == 1:
            result["note"] = ("present on the schematic but not the board"
                              if found_on == ["schematic"] else
                              "present on the board but not the schematic")
        else:
            result["note"] = ""
        if not_searched:
            result["not_searched"] = not_searched
            result["scope_warning"] = (
                f"{len(not_searched)} of {len(sides)} sides could not be "
                f"searched, so a part absent from the results may simply "
                f"be on the side that was not read")
        return result

    @mcp.tool()
    async def easyeda_align_components(
        designators: str = "", alignment: str = "left",
    ) -> dict[str, Any]:
        """Line placed components up along one edge or centre.

        ALIGNS ORIGINS, not visible edges. EasyEDA reports a
        component's position as its origin and nothing readable gives
        its extent on the board, so for a row of identical parts this is
        exactly edge alignment and for a mixed row it is not. Worth
        knowing before using it on parts of different sizes.

        Moves ONE axis. Aligning left changes x and leaves y alone,
        which is what makes it an alignment rather than a stacking.

        One read and one bulk write, whatever the count.

        Args:
            designators: comma separated, for example "R1,R2,R3".
            alignment: left, right, top, bottom, center_x or center_y.
                The centre modes use the midpoint of the outermost two,
                so the group keeps its position rather than drifting
                toward wherever most of the parts happen to be.
        """
        wanted = [d.strip() for d in str(designators or "").split(",")
                  if d.strip()]
        if len(wanted) < 2:
            return {"ok": False, "reason": (
                "name at least two components; one component has nothing "
                "to align to")}

        mode = str(alignment or "").strip().lower()
        if mode not in _ALIGNMENTS:
            return {"ok": False, "reason": (
                f"alignment must be one of: {', '.join(_ALIGNMENTS)}")}

        reply, found, missing, unreadable = await _components_by_designator(
            wanted)
        if not reply.get("ok"):
            return reply
        if len(found) < 2:
            return {"ok": False, "reason": (
                f"found {len(found)} of the {len(wanted)} named "
                f"components on the board, which is not enough to align. "
                f"Not found: {missing}"), "unreadable": unreadable}

        xs = [c["x"] for c in found.values()]
        ys = [c["y"] for c in found.values()]
        axis, target = {
            "left": ("x", min(xs)),
            "right": ("x", max(xs)),
            "top": ("y", max(ys)),
            "bottom": ("y", min(ys)),
            "center_x": ("x", (min(xs) + max(xs)) / 2.0),
            "center_y": ("y", (min(ys) + max(ys)) / 2.0),
        }[mode]

        changes = [
            {"primitive_id": c["primitive_id"], "changes": {axis: target}}
            for c in found.values() if c[axis] != target
        ]
        if not changes:
            return {"ok": True, "moved": 0, "axis": axis, "target": target,
                    "already_aligned": True, "not_found": missing,
                    "unreadable": unreadable}

        applied = _call("pcb.modify_components", {"changes": changes},
                        timeout=300.0)
        return {
            "ok": bool(applied.get("ok")),
            "verified_live": applied.get("verified_live"),
            "alignment": mode, "axis": axis, "target": target,
            "moved": len(changes),
            "not_found": missing,
            "unreadable": unreadable,
            "result": applied,
        }

    @mcp.tool()
    async def easyeda_distribute_components(
        designators: str = "", axis: str = "x",
    ) -> dict[str, Any]:
        """Space placed components evenly between the outermost two.

        The outermost two do not move: they define the span. Everything
        between them is spread at equal spacing, in the order their
        current positions put them, not the order they were named.
        Sorting by the given order would let a mistyped list reorder the
        board.

        Like the alignment tool, this works on ORIGINS rather than
        visible edges, so equal origin spacing means equal gaps only
        when the parts are the same size.

        Args:
            designators: comma separated, for example "R1,R2,R3,R4".
                At least three, since two are already as evenly spaced
                as two things can be.
            axis: x to spread horizontally, y vertically.
        """
        wanted = [d.strip() for d in str(designators or "").split(",")
                  if d.strip()]
        if len(wanted) < 3:
            return {"ok": False, "reason": (
                "name at least three components; two are already as "
                "evenly spaced as two things can be")}

        which = str(axis or "").strip().lower()
        if which not in ("x", "y"):
            return {"ok": False, "reason": "axis must be x or y"}

        reply, found, missing, unreadable = await _components_by_designator(
            wanted)
        if not reply.get("ok"):
            return reply
        if len(found) < 3:
            return {"ok": False, "reason": (
                f"found {len(found)} of the {len(wanted)} named "
                f"components on the board, which is not enough to "
                f"distribute. Not found: {missing}"),
                "unreadable": unreadable}

        ordered = sorted(found.values(), key=lambda c: c[which])
        first, last = ordered[0][which], ordered[-1][which]
        step = (last - first) / (len(ordered) - 1)

        changes = []
        for index, component in enumerate(ordered[1:-1], start=1):
            target = first + step * index
            if component[which] != target:
                changes.append({"primitive_id": component["primitive_id"],
                                "changes": {which: target}})

        if not changes:
            return {"ok": True, "moved": 0, "axis": which, "spacing": step,
                    "already_even": True, "not_found": missing,
                    "unreadable": unreadable}

        applied = _call("pcb.modify_components", {"changes": changes},
                        timeout=300.0)
        return {
            "ok": bool(applied.get("ok")),
            "verified_live": applied.get("verified_live"),
            "axis": which, "spacing": step,
            "span": [first, last],
            "moved": len(changes),
            "not_found": missing,
            "unreadable": unreadable,
            "result": applied,
        }

    @mcp.tool()
    async def easyeda_snap_components_to_grid(
        designators: str = "", grid: float = 25.0, confirm: bool = False,
    ) -> dict[str, Any]:
        """Move placed components onto the nearest grid point.

        The other half of ``easyeda_audit_off_grid_components``, which
        reports offsets and cannot correct them.

        DESTRUCTIVE, and quietly so. Every part moves a fraction of a
        grid step, so the board looks the same afterwards and a mistake
        does not show in a screenshot. A connector aligned to a panel
        cutout, a mounting hole on a customer's pattern and a part
        placed to a mechanical dimension are all off-grid deliberately,
        and nothing here can tell them from a slip. Name the parts
        rather than snapping everything unless the board really is
        meant to be entirely on-grid.

        Reports each move with its before and after, so a wrong snap can
        be undone by hand.

        Args:
            designators: comma separated, for example "R1,R2,C7". Empty
                means EVERY component on the board.
            grid: the grid pitch in mils. Must be positive.
            confirm: must be true for anything to move.
        """
        if not confirm:
            return {"ok": False, "reason": (
                "snapping moves components a small distance each, which "
                "does not show in a render. Pass confirm=True if that is "
                "intended.")}
        if grid <= 0:
            return {"ok": False, "reason": "grid must be positive"}

        named = [d.strip() for d in str(designators or "").split(",")
                 if d.strip()]
        reply, found, missing, unreadable = await _components_by_designator(
            named or None)
        if not reply.get("ok"):
            return reply
        if not found:
            return {"ok": False, "reason": (
                f"no components to snap. Not found: {missing}"
                if missing else "the board has no readable components"),
                "unreadable": unreadable}

        def _snapped(value: float) -> float:
            return round(value / grid) * grid

        changes, moves = [], []
        for designator, component in sorted(found.items()):
            x, y = _snapped(component["x"]), _snapped(component["y"])
            if x == component["x"] and y == component["y"]:
                continue
            changes.append({"primitive_id": component["primitive_id"],
                            "changes": {"x": x, "y": y}})
            moves.append({
                "designator": designator,
                "from": [component["x"], component["y"]],
                "to": [x, y],
                "moved_by": [x - component["x"], y - component["y"]],
            })

        if not changes:
            return {"ok": True, "moved": 0, "grid": grid,
                    "already_on_grid": True, "considered": len(found),
                    "not_found": missing, "unreadable": unreadable}

        applied = _call("pcb.modify_components", {"changes": changes},
                        timeout=300.0)
        return {
            "ok": bool(applied.get("ok")),
            "verified_live": applied.get("verified_live"),
            "grid": grid,
            "considered": len(found),
            "moved": len(changes),
            "moves": moves,
            "not_found": missing,
            "unreadable": unreadable,
            "result": applied,
        }

    return {k: v for k, v in locals().items() if callable(v)}
