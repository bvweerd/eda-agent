# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""PCB view, options, grids and selection.

Part of the pcb tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any

from ...bridge import get_bridge
from ..editor_options import run_options
from ..library import _mils
from . import (
    _DISPLAY_UNITS,
    _DRAW_MODE_ARG,
    _PCB_DRAW_MODE_KINDS,
    _PCB_EDIT_OPTIONS,
    _PCB_PASTE_OPTIONS,
    _PCB_ROUTE_OPTIONS,
    _PCB_VIEW_OPTIONS,
    _draw_mode_values,
    _draw_modes_out,
    _option_number_refusal,
)


def register(mcp):
    """Register these 15 pcb tools."""

    @mcp.tool()
    async def pcb_focus_board(board_path: str) -> dict[str, Any]:
        """Make a specific PCB the focused/current board.

        When several PcbDocs are open, the other PCB tools
        (`pcb_get_components`, `pcb_delete_object`, `pcb_delete_net`,
        `pcb_plan_placement`, `design_visual_review`, …) operate on the
        *focused* board, and `app_set_active_document` does NOT reliably set
        that for a PcbDoc. Call this first to point them all at the board
        you mean. (`pcb_place_components` already accepts `board_path`
        directly.)

        Args:
            board_path: Absolute path to the .PcbDoc to focus.

        Returns:
            Dict with ``focused`` and the resolved ``board`` file name.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.focus_board", {"board_path": board_path})

    @mcp.tool()
    async def pcb_set_view_configuration(name: str = "", board_path: str = "") -> dict[str, Any]:
        """Switch a board's view configuration, e.g. "Altium 3D Black".

        Sets the PCB Standard toolbar's view configuration combo (the one
        showing "Altium Standard 2D") through the interface, and reads it
        back, so a pick that did not take is reported.

        Args:
            name: The configuration as the combo lists it. Omit it to
                read the current one; a name not on the list is refused
                with the names that are.
            board_path: Focus this .PcbDoc first. Omit it to act on the
                board already in front.
        """
        import os

        from ...ui import menu
        from ..uiauto import _altium_pid

        pid, problem = _altium_pid(reads_only=not name)
        if problem is not None:
            return problem
        bridge = get_bridge()
        if board_path:
            focused = await bridge.send_command_async("pcb.focus_board", {"board_path": board_path})
            if not (focused or {}).get("focused", True):
                return {"ok": False, "reason": "could not focus that board", "focus": focused}

        async def front() -> str:
            doc = await bridge.send_command_async(
                "application.get_active_document", {"front": "true"}
            )
            return (doc or {}).get("file_path") or ""

        def same(a: str, b: str) -> bool:
            return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))

        # The combo belongs to whichever board is in front, and another
        # session can bring a different one forward between the focus and
        # the click: measured, a switch meant for a scratch board landed
        # on another session's board. So the front board is checked just
        # before and named afterwards.
        before = await front()
        if board_path and not same(before, board_path):
            return {
                "ok": False,
                "front_document": before,
                "reason": (
                    f"{board_path} is not the board in front, so the toolbar "
                    "would change another one. Nothing was changed"
                ),
            }
        result = menu.set_view_configuration(pid, name)
        after = await front()
        result["front_document"] = before
        if after and not same(after, before):
            result["ok"] = False
            result["warning"] = (
                f"the board in front changed from {before} to {after} "
                "during the switch, so the change may have landed on "
                f"{after}. Read it with no name to see"
            )
        return result

    @mcp.tool()
    async def pcb_set_grids(
        snap_x: float | None = None,
        snap_y: float | None = None,
        track: float | None = None,
        via: float | None = None,
        visible: float | None = None,
        visible_big: float | None = None,
        dot_grid: bool | None = None,
        visible_big_factor: float | None = None,
        snap_unit: str | None = None,
        visible_unit: str | None = None,
        visible_big_unit: str | None = None,
        fine_color: str | None = None,
        coarse_color: str | None = None,
        fine_style: str | None = None,
        coarse_style: str | None = None,
    ) -> dict[str, Any]:
        """Read, or set, the active board's grids, in mils, and their look.

        Call with nothing to read. A .PcbLib in front is acted on, never
        another open board. Every value set is read back, and any
        that did not take is listed in ``not_applied``. The grid for
        moving parts (``component_x`` / ``component_y``) is read only: it
        follows the snap grid. obj_set_grid is the schematic's grid.

        Args:
            snap_x: Snap grid across.
            snap_y: Snap grid up.
            track: Grid for routing tracks.
            via: Grid for placing vias.
            visible: The fine visible grid.
            visible_big: The coarse visible grid.
            dot_grid: Draw the visible grid as dots (True) or lines.
            visible_big_factor: The coarse visible grid as a multiple of
                the snap grid (Altium's grid editor offers 2, 5 and 10).
                The fine one's (``visible_factor``) is read only.
            snap_unit / visible_unit / visible_big_unit: "mm" or "mil",
                the unit each grid is shown and stepped in.
            fine_color / coarse_color: "#RRGGBB", the colour of the fine
                and the coarse visible grid.
            fine_style / coarse_style: "lines", "dots" or "none" (not
                drawn). dot_grid sets the fine style too: give one.

        Returns:
            ``snap_x``, ``snap_y``, ``component_x``, ``component_y``,
            ``track``, ``via``, ``visible``, ``visible_big``,
            ``visible_factor``, ``visible_big_factor``, ``snap_unit``,
            ``visible_unit``, ``visible_big_unit``, ``dot_grid``,
            ``fine_color``, ``coarse_color``, ``fine_style``,
            ``coarse_style``, ``document`` and ``not_applied``.
        """
        params: dict[str, Any] = {}
        for key, value in (
            ("snap_x", snap_x),
            ("snap_y", snap_y),
            ("track", track),
            ("via", via),
            ("visible", visible),
            ("visible_big", visible_big),
        ):
            if value is None:
                continue
            if value <= 0:
                return {"ok": False, "reason": f"{key} is more than 0 mils"}
            params[key] = repr(float(value))
        if dot_grid is not None:
            params["dot_grid"] = "true" if dot_grid else "false"
        if visible_big_factor is not None:
            if visible_big_factor <= 0:
                return {"ok": False, "reason": "visible_big_factor is more than 0"}
            params["visible_big_factor"] = repr(float(visible_big_factor))
        for key, value in (
            ("snap_unit", snap_unit),
            ("visible_unit", visible_unit),
            ("visible_big_unit", visible_big_unit),
        ):
            if value is None:
                continue
            if value.strip().lower() not in ("mm", "mil"):
                return {"ok": False, "reason": f"{key} is mm or mil"}
            params[key] = value.strip().lower()
        for key, value in (("fine_color", fine_color), ("coarse_color", coarse_color)):
            if value is None:
                continue
            digits = value.strip().lstrip("#")
            if len(digits) != 6 or any(c not in "0123456789abcdefABCDEF" for c in digits):
                return {"ok": False, "reason": f"{key} is #RRGGBB"}
            params[key] = "#" + digits.upper()
        for key, value in (("fine_style", fine_style), ("coarse_style", coarse_style)):
            if value is None:
                continue
            if value.strip().lower() not in ("lines", "dots", "none"):
                return {"ok": False, "reason": f"{key} is lines, dots or none"}
            params[key] = value.strip().lower()
        if dot_grid is not None and fine_style is not None:
            return {
                "ok": False,
                "reason": "dot_grid sets the fine style: give fine_style or dot_grid",
            }
        if not params:
            # A read: said as one, so the bridge does not record the board
            # as edited by it.
            params["action"] = "read"
        return await get_bridge().send_command_async("pcb.set_grids", params)

    @mcp.tool()
    async def pcb_view_options(
        show_pad_nets: bool | None = None,
        show_pad_numbers: bool | None = None,
        show_via_nets: bool | None = None,
        show_test_points: bool | None = None,
        single_layer_mode: bool | None = None,
        show_special_strings: bool | None = None,
        highlight_in_net_color: bool | None = None,
        highlight_full: bool | None = None,
        highlight_whole_net: bool | None = None,
        show_component_reference_point: bool | None = None,
        plane_draw_mode: int | None = None,
        pad_types_display: int | None = None,
        from_tos_display: int | None = None,
        layer_name_display: int | None = None,
        draft_track_threshold_mils: float | None = None,
        show_invisible_objects: bool | None = None,
        transparent_layers: bool | None = None,
        clean_redraw: bool | None = None,
        redraw_layer_on_toggle: bool | None = None,
        text_as_box_below: int | None = None,
        pad_net_font: str | None = None,
        pad_net_min_font_size: int | None = None,
        pad_net_font_color: int | None = None,
        pad_net_font_background: int | None = None,
        default_truetype_font: str | None = None,
        board_area_color: int | None = None,
        board_line_color: int | None = None,
        sheet_area_color: int | None = None,
        sheet_line_color: int | None = None,
        draw_modes: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Read, or set, how the board editor draws a board: net names
        and numbers on pads and vias, test points, single layer mode,
        special strings shown as their values, and net highlighting.

        These are Altium's own preferences and apply to every board. A
        board or .PcbLib must be open. Call with nothing to read; every
        option set is read back.

        Args:
            show_pad_nets: Net names on pads.
            show_pad_numbers: Pad numbers on pads.
            show_via_nets: Net names on vias.
            show_test_points: Mark test points.
            single_layer_mode: Show only the current layer.
            show_special_strings: Show special strings as their values.
            highlight_in_net_color: Highlight a net in its own colour.
            highlight_full: Highlight with a solid fill.
            highlight_whole_net: Highlight every object of the net.
            show_component_reference_point: Mark each part's origin.
            plane_draw_mode: How internal planes are drawn (Altium's
                number: read the current one first).
            pad_types_display: How pad types are shown (Altium's number).
            from_tos_display: How connection lines are drawn (Altium's
                number).
            layer_name_display: How layer names are shown on the layer
                tabs (Altium's number).
            draft_track_threshold_mils: Tracks narrower than this are
                drawn in outline in draft mode.
            show_invisible_objects: Draw objects on hidden layers too.
            transparent_layers: Draw layers see-through.
            clean_redraw: Clear the view before each redraw.
            redraw_layer_on_toggle: Redraw when a layer is switched.
            text_as_box_below: Text smaller than this many pixels is
                drawn as a box.
            pad_net_font: Font of the net names and numbers drawn on pads
                and vias; pad_net_min_font_size the smallest size it is
                drawn at.
            pad_net_font_color / pad_net_font_background: Its colours.
            default_truetype_font: TrueType font new board text starts
                with.
            board_area_color, board_line_color, sheet_area_color,
                sheet_line_color: Colours of the board area and outline
                and of the sheet area and border.
                Colours are Altium's numbers: red + 256 * green +
                65536 * blue, 0 to 16777215.
            draw_modes: {kind: "full" | "draft" | "hidden"}; kinds arc,
                fill, pad, polygon, dimension, text, track, via,
                coordinate, region, body. Editor-wide (every open board
                and library, not saved): read it first, put it back.

        Returns:
            ``options`` (each option by these names), ``draw_modes``
            (every kind), ``changed``, ``not_applied``, ``refused`` and
            ``unknown``.
        """
        draw_values, refusal = _draw_mode_values(draw_modes)
        if refusal:
            return refusal
        refusal = _option_number_refusal(
            {
                "text_as_box_below": text_as_box_below,
                "pad_net_min_font_size": pad_net_min_font_size,
            },
            {
                "pad_net_font_color": pad_net_font_color,
                "pad_net_font_background": pad_net_font_background,
                "board_area_color": board_area_color,
                "board_line_color": board_line_color,
                "sheet_area_color": sheet_area_color,
                "sheet_line_color": sheet_line_color,
            },
        )
        if refusal:
            return refusal
        names = dict(_PCB_VIEW_OPTIONS)
        names.update({_DRAW_MODE_ARG + kind: "DrawMode." + kind for kind in _PCB_DRAW_MODE_KINDS})
        reply = await run_options(
            "pcb.editor_options",
            names,
            {
                "show_pad_nets": show_pad_nets,
                "show_pad_numbers": show_pad_numbers,
                "show_via_nets": show_via_nets,
                "show_test_points": show_test_points,
                "single_layer_mode": single_layer_mode,
                "show_special_strings": show_special_strings,
                "highlight_in_net_color": highlight_in_net_color,
                "highlight_full": highlight_full,
                "highlight_whole_net": highlight_whole_net,
                "show_component_reference_point": show_component_reference_point,
                "plane_draw_mode": plane_draw_mode,
                "pad_types_display": pad_types_display,
                "from_tos_display": from_tos_display,
                "layer_name_display": layer_name_display,
                "draft_track_threshold_mils": None
                if draft_track_threshold_mils is None
                else float(draft_track_threshold_mils),
                "show_invisible_objects": show_invisible_objects,
                "transparent_layers": transparent_layers,
                "clean_redraw": clean_redraw,
                "redraw_layer_on_toggle": redraw_layer_on_toggle,
                "text_as_box_below": text_as_box_below,
                "pad_net_font": pad_net_font,
                "pad_net_min_font_size": pad_net_min_font_size,
                "pad_net_font_color": pad_net_font_color,
                "pad_net_font_background": pad_net_font_background,
                "default_truetype_font": default_truetype_font,
                "board_area_color": board_area_color,
                "board_line_color": board_line_color,
                "sheet_area_color": sheet_area_color,
                "sheet_line_color": sheet_line_color,
                **draw_values,
            },
        )
        return _draw_modes_out(reply)

    @mcp.tool()
    async def pcb_edit_options(
        rotation_step: float | None = None,
        protect_locked: bool | None = None,
        select_only_visible: bool | None = None,
        click_clears_selection: bool | None = None,
        double_click_runs_inspector: bool | None = None,
        snap_to_centre: bool | None = None,
        allow_duplicate_designators: bool | None = None,
        auto_pan: bool | None = None,
        drag_mode: int | None = None,
        component_move: int | None = None,
        confirm_delete: bool | None = None,
        confirm_global_edit: bool | None = None,
        confirm_drag: bool | None = None,
        confirm_selection_memory_clear: bool | None = None,
        shift_to_select: bool | None = None,
        global_edit_includes_arcs: bool | None = None,
        pick_nearest_component: bool | None = None,
        defaults_permanent: bool | None = None,
        check_board_on_load: bool | None = None,
        netlist_remove_unconnected_parts: bool | None = None,
        netlist_remove_unconnected_objects: bool | None = None,
        netlist_check_footprints: bool | None = None,
        netlist_check_comments: bool | None = None,
        auto_pan_mode: int | None = None,
        auto_pan_step: int | None = None,
        auto_pan_big_step: int | None = None,
        auto_pan_speed: int | None = None,
        pour_redraw_threshold: int | None = None,
        online_drc: bool | None = None,
    ) -> dict[str, Any]:
        """Read, or set, how the board editor behaves while editing.

        These are Altium's own preferences and apply to every board. A
        board must be open. Call with nothing to read; every option set
        is read back. ``undo_levels`` is read only.

        Args:
            rotation_step: Degrees per rotate (Space), 0 or more.
            protect_locked: Locked objects cannot be moved or deleted.
            select_only_visible: Selection takes visible objects only.
            click_clears_selection: A click on empty space clears the
                selection.
            double_click_runs_inspector: Double-click opens the
                Inspector instead of the properties.
            snap_to_centre: Objects are picked up by their centre.
            allow_duplicate_designators: Parts may share a designator.
            auto_pan: Pan the view when dragging to its edge.
            drag_mode: What follows a dragged track (Altium's number).
            component_move: What a moved part takes with it (Altium's
                number).
            confirm_delete / confirm_global_edit / confirm_drag /
                confirm_selection_memory_clear: Ask before a delete, a
                change to many objects, dragging a selection, or clearing
                a selection memory.
            shift_to_select: Objects are picked only with Shift held.
            global_edit_includes_arcs: A change to tracks takes arcs along.
            pick_nearest_component: A click picks the nearest component.
            defaults_permanent: Object defaults stay as set, not taken
                from the last object placed.
            check_board_on_load: Check a board's objects when it opens.
            netlist_remove_unconnected_parts /
                netlist_remove_unconnected_objects: A netlist load removes
                components the netlist leaves out, and copper on no net.
            netlist_check_footprints / netlist_check_comments: A netlist
                load checks footprints and comments.
            auto_pan_mode: How the view pans at its edge (Altium's
                number); auto_pan_step, auto_pan_big_step (Shift held)
                and auto_pan_speed its steps and speed.
            pour_redraw_threshold: Pours of more pieces than this are drawn
                as outlines while they are edited.
            online_drc: Altium's Online DRC preference (PCB Editor >
                General): every object placed or changed is checked as it
                goes. Switching it off speeds up bulk edits a lot; read it
                first and put it back afterwards.

        Returns:
            ``options`` (each option by these names), ``changed``,
            ``not_applied``, ``refused`` and ``unknown``.
        """
        if rotation_step is not None and rotation_step < 0:
            return {"ok": False, "reason": "rotation_step is 0 or more"}
        refusal = _option_number_refusal(
            {
                "drag_mode": drag_mode,
                "component_move": component_move,
                "auto_pan_mode": auto_pan_mode,
                "auto_pan_step": auto_pan_step,
                "auto_pan_big_step": auto_pan_big_step,
                "auto_pan_speed": auto_pan_speed,
                "pour_redraw_threshold": pour_redraw_threshold,
            },
            {},
        )
        if refusal:
            return refusal
        return await run_options(
            "pcb.editor_options",
            _PCB_EDIT_OPTIONS,
            {
                "rotation_step": None if rotation_step is None else float(rotation_step),
                "protect_locked": protect_locked,
                "select_only_visible": select_only_visible,
                "click_clears_selection": click_clears_selection,
                "double_click_runs_inspector": double_click_runs_inspector,
                "snap_to_centre": snap_to_centre,
                "allow_duplicate_designators": allow_duplicate_designators,
                "auto_pan": auto_pan,
                "drag_mode": drag_mode,
                "component_move": component_move,
                "confirm_delete": confirm_delete,
                "confirm_global_edit": confirm_global_edit,
                "confirm_drag": confirm_drag,
                "confirm_selection_memory_clear": confirm_selection_memory_clear,
                "shift_to_select": shift_to_select,
                "global_edit_includes_arcs": global_edit_includes_arcs,
                "pick_nearest_component": pick_nearest_component,
                "defaults_permanent": defaults_permanent,
                "check_board_on_load": check_board_on_load,
                "netlist_remove_unconnected_parts": netlist_remove_unconnected_parts,
                "netlist_remove_unconnected_objects": netlist_remove_unconnected_objects,
                "netlist_check_footprints": netlist_check_footprints,
                "netlist_check_comments": netlist_check_comments,
                "auto_pan_mode": auto_pan_mode,
                "auto_pan_step": auto_pan_step,
                "auto_pan_big_step": auto_pan_big_step,
                "auto_pan_speed": auto_pan_speed,
                "pour_redraw_threshold": pour_redraw_threshold,
                "online_drc": online_drc,
            },
        )

    @mcp.tool()
    async def pcb_paste_options(
        paste_same_net: bool | None = None,
        paste_same_class: bool | None = None,
        paste_same_layer: bool | None = None,
        paste_same_designator: bool | None = None,
        repeat_count: int | None = None,
        repeat_increment: str | None = None,
        repeat_circular: bool | None = None,
        repeat_angle: float | None = None,
        repeat_rotate: bool | None = None,
        repeat_x_mils: float | None = None,
        repeat_y_mils: float | None = None,
    ) -> dict[str, Any]:
        """Read, or set, what the board editor keeps when pasting, and
        its paste array (Paste Special > Paste Array): how many
        instances, how designators step, and a line or circle of them.

        These are Altium's own preferences and apply to every board. A
        board must be open. Call with nothing to read; every option set
        is read back.

        Args:
            paste_same_net / paste_same_class / paste_same_layer /
                paste_same_designator: Pasted objects keep their net,
                classes, layer and designators.
            repeat_count: How many instances a paste array places.
            repeat_increment: How each instance's designator steps, e.g.
                "1".
            repeat_circular: Lay the instances on a circle instead of a
                line.
            repeat_angle: Degrees between instances on a circle.
            repeat_rotate: Turn each instance on a circle with it.
            repeat_x_mils / repeat_y_mils: Step between instances in a
                line; may be negative.

        Returns:
            ``options`` (each option by these names), ``changed``,
            ``not_applied``, ``refused`` and ``unknown``.
        """
        refusal = _option_number_refusal({"repeat_count": repeat_count}, {})
        if refusal:
            return refusal
        if repeat_angle is not None and repeat_angle < 0:
            return {"ok": False, "reason": "repeat_angle is 0 or more"}
        reply = await run_options(
            "pcb.editor_options",
            _PCB_PASTE_OPTIONS,
            {
                "paste_same_net": paste_same_net,
                "paste_same_class": paste_same_class,
                "paste_same_layer": paste_same_layer,
                "paste_same_designator": paste_same_designator,
                "repeat_count": repeat_count,
                "repeat_increment": repeat_increment,
                "repeat_circular": repeat_circular,
                "repeat_angle": None if repeat_angle is None else float(repeat_angle),
                "repeat_rotate": repeat_rotate,
                # Altium keeps the steps at 10000 to the mil (measured: 1000 mils
                # read 10000000).
                "repeat_x_mils": None if repeat_x_mils is None else float(repeat_x_mils) * 10000,
                "repeat_y_mils": None if repeat_y_mils is None else float(repeat_y_mils) * 10000,
            },
        )
        options = reply.get("options") if isinstance(reply, dict) else None
        if isinstance(options, dict):
            for key in ("repeat_x_mils", "repeat_y_mils"):
                if isinstance(options.get(key), (int, float)):
                    options[key] = options[key] / 10000
        return reply

    @mcp.tool()
    async def pcb_route_options(
        route_mode: int | None = None,
        plow_through_pours: bool | None = None,
        auto_via: bool | None = None,
        shove_depth: int | None = None,
        lock_pre_routes: bool | None = None,
        delete_dead_ends: bool | None = None,
        smart_track_ends: bool | None = None,
    ) -> dict[str, Any]:
        """Read, or set, the board editor's routing preferences.

        These are Altium's own preferences and apply to every board. A
        board must be open. Call with nothing to read; every option set
        is read back.

        Args:
            route_mode: The interactive routing conflict mode (Altium's
                number: ignore, walkaround, push ...; read it first).
            plow_through_pours: Route through pours rather than around.
            auto_via: Add a via when the routing layer changes.
            shove_depth: How far placement may push other parts.
            lock_pre_routes: Keep existing routes when re-routing.
            delete_dead_ends: Remove track stubs left after a reroute.
            smart_track_ends: Track ends follow the connection they make.

        Returns:
            ``options`` (each option by these names), ``changed``,
            ``not_applied``, ``refused`` and ``unknown``.
        """
        for key, value in (("route_mode", route_mode), ("shove_depth", shove_depth)):
            if value is not None and value < 0:
                return {"ok": False, "reason": f"{key} is 0 or more"}
        return await run_options(
            "pcb.editor_options",
            _PCB_ROUTE_OPTIONS,
            {
                "route_mode": route_mode,
                "plow_through_pours": plow_through_pours,
                "auto_via": auto_via,
                "shove_depth": shove_depth,
                "lock_pre_routes": lock_pre_routes,
                "delete_dead_ends": delete_dead_ends,
                "smart_track_ends": smart_track_ends,
            },
        )

    @mcp.tool()
    async def pcb_board_options(
        polygon_name_template: int | None = None,
        display_unit: str | None = None,
    ) -> dict[str, Any]:
        """Read, or set, settings saved in the active board: the template
        new pours are named from, (read only) whether split planes are
        made automatically, and the unit Altium shows coordinates in.

        Also acts on a .PcbLib in front (its own board, never another):
        there only the display unit, the pour settings read null.

        Args:
            polygon_name_template: Altium's number for the naming
                template (read the current one first). A pour with
                AutoGenerateName set takes its name from it.
            display_unit: "mil", "mm" or "toggle" (the other one, as
                Ctrl+Q): the unit of the status bar and dialogs. Not the
                session's length unit, which length_units sets.

        Returns:
            ``polygon_name_template``, ``automatic_split_planes``,
            ``display_unit`` ("mil" or "mm"), ``display_unit_raw``
            (Altium's number: 0 mm, 1 mil), ``changed`` and ``not_applied``.
        """
        params: dict[str, Any] = {}
        if polygon_name_template is not None:
            if polygon_name_template < 0:
                return {"ok": False, "reason": "polygon_name_template is 0 or more"}
            params["polygon_name_template"] = str(polygon_name_template)
        if display_unit is not None:
            unit = display_unit.strip().lower() if isinstance(display_unit, str) else ""
            if unit not in _DISPLAY_UNITS:
                return {"ok": False, "reason": "display_unit is mil, mm or toggle"}
            params["display_unit"] = unit
        return await get_bridge().send_command_async("pcb.board_options", params)

    @mcp.tool()
    async def pcb_make_paste_grid(
        designator: str,
        pad_name: str,
        min_grid_size_mils: float = 15,
        min_gap_mils: float = 5,
        min_coverage_pct: float = 60.0,
    ) -> dict[str, Any]:
        """Split one pad's solder-paste opening into a regular grid of
        smaller fills, typically for a QFN/DFN exposed pad. Use the
        stencil pattern from the IC's datasheet when it gives one;
        this tool only does a regular grid.

        Args:
            designator: Component designator, e.g. ``"U5"``.
            pad_name: Pad name on that component. Check the footprint
                for an exposed pad's name.
            min_grid_size_mils: Starting block size; raised in 5-mil
                steps until coverage is met.
            min_gap_mils: Minimum gap between blocks.
            min_coverage_pct: Target paste coverage, % of pad area.

        Returns:
            ``{designator, pad_name, grid_x, grid_y, grid_size_mils,
            gap_x_mils, gap_y_mils, fills_placed, coverage_pct}``. The
            pad's own paste opening is suppressed with a manual
            negative paste-mask expansion before the fills go down.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.make_paste_grid",
            {
                "designator": designator,
                "pad_name": pad_name,
                "min_grid_size_mils": _mils(min_grid_size_mils),
                "min_gap_mils": _mils(min_gap_mils),
                "min_coverage_pct": str(float(min_coverage_pct)),
            },
            timeout=30.0,
        )

    @mcp.tool()
    async def pcb_clear_guides() -> dict[str, Any]:
        """Remove every placement guide and snap point from the active board.

        Altium's SDK lets scripts delete guides but not add them; add
        them in the editor.
        """
        return await get_bridge().send_command_async("pcb.guides", {"action": "delete_all"})

    @mcp.tool()
    async def pcb_local_grid(
        action: str,
        x: float = 0,
        y: float = 0,
        name: str = "",
        step_x: float | None = None,
        step_y: float | None = None,
        rotation: float | None = None,
        angular_step: float | None = None,
        radial_step: float | None = None,
        min_radius: float | None = None,
        max_radius: float | None = None,
        start_angle: float | None = None,
        end_angle: float | None = None,
        width: float | None = None,
        height: float | None = None,
    ) -> dict[str, Any]:
        """Add a cartesian or polar grid for one area, list or delete grids, or read the grid at a point.

        A polar grid places parts on circles and spokes about a centre, as
        on a round board; a cartesian grid can be rotated. A local grid
        wins over the board grid in its area.

        Args:
            action: ``add_cartesian``, ``add_polar``, ``at`` (the grid that
                applies at x, y), ``list`` (every grid), ``delete`` (the
                grids named ``name``) or ``delete_all`` (every user grid).
            x, y: The grid origin (the centre of a polar grid), absolute.
            name: The grid's name. A new grid is stored with its kind at
                the end, _cart or _pol; list and delete take the name with
                or without it. A grid without the tag (made in Altium) is
                listed with kind unknown and without steps or extent.
            step_x, step_y, rotation: Cartesian steps and its angle.
            width, height: How far a cartesian grid reaches from its
                origin in each direction (one quadrant's size).
            angular_step, radial_step, min_radius, max_radius,
            start_angle, end_angle: Polar angles in degrees, the step and
                radii as lengths.
        """
        actions = ("add_cartesian", "add_polar", "at", "list", "delete", "delete_all")
        if action not in actions:
            return {"ok": False, "reason": f"action is {', '.join(actions)}"}
        if action == "delete" and not name.strip():
            return {"ok": False, "reason": "delete needs the grid's name; list names them"}
        params = {"action": action, "x": str(x), "y": str(y), "name": name}
        for key, value in (
            ("step_x", step_x),
            ("step_y", step_y),
            ("rotation", rotation),
            ("width", width),
            ("height", height),
            ("angular_step", angular_step),
            ("radial_step", radial_step),
            ("min_radius", min_radius),
            ("max_radius", max_radius),
            ("start_angle", start_angle),
            ("end_angle", end_angle),
        ):
            if value is not None:
                params[key] = str(value)
        return await get_bridge().send_command_async("pcb.local_grid", params)

    @mcp.tool()
    async def pcb_get_selected_objects(
        properties: str = "ObjectId,X,Y,Layer,Net",
    ) -> dict[str, Any]:
        """Get properties of currently selected objects on the active PCB.

        Reads Altium's selection list, not the board: the quick way to
        read what is selected (``obj_query`` with ``Selected=true`` checks
        every object; ``pcb_get_copper(selected=True)`` gives geometry).

        Args:
            properties: Comma-separated property names to return; any
                name ``obj_query`` reads, e.g. ObjectId, X, Y, X1, Y1, X2,
                Y2, Layer, Net, Width, Name, Rotation, HoleSize, TopXSize,
                TopYSize, Size, Pattern, SourceDesignator, Text,
                Descriptor, Selected. A misspelt name reads blank.

        Returns:
            Dictionary with "objects" array and "count"
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.get_selected_objects",
            {"properties": properties},
        )
        return result

    @mcp.tool()
    async def pcb_snap_to_grid(
        designator: str,
        grid_size: float = 50,
    ) -> dict[str, Any]:
        """Snap a component to the nearest grid point.

        Rounds the component's X and Y position to the nearest multiple
        of the specified grid size.

        Args:
            designator: Component reference designator (e.g., "U1", "R5")
            grid_size: Grid spacing in mils (default 50)

        Returns:
            Dictionary with designator, old and new positions, and grid_size
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.snap_to_grid",
            {"designator": designator, "grid_size": _mils(grid_size)},
        )
        return result

    @mcp.tool()
    async def pcb_view(
        action: str = "get",
        left: float | None = None,
        bottom: float | None = None,
        right: float | None = None,
        top: float | None = None,
    ) -> dict[str, Any]:
        """Read or set the area of the board the PCB editor shows.

        Save the user's view with ``action="get"``, zoom wherever the work
        needs, then put the view back with ``action="set"`` and the saved
        ``left``, ``bottom``, ``right``, ``top``.

        Args:
            action: "get" (the default) reads the view; "set" zooms the
                editor on the rectangle given.
            left, bottom, right, top: the rectangle for "set", in mils
                (board coordinates, kept to 0.0001 mil).

        Returns:
            ``left``, ``bottom``, ``right``, ``top``, ``width`` and
            ``height`` of the view in mils. After "set" these are read back
            from the editor: Altium fits the rectangle to the window's
            shape, so the view shown is larger than the one asked for on
            one axis. The view moves in fixed steps; "set" also returns
            ``centre_error_mils``, at most half a step. A rectangle
            read by "get" after any zoom puts that view back exactly. On a
            board just opened, "get" reads the view saved in the file, which
            Altium refits to the window on the first zoom. A missing side,
            right <= left or top <= bottom is refused (BAD_RECT). View state
            only; the board is not marked modified.
        """
        act = (action or "get").strip().lower()
        if act == "get":
            return await get_bridge().send_command_async("pcb.view", {"action": "get"})
        if act != "set":
            return {"success": False, "error": "BAD_ACTION", "reason": 'action is "get" or "set"'}
        sides = {"left": left, "bottom": bottom, "right": right, "top": top}
        missing = [k for k, v in sides.items() if v is None]
        if missing:
            return {
                "success": False,
                "error": "BAD_RECT",
                "reason": "set needs " + ", ".join(missing),
            }
        if right <= left or top <= bottom:
            return {
                "success": False,
                "error": "BAD_RECT",
                "reason": "right must be above left and top above bottom",
            }
        params = {"action": "set"}
        params.update({k: f"{float(v):.4f}" for k, v in sides.items()})
        return await get_bridge().send_command_async("pcb.view", params)

    @mcp.tool()
    async def pcb_pick(
        action: str = "object",
        prompt: str = "",
        x: float | None = None,
        y: float | None = None,
        kinds: Any | None = None,
        timeout_s: float = 120.0,
    ) -> dict[str, Any]:
        """Let the user pick a point or an object in Altium, and read what it is.

        "location" and "object" WAIT FOR THE USER TO CLICK in Altium: tell
        them what to click before the call. The board or PCB library must
        be the document in front (a PcbLib: the footprint being edited).
        The bridge answers nothing else until the click; Esc in Altium
        cancels. Nothing is changed.

        Args:
            action: "location" waits for a click on a point; "object" (the
                default) for a click on an object; "object_at" gives the
                object at x, y at once, asking the user only when several
                objects are there.
            prompt: the status bar text Altium shows while it waits.
            x, y: the point for "object_at", in absolute board coordinates
                (the frame of obj_query's X and Y, not from the origin).
            kinds: the kinds a pick may return, a list or text with commas:
                track, arc, via, pad, fill, region, text, polygon,
                component, body, dimension, connection, split_plane.
                Default: all but the last two; then a click inside a
                placed part can answer the part: ask for pad for pads.
            timeout_s: how long each wait for the reply lasts, in seconds.

        Returns:
            For "location": ``cancelled`` (Esc), ``x``, ``y``,
            ``from_origin`` (from the board origin, the editor origin in a
            library) and ``origin``. For an object: ``found`` (false when
            the click hit no object of those kinds, or on Esc), ``kind``,
            ``object_type``, ``layer``, ``net`` (copper kinds), ``name``
            or ``text``, ``x`` / ``y`` where the kind has a position (a
            track gives ``x1``..``y2``), ``bounds``, ``component`` (its
            owner), ``in_component``, ``in_polygon``,
            ``is_free_primitive``, and ``filter``:
            ``BoundsLeft=..|BoundsBottom=..`` in mils, which obj_query and
            obj_modify take with ``object_type`` to reach that object.
            Lengths are in the session unit. Layers past Mechanical16 may
            not be pickable.
        """
        act = (action or "object").strip().lower()
        if act not in ("location", "object", "object_at"):
            return {
                "success": False,
                "error": "BAD_ACTION",
                "reason": 'action is "location", "object" or "object_at"',
            }
        params: dict[str, str] = {"action": act}
        if prompt:
            params["prompt"] = prompt
        if act == "object_at":
            if x is None or y is None:
                return {
                    "success": False,
                    "error": "MISSING_PARAM",
                    "reason": "object_at needs x and y",
                }
            params["x"] = f"{float(x):.4f}"
            params["y"] = f"{float(y):.4f}"
        if isinstance(kinds, str):
            names = kinds.strip().strip("[]").replace('"', "").split(",")
        else:
            names = [str(k) for k in (kinds or [])]
        names = [k.strip() for k in names if k.strip()]
        if names:
            params["kinds"] = ",".join(names)
        # A person has to click: each wait is far longer than a read's.
        wait = max(1.0, float(timeout_s or 120.0))
        return await get_bridge().send_command_async("pcb.pick", params, timeout=wait)
