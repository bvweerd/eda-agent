# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Schematic sheets: size, options, symbols, templates and documents.

Part of the generic tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any, Optional

from ...bridge import get_bridge
from ...prjpcb import removals_together
from ..bulk import bulk_items_by
from ..editor_options import run_options
from ..library import _mils
from . import (
    _NOT_REOPENED,
    _SCH_EDITOR_OPTIONS,
    _SCH_MARGINS,
    _SHEET_STYLES_SETTABLE,
    FILE_FIELD_SEPARATOR,
    RULE_FIELD_SEPARATOR,
    TEMPLATE_PARAMETER_ACTIONS,
    _add_rule_fields,
    _bgr_to_hex,
    _hex_to_bgr,
    _outside_sheet_report,
    _reopen_sheet,
    _rule_row,
    bad_filter,
    filter_problem,
    rule_fields,
    rule_text,
    template_guid,
    typed_line_breaks,
)


def register(mcp):
    """Register these 17 generic tools."""

    @mcp.tool()
    async def proj_add_sheet(
        name: str = "NewSheet",
        project_path: str = "",
    ) -> dict[str, Any]:
        """Create a new schematic sheet and add it to a project.

        The sheet is created in the same directory as the project file.
        Refused (FILE_EXISTS) when a file of that name is already there,
        as one removed with proj_delete_sheet is: it would open with its
        old drawing. Refused (NO_PROJECT) when no project is named and
        the focused document belongs to none, as a library opened on its
        own does.

        Args:
            name: Name for the new sheet (without .SchDoc extension).
                  Default "NewSheet".
            project_path: The open project to add it to; empty means the
                focused project.

        Returns:
            ``path``, ``project_path``, ``saved``, ``added_to_project``
            (read back from the project's document list) and
            ``project_saved``; ``success`` only when saved and added.
        """
        bridge = get_bridge()
        params = {"name": name}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async("generic.add_sheet", params)
        return result

    @mcp.tool()
    @bulk_items_by(removals_together(
        "generic.delete_sheet",
        lambda a: {"file_path": a["file_path"]} if a.get("file_path") else None))
    async def proj_delete_sheet(
        file_path: str,
    ) -> dict[str, Any]:
        """Remove a schematic sheet from the focused project.

        Safety check: refuses to remove the last remaining schematic sheet.
        The file is removed from the project but not deleted from disk, and
        closed unless it has unsaved edits. The project file is saved and
        read back, and Altium writes it fresh when its save left the
        sheet in it, as proj_remove_document does.

        Args:
            file_path: Full path to the .SchDoc file to remove

        Returns:
            ``removed``, ``project_saved`` and ``in_project_file`` (the
            file on disk still lists it); ``success`` only when it does not.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.delete_sheet",
            {"file_path": file_path},
        )
        from ...prjpcb import finish_removal
        return await finish_removal(bridge, result)

    @mcp.tool()
    async def sch_save_copy_as(
        target_path: str,
        source_path: str = "",
        overwrite: bool = False,
        add_to_project: str = "",
    ) -> dict[str, Any]:
        """Write an open schematic sheet to another path, as File > Save
        Copy As.

        The copy holds the sheet as it is in Altium, unsaved edits
        included; the open sheet keeps its path, project and modified
        state. Altium writes the file. Refused: a target open in Altium,
        a folder that does not exist, an existing target unless
        ``overwrite``.

        Args:
            target_path: Full path of the .SchDoc to write.
            source_path: The open sheet to copy. Default: the schematic
                in front.
            overwrite: Replace a target that exists.
            add_to_project: A .PrjPcb to add the copy to. Empty adds it
                to none.

        Returns:
            {"source", "target", "target_existed", "written",
            "source_modified"}, with ``added_to_project`` when asked.
            ``written`` is read from the target's file time.
        """
        if not target_path.lower().endswith(".schdoc"):
            return {"ok": False, "written": False,
                    "reason": "target_path is a .SchDoc; nothing was written"}
        params: dict[str, Any] = {"target_path": target_path}
        if source_path:
            params["source_path"] = source_path
        if overwrite:
            params["overwrite"] = "true"
        bridge = get_bridge()
        result = await bridge.send_command_async("generic.sch_save_copy_as", params)
        if add_to_project and isinstance(result, dict) and result.get("written"):
            added = await bridge.send_command_async(
                "project.add_document",
                {"document_path": target_path, "project_path": add_to_project})
            result["added_to_project"] = added
        return result

    @mcp.tool()
    async def sch_place_sheet_symbol(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        sheet_file_name: str,
        sheet_name: str = "",
        repeat_first: int = 0,
        repeat_last: int = 0,
    ) -> dict[str, Any]:
        """Place a sheet symbol for a child .SchDoc of the project (exact
        file name). Add entries with sch_place_sheet_entry.

        Args:
            x1, y1, x2, y2: Corners in mils.
            sheet_file_name: e.g. "PSU.SchDoc".
            sheet_name: Default: the file name.
            repeat_first, repeat_last: Channels, e.g. 1 and 4, named
                Repeat(sheet_name,1,4).
        """
        if repeat_first or repeat_last:
            if not 0 <= repeat_first <= repeat_last or not sheet_name.strip():
                return {"ok": False, "reason": "repeat needs a sheet_name and "
                        "0 <= repeat_first <= repeat_last"}
            sheet_name = f"Repeat({sheet_name.strip()},{repeat_first},{repeat_last})"
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_sheet_symbol",
            {
                "x1": str(x1),
                "y1": str(y1),
                "x2": str(x2),
                "y2": str(y2),
                "sheet_file_name": sheet_file_name,
                "sheet_name": sheet_name,
            },
        )
        return result

    @mcp.tool()
    async def sch_place_sheet_entry(
        sheet_name: str,
        entry_name: str,
        io_type: str = "unspecified",
        side: str = "left",
        distance_from_top: float = 100,
        font_id: int = 0,
        repeat: bool = False,
    ) -> dict[str, Any]:
        """Place an entry on a sheet symbol; it joins the child sheet's
        port of the same name.

        Args:
            sheet_name: The symbol's name (a repeated one by its plain name).
            entry_name: The child port's name.
            repeat: One signal per channel, named Repeat(entry_name).
            io_type: "input" | "output" | "bidirectional" | "unspecified"
            side: "left" | "right" | "top" | "bottom"
            distance_from_top: Along the side, in mils.
            font_id: 0 takes the sheet's entry font, else its net labels'.

        Returns:
            Where it was placed and ``font_id``.
        """
        if repeat and not entry_name.strip().lower().startswith("repeat("):
            entry_name = f"Repeat({entry_name.strip()})"
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_sheet_entry",
            {
                "sheet_name": sheet_name,
                "entry_name": entry_name,
                "io_type": io_type,
                "side": side,
                "distance_from_top": _mils(distance_from_top),
                "font_id": str(int(font_id)),
            },
        )
        return result

    @mcp.tool()
    async def sch_set_sheet_size(
        style: str = "",
        custom_width: int = 0,
        custom_height: int = 0,
        orientation: str = "",
        reopen: bool = True,
    ) -> dict[str, Any]:
        """Set the sheet size / template style of the active schematic.

        Changes SheetStyle on the current SchDoc. Use a named style
        (A-E, A0-A4, Letter, Legal, Tabloid) or "Custom" with explicit
        width and height in mils. Give ``style``, ``orientation`` or both.

        SAVES THE SHEET, closes it and opens it again: ERC keeps judging
        a sheet by its old frame until then. ``reopen=False`` changes the
        size and writes nothing. With the dashboard's Saving switch off
        the save is refused and the sheet stays open as it is;
        ``reopened`` says which happened.

        Args:
            style: Sheet size name, e.g. "A", "A3", "A4", "Letter", "Custom"
            custom_width: Custom sheet width in mils (only if style="Custom")
            custom_height: Custom sheet height in mils (only if style="Custom")
            orientation: "landscape" or "portrait"; empty leaves it as is
            reopen: False leaves the sheet unsaved and open.

        Returns:
            Dictionary confirming the style change, with ``reopened``.
        """
        orientation = orientation.strip().lower()
        if orientation not in ("", "landscape", "portrait"):
            return {"success": False, "error": (
                f"orientation must be landscape or portrait, not {orientation!r}")}
        if not style.strip() and not orientation:
            return {"success": False, "error": "give style, orientation or both"}
        params = {
            "style": style,
            "custom_width": str(custom_width),
            "custom_height": str(custom_height),
        }
        if orientation:
            params["orientation"] = orientation
        bridge = get_bridge()
        result = await bridge.send_command_async("generic.set_sheet_size", params)
        if isinstance(result, dict) and result.get("success") is not False:
            result["reopened"] = (await _reopen_sheet(bridge) if reopen
                                  else dict(_NOT_REOPENED))
        return result

    @mcp.tool()
    async def sch_set_sheet_options(
        zones_x: Optional[int] = None,
        zones_y: Optional[int] = None,
        margin_width: Optional[float] = None,
        border_style: Optional[int] = None,
        reference_zones: Optional[bool] = None,
        show_template_graphics: Optional[bool] = None,
        custom_zones_x: Optional[int] = None,
        custom_zones_y: Optional[int] = None,
        custom_margin_width: Optional[float] = None,
        title_block_on: Optional[bool] = None,
        border_on: Optional[bool] = None,
        zone_origin: Optional[str] = None,
        document_font_id: Optional[int] = None,
        sheet_color: Optional[str] = None,
        border_color: Optional[str] = None,
    ) -> dict[str, Any]:
        """Read, or set, the active sheet's reference zones and where they
        are counted from, margin, border style, template graphics, title
        block, border, sheet and border colours and document font. Call
        with nothing to read. With a schematic library in front only
        sheet_color and border_color apply.

        On a standard sheet size the zones and margin follow the size, so
        zones_x, zones_y and margin_width do not take; the custom_* ones
        apply to a custom-size sheet. Every value is read back; one that
        did not take is in ``not_applied``. Nothing is saved.

        Args:
            zones_x, zones_y: Reference zones across and down (from 1).
            margin_width: Sheet margin in mils.
            border_style: Altium's border style number (read one back
                first; 0 is the standard border).
            reference_zones: Show the zone letters and numbers.
            show_template_graphics: Show the template's graphics.
            custom_zones_x, custom_zones_y, custom_margin_width: The same
                for a custom-size sheet.
            title_block_on, border_on: Show Altium's standard title block
                and the sheet border.
            zone_origin: Where the zones are counted from: "upper_left"
                (Altium's default) or "bottom_right" (zone 1 and zone A in
                the bottom right corner).
            document_font_id: The sheet's document font, a font id from
                obj_get_font_id in this session; one that names no font is
                refused.
            sheet_color, border_color: The sheet's background colour and
                the colour of its border and zone frame, "#RRGGBB".

        Returns:
            ``changed``, ``options`` (read back after any write; colours
            as "#RRGGBB" with Altium's BGR integer beside them as
            ``sheet_color_bgr`` and ``border_color_bgr``; the font as
            ``document_font_id`` and ``document_font``, its name, size and
            style) and ``not_applied``.
        """
        params: dict[str, Any] = {}
        for key, value in (("zones_x", zones_x), ("zones_y", zones_y),
                           ("custom_zones_x", custom_zones_x),
                           ("custom_zones_y", custom_zones_y),
                           ("border_style", border_style)):
            if value is not None:
                if value < (0 if key == "border_style" else 1):
                    return {"ok": False, "reason": f"{key} is out of range"}
                params[key] = str(int(value))
        for key, value in (("margin_width", margin_width),
                           ("custom_margin_width", custom_margin_width)):
            if value is not None:
                if value < 0:
                    return {"ok": False, "reason": f"{key} is mils from 0"}
                params[key] = str(value)
        for key, value in (("reference_zones", reference_zones),
                           ("show_template_graphics", show_template_graphics),
                           ("title_block_on", title_block_on),
                           ("border_on", border_on)):
            if value is not None:
                params[key] = "true" if value else "false"
        if zone_origin is not None and zone_origin.strip():
            zone = zone_origin.strip().lower().replace(" ", "_").replace("-", "_")
            if zone not in ("upper_left", "bottom_right"):
                return {"ok": False, "reason": (
                    f"zone_origin is upper_left or bottom_right, not {zone_origin!r}")}
            params["zone_origin"] = zone
        if document_font_id is not None:
            if not 1 <= document_font_id <= 99_999_999:
                return {"ok": False, "reason": (
                    "document_font_id is a font id from 1; obj_get_font_id gives one")}
            params["document_font_id"] = str(int(document_font_id))
        for key, value in (("sheet_color", sheet_color), ("border_color", border_color)):
            if value is not None and value.strip():
                bgr = _hex_to_bgr(value)
                if bgr is None:
                    return {"ok": False, "reason": f"{key} {value!r} is not #RRGGBB"}
                params[key] = str(bgr)
        reply = await get_bridge().send_command_async("generic.sheet_options", params)
        if not isinstance(reply, dict):
            return reply
        got = reply.get("options")
        if not isinstance(got, dict):
            got = {}
        if params:
            keys = {"margin_width": "margin_width_mils",
                    "custom_margin_width": "custom_margin_width_mils"}
            missed = []
            for key, sent in params.items():
                have = got.get(keys.get(key, key))
                if isinstance(have, bool):
                    ok = have == (sent == "true")
                elif key == "zone_origin":
                    ok = have == sent
                else:
                    try:
                        ok = abs(float(have) - float(sent)) < 0.01
                    except (TypeError, ValueError):
                        ok = False
                if not ok:
                    missed.append(key)
            reply["not_applied"] = missed
        for key in ("sheet_color", "border_color"):
            if key in got:
                got[key + "_bgr"] = got[key]
                got[key] = _bgr_to_hex(got[key])
        return reply

    @mcp.tool()
    async def sch_sheet_template(
        action: str = "get",
        template_file: str = "",
        vault: bool = False,
        file_path: str = "",
        vault_guid: str = "",
        revision_guid: str = "",
        parameter_action: str = "",
    ) -> dict[str, Any]:
        """Read, set, update or remove the sheet template (.SchDot) of a
        schematic sheet, with no dialog.

        A template carries the sheet size, the border and the company
        title block. Setting one switches the standard title block off
        and keeps the sheet's parameters (Title and the rest), which the
        title block then shows. Altium's own update and remove commands
        ask for a scope in a dialog; these do not, and act on one sheet.
        Every action is read back.

        A template on the Altium server is set by its vault and revision
        GUIDs instead of a file: Altium downloads it and the sheet keeps
        the link. Read the GUIDs off a sheet already linked (get with
        vault=True) or from the server; the workspace template lists are
        not reachable here. "update" keeps a link: with revision_guid it
        moves the sheet to that revision, without arguments it applies
        the revision the sheet is linked to again (it does not look for
        a newer one).

        Args:
            action: "get" (default), "set", "update" or "remove".
            template_file: A local .SchDot for "set". For "update" it is
                optional: without it a sheet linked to the server updates
                from the server, any other reads its own template file
                again (it must still exist on this machine). A local file
                replaces a server link.
            vault: Also read the vault link (vault, item and revision
                GUIDs and names); always read after a server set or update.
            file_path: The sheet (.SchDoc). Empty uses the sheet in front.
                Set and update bring a named sheet forward for Altium's
                template command and then restore the view you had.
            vault_guid, revision_guid: A server template for "set" or
                "update", in place of template_file; both together.
            parameter_action: What a server "set" does to the sheet's
                parameters: "add_new" (default, adds the template's
                parameters the sheet lacks), "none", "override_all" (the
                template's values replace the sheet's) or "auto".

        Returns:
            ``applied`` (the sheet reads back as asked: the file, or the
            vault and revision asked with a template file),
            ``template_source`` ("local" or "server", for set and
            update), ``asked`` (the GUIDs a server call used),
            ``template_file``, ``template_before``, ``template_objects``,
            ``template_graphics``, ``sheet_style``, ``title_block_on``,
            ``border_on``; ``removed`` for "remove"; ``vault``.
        """
        action = (action or "get").strip().lower()
        if action not in ("get", "set", "update", "remove"):
            return {"ok": False,
                    "reason": "action is get, set, update or remove"}
        params: dict[str, Any] = {"action": action}
        server = bool(vault_guid or revision_guid)
        if template_file:
            if action not in ("set", "update"):
                return {"ok": False,
                        "reason": "template_file is for set and update"}
            if server:
                return {"ok": False,
                        "reason": "give template_file or vault_guid and "
                                  "revision_guid, not both"}
            if not template_file.lower().endswith(".schdot"):
                return {"ok": False,
                        "reason": "template_file must be a .SchDot file"}
            params["template_file"] = template_file
        elif action == "set" and not server:
            return {"ok": False, "reason": "set needs template_file, or "
                                           "vault_guid and revision_guid"}
        if server:
            if action not in ("set", "update"):
                return {"ok": False, "reason": "vault_guid and revision_guid "
                                               "are for set and update"}
            vguid, rguid = template_guid(vault_guid), template_guid(revision_guid)
            if not vguid or not rguid:
                return {"ok": False,
                        "reason": "vault_guid and revision_guid are both "
                                  "needed, each as 8-4-4-4-12 hex digits; "
                                  "get with vault=True reads them off a "
                                  "linked sheet"}
            params["vault_guid"] = vguid
            params["revision_guid"] = rguid
        if parameter_action:
            word = str(parameter_action).strip().lower()
            if not (server and action == "set"):
                return {"ok": False, "reason": "parameter_action is for a "
                                               "set from the server"}
            if word not in TEMPLATE_PARAMETER_ACTIONS:
                return {"ok": False, "reason": "parameter_action is none, "
                                               "add_new, override_all or auto"}
            params["parameter_action"] = word
        if vault:
            params["vault"] = "true"
        if file_path:
            params["file_path"] = file_path
        reply = await get_bridge().send_command_async(
            "generic.sheet_template", params)
        if isinstance(reply, dict) and reply.get("applied") is False:
            reply["ok"] = False
            if reply.get("template_source") == "server":
                reply["reason"] = ("the sheet does not read back the vault "
                                   "and revision asked with a template "
                                   "file: see asked, vault and template_file")
            else:
                reply["reason"] = ("the sheet does not read back as asked: "
                                   "see template_file and template_objects")
        return reply

    @mcp.tool()
    async def sch_audit_outside_sheet(limit: int = 100,
                                      apply: bool = False) -> dict[str, Any]:
        """Find anything drawn outside the active schematic's sheet, and
        with ``apply`` bring it back inside.

        Reads the sheet's REAL frame from Altium (an A3 frame is 15500 x
        11100 mils, not A3 paper), every object's bounding box, and the
        template's own graphics, which become the title-block keep-out
        rather than objects. Reports what is past the border or over the
        title block, then a verdict:
        - ``fits``: nothing outside.
        - ``shift``: the drawing fits once moved by ``dx``, ``dy``.
        - ``enlarge``: it does not fit; ``to_size`` is the first larger
          sheet of the SAME family (A4 -> A3, ANSI A -> B) that holds it.
        - ``too_big``: nothing in the family holds it.
        A shift is whole 100 mil steps, so everything stays on the grid.

        ``apply`` (default False, which changes nothing) fixes it the
        preferred way first: a ``shift`` moves EVERY object on the sheet
        by dx, dy, wires and labels with the parts, so no connection
        changes. An ``enlarge`` on a sheet without a template sets the
        larger sheet size, then shifts if that is still needed. A sheet
        drawn from a template is not enlarged here: ``to_template`` names
        the same-family template to move it to. ``actions`` lists what was
        done and the reply is the audit after it. An enlarge SAVES the
        sheet and reopens it, as sch_set_sheet_size does, unless the
        dashboard's Saving switch is off.
        """
        from eda_agent.design.sheet_fit import Box, fit_report

        bridge = get_bridge()

        async def audit() -> dict[str, Any]:
            frame = await bridge.send_command_async(
                "generic.get_sheet_frame", {"limit": "20000"})
            if not isinstance(frame, dict) or "frame_x" not in frame:
                return {"ok": False, "reason": "could not read the sheet frame",
                        "reply": frame}
            return _outside_sheet_report(frame, Box, fit_report, limit)

        report = await audit()
        if not apply or not report.get("ok"):
            return report
        actions: list[dict[str, Any]] = []
        first = report.get("verdict")
        if first == "enlarge":
            if report.get("template"):
                report["actions"] = actions
                report["not_applied"] = (
                    "the sheet uses a template; move it to "
                    f"{report.get('to_template') or 'a larger template'} "
                    "first, then run this again to shift what remains")
                return report
            to = str(report.get("to_size", ""))
            if to.upper() not in _SHEET_STYLES_SETTABLE:
                report["actions"] = actions
                report["not_applied"] = f"sheet size {to} cannot be set by script"
                return report
            reply = await bridge.send_command_async(
                "generic.set_sheet_size", {"style": to, "custom_width": "0",
                                           "custom_height": "0"})
            actions.append({"action": "set_sheet_size", "to": to,
                            "reply": reply,
                            "reopened": await _reopen_sheet(bridge)})
            report = await audit()
        if report.get("ok") and report.get("verdict") == "shift":
            dx, dy = int(report["dx"]), int(report["dy"])
            reply = await bridge.send_command_async(
                "generic.shift_sheet", {"dx": str(dx), "dy": str(dy)})
            actions.append({"action": "shift", "dx": dx, "dy": dy,
                            "reply": reply})
            report = await audit()
        report["actions"] = actions
        report["verdict_before"] = first
        return report

    @mcp.tool()
    async def sch_get_sheet_parameters(
        file_path: str = "",
    ) -> dict[str, Any]:
        """Get title block parameters (title, revision, date, etc.) from a schematic sheet.

        Reads all parameters from the sheet without modifying anything.
        sch_sheet_parameters lists the same and adds, sets and removes
        them, sheet rules included.

        Args:
            file_path: Full path to a specific .SchDoc file. If empty, reads
                       from the active document.

        Returns:
            Dictionary with "count" and "parameters" array, each having
            "name" and "value" (and, as sch_sheet_parameters lists them,
            "index", "hidden", "system", "rule" ...)
        """
        bridge = get_bridge()
        params = {}
        if file_path:
            params["file_path"] = file_path
        result = await bridge.send_command_async(
            "generic.get_sheet_parameters", params
        )
        _add_rule_fields(result)
        return result

    @mcp.tool()
    async def sch_sheet_parameters(
        action: str = "list",
        file_path: str = "",
        name: str = "",
        index: Optional[int] = None,
        # str, not Optional[str]: the None default tells a missing value
        # from an empty one without offering "string or null".
        value: str = None,  # type: ignore[assignment]
        rule: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """List, add, set or remove a schematic sheet's own parameters (the
        title block fields and the sheet's design rules), never a part's.

        Args:
            action: "list", "add", "set" or "remove".
            file_path: The .SchDoc; empty = the sheet in front.
            name: The parameter. list: only those of that name.
            index: Its index as listed (set, remove). With name too, the
                two must agree; a name that repeats needs the index.
            value: The value to write (add, set). add makes a second
                parameter of a name already used (a note says so).
            rule: Instead of value, a sheet rule as its fields, e.g.
                {"RULEKIND": "Clearance", "NAME": "HV", "GAP": "20mil",
                "NETSCOPE": "DifferentNets", ...}; it is a parameter
                named Rule. The first rule goes into the sheet's empty
                system Rule (value *), later ones are new parameters.

        list gives each parameter's index, name, value, hidden,
        read_only_state (0 none, 1 name, 2 value, 3 both), system, rule,
        removable, and a rule's rule_fields. add writes it hidden: a
        sheet's own parameter is never drawn, and Altium reads every one
        back hidden after a reload. A system parameter (Title,
        Author, Rule ...) takes a value but is not removed: Altium makes it
        again, with the value *, on the next load. A value Altium holds
        read-only is refused. Each write is read back: applied is false
        when Altium did not keep it (a rule it did not take reads back as
        PcbType=ProtelPcb), and marks the sheet without saving it.

        Returns:
            list: count, parameters. add / set / remove: action, applied,
            parameter (read back; remove: as it was), saved false,
            pending_save true.
        """
        def refuse(message: str) -> dict[str, Any]:
            return {"success": False, "error": {
                "code": "INVALID_PARAMS",
                "message": f"{message}. Nothing was changed."}}

        act = action.strip().lower() if isinstance(action, str) else ""
        if act not in ("list", "add", "set", "remove"):
            return refuse("action is list, add, set or remove")
        pname = name.strip() if isinstance(name, str) else ""
        if index is not None and (isinstance(index, bool)
                                  or not isinstance(index, int) or index < 0):
            return refuse("index is a whole number from 0, as listed")
        if value is not None and not isinstance(value, str):
            return refuse("value is text")
        if rule is not None:
            if value is not None:
                return refuse("give value or rule, not both")
            if pname and pname.lower() != "rule":
                return refuse("a sheet rule is a parameter named Rule; "
                              f"name it Rule, not {pname!r}")
            value, error = rule_text(rule, "rule")
            if error:
                return refuse(error)
            pname = pname or "Rule"
        elif value is not None and FILE_FIELD_SEPARATOR in value \
                and rule_fields(value):
            # A rule record copied out of a saved file: in memory Altium
            # joins the fields with '|'.
            value = value.replace(FILE_FIELD_SEPARATOR, RULE_FIELD_SEPARATOR)

        if act == "list":
            if value is not None or index is not None:
                return refuse("list takes file_path and name only")
            query = {"file_path": file_path} if file_path else {}
            reply = await get_bridge().send_command_async(
                "generic.get_sheet_parameters", query)
            _add_rule_fields(reply)
            if pname and isinstance(reply, dict) \
                    and isinstance(reply.get("parameters"), list):
                rows = [p for p in reply["parameters"] if isinstance(p, dict)
                        and str(p.get("name", "")).lower() == pname.lower()]
                reply["sheet_count"] = reply.get("count")
                reply["parameters"], reply["count"] = rows, len(rows)
            return reply

        if act == "add":
            if not pname:
                return refuse("add needs a name (or a rule)")
            if index is not None:
                return refuse("add takes no index: a new parameter goes "
                              "after the others")
            if value is None:
                return refuse("add needs a value (or a rule)")
            if pname.lower() == "rule" and not rule_fields(value):
                return refuse("a parameter named Rule holds a rule record; "
                              "give rule={\"RULEKIND\": ..., ...}")
        elif not pname and index is None:
            return refuse(f"{act} needs the parameter's index or name")
        elif act == "set" and value is None:
            return refuse("set needs a value or a rule")
        elif act == "remove" and value is not None:
            return refuse("remove takes the index or name only")

        ask: dict[str, str] = {"action": act}
        if file_path:
            ask["file_path"] = file_path
        if pname:
            ask["name"] = pname
        if index is not None:
            ask["index"] = str(index)
        if value is not None:
            ask["value"] = value
            ask["set_value"] = "true"
        if act == "add":
            # Altium hides a sheet's own parameters on load (seen on AD 25.8):
            # write it hidden now so the sheet reads the same before a reload.
            ask["hidden"] = "true"
        reply = await get_bridge().send_command_async(
            "generic.sheet_parameters", ask)
        if isinstance(reply, dict):
            _rule_row(reply.get("parameter"))
        return reply

    @mcp.tool()
    async def sch_reference_zones(
        kinds: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Where each part, net label, port, power port, sheet symbol and
        off-sheet connector sits on the active sheet, as the border zone
        a printed drawing is read by ("B3"). The zone is Altium's own; a
        sheet without zones gives an empty one.

        Args:
            kinds: Any of "component", "net_label", "port", "power_port",
                "sheet_symbol", "cross_sheet"; None for all.

        Returns:
            ``sheet``, ``count`` and ``objects``: each ``kind``, ``text``
            (designator, label, port or sheet name), ``zone`` and ``x`` /
            ``y`` in mils.
        """
        allowed = ("component", "net_label", "port", "power_port", "sheet_symbol",
                   "cross_sheet")
        params: dict[str, Any] = {}
        if kinds:
            wanted = [k.strip().lower() for k in kinds]
            bad = [k for k in wanted if k not in allowed]
            if bad:
                return {"ok": False, "reason": f"unknown kind {bad[0]}; kinds are "
                        + ", ".join(allowed)}
            params["kinds"] = ",".join(wanted)
        return await get_bridge().send_command_async("generic.reference_zones", params)

    @mcp.tool()
    async def sch_editor_options(
        snap_to_electrical_grid: Optional[bool] = None,
        electrical_grid_distance: Optional[int] = None,
        drag_orthogonal: Optional[bool] = None,
        components_cut_wires: Optional[bool] = None,
        optimize_wires: Optional[bool] = None,
        single_slash_negation: Optional[bool] = None,
        convert_special_strings: Optional[bool] = None,
        mark_manual_parameters: Optional[bool] = None,
        show_pin_direction: Optional[bool] = None,
        auto_zoom: Optional[bool] = None,
        click_clears_selection: Optional[bool] = None,
        double_click_runs_inspector: Optional[bool] = None,
        undo_levels: Optional[int] = None,
        pin_name_margin: Optional[int] = None,
        pin_number_margin: Optional[int] = None,
        multi_part_naming: Optional[int] = None,
        increment_primary: Optional[str] = None,
        increment_secondary: Optional[str] = None,
        power_ground_name: Optional[str] = None,
        signal_ground_name: Optional[str] = None,
        earth_name: Optional[str] = None,
        expand_designators: Optional[bool] = None,
        expand_net_labels: Optional[bool] = None,
        expand_ports: Optional[bool] = None,
        expand_sheet_number: Optional[bool] = None,
        expand_document_number: Optional[bool] = None,
        watermark_read_only_sheets: Optional[bool] = None,
        always_drag: Optional[bool] = None,
        use_printer_fonts: Optional[bool] = None,
        default_template: Optional[str] = None,
        increment_drops_leading_zero: Optional[bool] = None,
        ctrl_double_click_goes_down: Optional[bool] = None,
        confirm_selection_memory_clear: Optional[bool] = None,
        allow_device_sheet_editing: Optional[bool] = None,
        watermark_device_sheets: Optional[bool] = None,
        cutter_grid_multiple: Optional[int] = None,
        cutter_fixed_length: Optional[int] = None,
        physical_view_dim_level: Optional[int] = None,
        dot_grid: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Read, or set, the schematic editor's preferences.

        These are Altium's own preferences and apply to every sheet. Call
        with nothing to read; every option set is read back.

        Args:
            snap_to_electrical_grid: Pull wire ends onto pins and wires.
            electrical_grid_distance: How far they are pulled (Altium's number).
            drag_orthogonal: Wires stay at right angles when dragging.
            components_cut_wires: A part dropped on a wire cuts it.
            optimize_wires: Join and trim overlapping wires.
            single_slash_negation: One leading backslash bars the whole name.
            convert_special_strings: Show special strings as values.
            mark_manual_parameters: Mark parameters moved by hand.
            show_pin_direction: Draw each pin's direction arrow.
            auto_zoom: Zoom to a part found by a cross-probe.
            click_clears_selection: A click on empty space clears it.
            double_click_runs_inspector: Double-click opens the Inspector.
            undo_levels: How many steps undo keeps.
            pin_name_margin: Gap from the body edge to a pin name, in mils.
            pin_number_margin: Gap from the body edge to a pin number, in mils.
            multi_part_naming: How multi-part designators are written
                (Altium's number: U1A, U1:1 ...).
            increment_primary: The step for repeated placement, e.g. "1".
            increment_secondary: The second step, e.g. "1".
            power_ground_name: Net name of a new power ground port.
            signal_ground_name: Net name of a new signal ground port.
            earth_name: Net name of a new earth port.
            expand_designators / expand_net_labels / expand_ports /
                expand_sheet_number / expand_document_number: In a
                multi-channel design, show these as they are on each
                channel rather than as drawn.
            watermark_read_only_sheets: Mark sheets that cannot be edited.
            always_drag: Moving a part drags its wires along.
            use_printer_fonts: Draw text with the printer's fonts.
            default_template: The template file new sheets start from.
            increment_drops_leading_zero: Repeated placement drops a
                leading zero (R09 is followed by R10, not R010).
            ctrl_double_click_goes_down: Ctrl + double-click on a sheet
                symbol opens the sheet below.
            confirm_selection_memory_clear: Ask before a selection
                memory is cleared.
            allow_device_sheet_editing: Device sheets may be edited.
            watermark_device_sheets: Mark device sheets.
            cutter_grid_multiple: The wire cutter's length in snap grids.
            cutter_fixed_length: The wire cutter's fixed length, in mils.
            physical_view_dim_level: How far the physical view dims what
                is not in focus (Altium's number).
            dot_grid: Draw the visible grid as dots, not lines.

        Returns:
            ``options`` (each option by these names), ``changed``,
            ``not_applied``, ``refused`` and ``unknown``.
        """
        values = {
            "snap_to_electrical_grid": snap_to_electrical_grid,
            "electrical_grid_distance": electrical_grid_distance,
            "drag_orthogonal": drag_orthogonal,
            "components_cut_wires": components_cut_wires,
            "optimize_wires": optimize_wires,
            "single_slash_negation": single_slash_negation,
            "convert_special_strings": convert_special_strings,
            "mark_manual_parameters": mark_manual_parameters,
            "show_pin_direction": show_pin_direction,
            "auto_zoom": auto_zoom,
            "click_clears_selection": click_clears_selection,
            "double_click_runs_inspector": double_click_runs_inspector,
            "undo_levels": undo_levels,
            "pin_name_margin": pin_name_margin,
            "pin_number_margin": pin_number_margin,
            "multi_part_naming": multi_part_naming,
            "increment_primary": increment_primary,
            "increment_secondary": increment_secondary,
            "power_ground_name": power_ground_name,
            "signal_ground_name": signal_ground_name,
            "earth_name": earth_name,
            "expand_designators": expand_designators,
            "expand_net_labels": expand_net_labels,
            "expand_ports": expand_ports,
            "expand_sheet_number": expand_sheet_number,
            "expand_document_number": expand_document_number,
            "watermark_read_only_sheets": watermark_read_only_sheets,
            "always_drag": always_drag,
            "use_printer_fonts": use_printer_fonts,
            "default_template": default_template,
            "increment_drops_leading_zero": increment_drops_leading_zero,
            "ctrl_double_click_goes_down": ctrl_double_click_goes_down,
            "confirm_selection_memory_clear": confirm_selection_memory_clear,
            "allow_device_sheet_editing": allow_device_sheet_editing,
            "watermark_device_sheets": watermark_device_sheets,
            "cutter_grid_multiple": cutter_grid_multiple,
            "cutter_fixed_length": cutter_fixed_length,
            "physical_view_dim_level": physical_view_dim_level,
            "dot_grid": dot_grid,
        }
        for key, value in values.items():
            if isinstance(value, int) and not isinstance(value, bool) and value < 0:
                return {"ok": False, "reason": f"{key} is 0 or more"}
        # Altium keeps the pin margins at 10000 to the mil, like every
        # schematic length (measured: its defaults read 500000 and 800000,
        # 50 and 80 mils).
        for key in _SCH_MARGINS:
            if values[key] is not None:
                values[key] = values[key] * 10000
        reply = await run_options("generic.sch_editor_options", _SCH_EDITOR_OPTIONS, values)
        options = reply.get("options") if isinstance(reply, dict) else None
        if isinstance(options, dict):
            for key in _SCH_MARGINS:
                if isinstance(options.get(key), int):
                    options[key] = options[key] / 10000
        return reply

    @mcp.tool()
    async def sch_set_units(
        unit: str,
    ) -> dict[str, Any]:
        """Set the unit system for the active schematic.

        `obj_get_document_info` reads the current one.

        Args:
            unit: one of
                "mil"           , imperial, mils (0.001 in)
                "inch"          , imperial, inches
                "dxp"           , DXP default
                "auto_imperial" , auto-scaled imperial display
                "mm"            , metric, millimetres
                "cm"            , metric, centimetres
                "m"             , metric, metres
                "auto_metric"   , auto-scaled metric display

        Returns:
            Dictionary confirming the change, with the resulting
            unit_system ("imperial" or "metric").
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.set_sch_units", {"unit": unit}
        )
        return result

    @mcp.tool()
    async def sch_set_draw_order(
        object_type: str,
        filter: str = "",
        to: str = "front",
    ) -> dict[str, Any]:
        """Bring matching objects on the active sheet to the front, or send
        them to the back. A sheet draws its objects in the order they were
        placed, so a new rectangle, image or blanket hides what is under it.

        Args:
            object_type: Schematic object type (see `obj_query`), e.g.
                "eBlanket". Only objects placed on the sheet itself have
                a draw order; pins, sheet entries and a part's parameters
                go with their owner.
            filter: Pipe-separated property=value conditions (AND logic),
                as `obj_query`. Empty = every object of the type.
            to: "front" (drawn over everything else) or "back" (drawn
                under everything else).

        Not undoable with Ctrl+Z; set it again to change it. Kept on save.

        Returns:
            ``matched``, ``moved``, ``objects_on_sheet`` and ``verified``
            (the matches read back at the front or back of the sheet).
        """
        if to not in ("front", "back"):
            return {"success": False, "error": {
                "code": "INVALID_PARAMS",
                "message": f"to is 'front' or 'back', not {to!r}. Nothing was moved."}}
        bad = filter_problem(filter)
        if bad:
            return bad_filter(bad, matched=0)
        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.set_draw_order",
            {"object_type": object_type, "filter": filter, "to": to},
        )

    @mcp.tool()
    async def sch_place_text_frame(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        text: str,
        align: str = "left",
        font_id: int = 0,
        fill: str = "",
        border_color: str = "",
        text_color: str = "",
        show_border: Optional[bool] = None,
        text_margin: Optional[float] = None,
        word_wrap: Optional[bool] = None,
        clip_to_rect: Optional[bool] = None,
        typed_breaks: bool = True,
    ) -> dict[str, Any]:
        """Place a multi-line text frame (note block) on the active sheet.

        A text frame is a bordered rectangle that word-wraps a block of
        text. A newline becomes Altium's own line break; a text with no
        newline may type ``\\n`` for one instead. The style is set before
        the frame is placed, so a table of filled cells needs no search
        and restyle afterwards.

        Args:
            x1, y1, x2, y2: The two rectangle corners in mils.
            text: Frame contents.
            align: Horizontal alignment "left", "center", or "right".
            font_id: The frame's font. 0 takes the font the sheet's text
                frames already use, else its net labels' font.
            fill: "#RRGGBB" fills the frame with that colour; empty leaves
                it unfilled.
            border_color, text_color: "#RRGGBB"; empty keeps the default.
            show_border, word_wrap, clip_to_rect: None keeps the default
                (all three on).
            text_margin: Gap between border and text in mils; None keeps
                the default.
            typed_breaks: False keeps a typed ``\\n`` as text, as in the
                path ``C:\\new``.

        Returns:
            The placement: the frame's corners, the ``font_id`` it got and
            ``style`` read back off the frame (colours as "#RRGGBB").
        """
        params: dict[str, Any] = {
            "x1": _mils(x1),
            "y1": _mils(y1),
            "x2": _mils(x2),
            "y2": _mils(y2),
            "text": typed_line_breaks(text, typed_breaks),
            "align": align,
            "font_id": str(int(font_id)),
        }
        for key, value in (("area_color", fill), ("color", border_color),
                           ("text_color", text_color)):
            if value.strip():
                bgr = _hex_to_bgr(value)
                if bgr is None:
                    return {"ok": False, "reason": f"{value!r} is not #RRGGBB"}
                params[key] = str(bgr)
        for key, flag in (("show_border", show_border), ("word_wrap", word_wrap),
                          ("clip_to_rect", clip_to_rect)):
            if flag is not None:
                params[key] = "true" if flag else "false"
        if text_margin is not None:
            if text_margin < 0:
                return {"ok": False, "reason": "text_margin is 0 or more"}
            params["text_margin"] = _mils(text_margin)
        reply = await get_bridge().send_command_async(
            "generic.place_text_frame", params)
        style = reply.get("style") if isinstance(reply, dict) else None
        if isinstance(style, dict):
            for key in ("area_color", "color", "text_color"):
                if key in style:
                    style[key + "_bgr"] = style[key]
                    style[key] = _bgr_to_hex(style[key])
        return reply

    @mcp.tool()
    async def sch_generate_toc(
        x1: float = 200,
        y1: float = 200,
        x2: float = 2400,
        y2: float = 1800,
        title: str = "Table of Contents",
        project_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Place a table-of-contents note listing every schematic sheet.

        Reads the project's document list, keeps the .SchDoc sheets in
        project order, and drops a numbered text frame on the active sheet.
        Run it on a dedicated cover/index sheet. Re-running does not remove a
        prior frame, delete the old one first if you regenerate.

        Args:
            x1, y1, x2, y2: Frame corners in mils (default a tall left box).
            title: Heading line above the list.
            project_path: Optional project; uses active if omitted.

        Returns:
            Dict with sheet_count and the placement result, or an error if
            no schematic sheets were found.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if project_path:
            params["project_path"] = project_path
        docs = await bridge.send_command_async("project.get_documents", params)
        if isinstance(docs, dict):
            docs = docs.get("documents", docs.get("items", []))
        if not isinstance(docs, list):
            docs = []

        sheets = [
            d for d in docs
            if str(d.get("file_name", "")).lower().endswith(".schdoc")
        ]
        if not sheets:
            return {"success": False, "error": "no .SchDoc sheets found in project"}

        lines = [title, ""]
        for i, d in enumerate(sheets, start=1):
            name = str(d.get("file_name", "")).strip()
            if name.lower().endswith(".schdoc"):
                name = name[: -len(".SchDoc")]
            lines.append(f"{i}. {name}")
        text = "\n".join(lines)

        result = await bridge.send_command_async(
            "generic.place_text_frame",
            {
                "x1": str(x1), "y1": str(y1), "x2": str(x2), "y2": str(y2),
                "text": text, "align": "left",
            },
        )
        if isinstance(result, dict):
            result["sheet_count"] = len(sheets)
        return result
