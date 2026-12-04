# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Compiling, annotating and keeping schematic and board in step.

Part of the project tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any, Optional

from ...bridge import get_bridge
from ...ui import change_order
from ..answering import send_answering
from . import (
    _after_sync,
    _pair_names,
    _record_change_order,
)


def register(mcp):
    """Register these 13 project tools."""

    @mcp.tool()
    async def proj_compile(project_path: Optional[str] = None) -> dict[str, Any]:
        """Compile a project to check for errors.


        Args:
            project_path: Optional project path. If None, uses active project.

        Returns:
            Dictionary with compilation results including any errors/warnings
        """
        bridge = get_bridge()
        params = {}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async("project.compile", params)
        return result

    @mcp.tool()
    async def proj_load_sheets(
        project_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Load every schematic sheet of a project into the Altium editor.

        Project-scope queries and edits see only loaded sheets
        (``loaded`` in app_list_documents); call this first. Safe to
        repeat.

        Args:
            project_path: Optional project path. If None, uses focused project.

        Returns:
            Dictionary with:
            - total_sheets: Total SCH sheets in the project
            - loaded: Sheets newly loaded by this call
            - already_loaded: Sheets that were already resident
            - failed: Sheets that could not be opened
        """
        bridge = get_bridge()
        params = {}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async(
            "project.load_project_sheets", params
        )
        return result

    @mcp.tool()
    async def proj_annotate(
        order: str = "down_then_across",
    ) -> dict[str, Any]:
        """Annotate schematic designators programmatically, no dialog, no user interaction.

        Numbers every unlocked component on every sheet in the chosen
        order, per prefix (R1, R2, ... C1, ...), keeping each prefix ("R?"
        and "R13" both stay R). Locked designators are skipped. Undoable.

        Args:
            order: Annotation traversal order:
                   "down_then_across" (default: row-major top-to-bottom, left-to-right)
                   "up_then_across"   (row-major bottom-to-top, left-to-right)
                   "across_then_down" (column-major left-to-right, top-to-bottom)
                   "across_then_up"   (column-major left-to-right, bottom-to-top)
                   "none"             (reset all designators to "<prefix>?")

        Returns:
            Dictionary with:
              - success: True
              - order: the order that was applied
              - renamed: count of components renumbered
              - reset: count reset to "?" (only for order="none")
              - skipped_locked: count of locked components left untouched
              - documents_processed: count of schematic sheets visited
              - programmatic: True (marks this as the non-interactive path)
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "project.annotate", {"order": order}
        )
        return result

    @mcp.tool()
    async def proj_get_erc_levels(
        match: str = "",
        project_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """The project's ERC report level for every violation type (Project
        Options > Error Reporting): no_report, warning, error or fatal.

        Args:
            match: only types whose description contains this text, e.g.
                "multiple names" or "driving source".
            project_path: the .PrjPcb; default the focused project.

        Returns:
            ``levels``: [{kind, description, level}], and ``count``.
        """
        params: dict[str, Any] = {"match": match}
        if project_path:
            params["project_path"] = project_path
        bridge = get_bridge()
        return await bridge.send_command_async("project.get_erc_levels", params,
                                               timeout=30.0)

    @mcp.tool()
    async def proj_set_erc_levels(
        levels: dict[str, str],
        project_path: Optional[str] = None,
        save: bool = True,
    ) -> dict[str, Any]:
        """Set ERC report levels (Project Options > Error Reporting).

        A project's policy, not a way to a clean ERC. Before turning a
        check off because it reports something that is not there, rule out
        a stale compile (proj_force_recompile): a resized or redrawn sheet
        can report "Off sheet" or duplicates that are gone.

        Args:
            levels: {violation type: level}. A type is its exact description
                as proj_get_erc_levels lists it ("Nets with multiple names")
                or its kind number; a level is no_report, warning, error or
                fatal. Example: {"Nets with no driving source": "no_report"}.
            project_path: the .PrjPcb; default the focused project.
            save: save the project file afterwards so the setting persists.

        Returns:
            ``set``, ``failed`` and per item ``results`` with the level read
            back (``problem`` when it did not take), and ``saved``.
        """
        if not levels:
            return {"success": False, "error": "levels is empty"}
        for kind, level in levels.items():
            # Altium splits each item at its first '=' and items at '~~'.
            if "~~" in str(kind) or "~~" in str(level) or "=" in str(kind):
                return {"success": False,
                        "error": f"{kind!r}: '~~' and '=' cannot appear in a type"}
        params: dict[str, Any] = {
            "levels": "~~".join(f"{k}={v}" for k, v in levels.items())}
        if project_path:
            params["project_path"] = project_path
        bridge = get_bridge()
        out = await bridge.send_command_async("project.set_erc_levels", params,
                                              timeout=30.0)
        if not isinstance(out, dict):
            return out
        out = dict(out)
        out["saved"] = False
        if save and out.get("set"):
            target = project_path or out.get("project", "")
            try:
                reply = await bridge.send_command_async(
                    "application.save_document", {"file_path": target}, timeout=60.0)
                out["saved"] = bool(isinstance(reply, dict) and reply.get("saved"))
            except Exception as exc:                          # noqa: BLE001
                out["save_problem"] = str(exc)
        return out

    @mcp.tool()
    async def proj_force_recompile(project_path: str = "") -> dict[str, Any]:
        """Save one project's edited sheets, drop the compile cache, recompile.

        For a netlist that is surely fresh. Only that project's schematic
        sheets and harness files that are modified or were edited are
        saved; its board, libraries and project file, other projects and
        free documents are not written. The compile ticks before and
        after show the recompile happened.

        Args:
            project_path: The open project (full .PrjPcb path); empty means
                the focused project.

        Returns:
            Dict with recompiled, prev_compile_tick, new_compile_tick,
            sheets_saved and project path.
        """
        bridge = get_bridge()
        params = {"project_path": project_path} if project_path else {}
        return await bridge.send_command_async(
            "project.force_recompile", params, timeout=120.0
        )

    @mcp.tool()
    async def proj_get_compile_freshness() -> dict[str, Any]:
        """Report the age of the cached netlist and which docs are dirty.

        Check this before disagreeing with the user about connectivity:
        a dirty document means the netlist does NOT reflect what the user
        is looking at.

        ``needs_compile`` and ``violation_count`` are Altium's own
        answer: whether the project needs compiling now, and how many
        violations its last compile left (-1 when it would not say).

        Returns:
            Dict with compile_age_ms, needs_compile, violation_count,
            compile_cached (bool), ttl_ms, open_doc_count,
            dirty_doc_count, dirty_docs[], project.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "project.get_compile_freshness", {}
        )

    # ------------------------------------------------------------------
    # Design verification and cross-probing tools
    # ------------------------------------------------------------------

    @mcp.tool()
    async def proj_compare_sch_pcb(
        project_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Compare schematic and PCB component counts.

        Compiles the project. ``proj_get_differences`` gives the
        per-component breakdown. Before proposing a footprint or pin fix,
        read the parts' datasheets.

        Args:
            project_path: Optional project path. If None, uses active project.

        Returns:
            Dictionary with sch_components, pcb_components, components_match
            (bool), and pcb_path. (Net-count comparison is not provided here;
            use ``proj_get_nets`` / ``pcb_get_nets``.)
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async(
            "project.compare_sch_pcb", params
        )
        return result

    @mcp.tool()
    async def proj_sync_pcb() -> dict[str, Any]:
        """Push schematic changes to the PCB (Design > Update PCB Document).

        With Dialogs Automatic (Config tab) the tool executes and closes
        the change order (``change_order``); otherwise it waits for the
        user and blocks the bridge (``app_list_open_dialogs`` reads it).
        Focuses the PCB first (WRONG_FOCUS if it cannot).

        Returns:
            success, pcb_path, mapping counts, components added, removed
            and in sync, ``change_order``, and ``after_sync``:
            ``footprint_mismatch``, ``missing_on_board``,
            ``diff_pairs_removed`` (board-only pairs),
            ``pad_nets`` (pads ``unbound`` or ``mismatched``).
            ``change_order.failed_lines``: failed lines read by OCR (0/O,
            1/l slips); a mismatch it explains carries ``eco_line``
            and, for Footprint Not Found, ``footprint_source``: each
            library and ``found_at`` ('' if none).
        """
        bridge = get_bridge()
        pairs_before = await _pair_names(bridge)
        result, driven = await send_answering(
            bridge, "project.update_pcb", {}, change_order.TITLE, change_order.STEPS,
            on_the_way=change_order.ON_THE_WAY)
        failed = _record_change_order(result, driven)
        if isinstance(result, dict):
            try:
                result["after_sync"] = await _after_sync(bridge, pairs_before, failed)
            except Exception as exc:            # noqa: BLE001 - a report only
                result["after_sync"] = {"error": f"not read: {exc}"}
        return result

    @mcp.tool()
    async def proj_update_from_libraries(target: str = "schematic",
                                         document_path: str = "") -> dict[str, Any]:
        """Update the project's parts from their libraries: Tools > Update
        From Libraries (symbols, parameters, models) or Update From PCB
        Libraries (the board's footprints). Run as Altium's own process,
        so neither the menu nor the focus is touched.

        With Dialogs Automatic (Config tab) every dialog is answered: the
        wizard finishes with its options as set, a count of footprints no
        library has is answered Yes (its sentence kept in
        ``change_order.passed``), and the change order is executed, its
        failed lines read, and closed. With Manual the wizard is left to
        you and the bridge waits until it closes.

        Args:
            target: "schematic" or "pcb".
            document_path: a sheet (schematic) or the board (pcb) of the
                project, focused first. Default: the document in front.

        Returns:
            ``document``, ``updated`` (a change order was executed) and
            ``change_order``: ``done``, ``passed`` and ``failed_lines``.
        """
        if target not in change_order.LIBRARY_UPDATE:
            return {"ok": False, "reason": 'target is "schematic" or "pcb"'}
        bridge = get_bridge()
        if document_path:
            await bridge.send_command_async("application.set_active_document",
                                            {"file_path": document_path})
        doc = await bridge.send_command_async("application.get_active_document", {})
        kind = str((doc or {}).get("document_kind", "")).upper() if isinstance(doc, dict) else ""
        want = "SCH" if target == "schematic" else "PCB"
        if kind != want:
            return {"ok": False, "error": "WRONG_FOCUS", "document": (doc or {}).get("file_path"),
                    "reason": f"a {'sheet' if want == 'SCH' else 'board'} of the project "
                              f"must be in front (document_path), not {kind or 'nothing'}"}
        result, driven = await send_answering(
            bridge, "generic.run_process", change_order.library_update_params(target),
            change_order.TITLE, change_order.STEPS, timeout=900.0,
            on_the_way=change_order.library_on_the_way())
        out: dict[str, Any] = {"ok": isinstance(result, dict) and result.get("success") is not False,
                               "target": target, "document": doc.get("file_path")}
        _record_change_order(out, driven)
        if driven is None:
            out["note"] = ("Dialogs is Manual (Config tab): the wizard was left to you "
                           "and has been closed")
        else:
            out["updated"] = bool(driven.get("appeared")
                                  and "Execute Changes" in (driven.get("done") or []))
            if not driven.get("appeared"):
                out["note"] = "no change order appeared: nothing to update"
        return out

    @mcp.tool()
    async def proj_sync_schematic() -> dict[str, Any]:
        """Push PCB changes back to schematic (back-annotate ECO).

        Design > Update Schematic, compiled before and after. A change
        order it opens is answered as in proj_sync_pcb.

        Returns:
            success, pcb_path, mapping counts, components added and
            removed, in_sync, ``change_order``.
        """
        bridge = get_bridge()
        result, driven = await send_answering(
            bridge, "project.update_schematic", {},
            change_order.TITLE, change_order.STEPS, on_the_way=change_order.ON_THE_WAY)
        _record_change_order(result, driven)
        return result

    @mcp.tool()
    async def proj_get_differences(
        project_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Get detailed differences between schematic and PCB netlist.

        Compiles the project and uses component mappings to find:
        - Matched components (present in both schematic and PCB)
        - Extra components in schematic (not yet in PCB)
        - Extra components in PCB (not in schematic)

        Args:
            project_path: Optional project path. If None, uses active project.

        Returns:
            Dictionary with matched_components, extra_in_schematic (array),
            extra_in_pcb (array), and in_sync (bool)
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async(
            "project.get_design_differences", params
        )
        return result

    @mcp.tool()
    async def proj_lock_designator(
        designator: str,
        lock: bool = True,
    ) -> dict[str, Any]:
        """Lock or unlock component designators to prevent re-annotation.

        When locked, designators are preserved during annotation operations.
        Use designator="all" to lock/unlock all components on the active sheet.

        Args:
            designator: Component designator (e.g., "U1", "R3") or "all" for all components
            lock: True to lock, False to unlock (default True)

        Returns:
            Dictionary with designator, locked status, and count of affected components
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "project.lock_designator",
            {
                "designator": designator,
                "lock": "true" if lock else "false",
            },
        )
        return result
