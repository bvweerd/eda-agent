# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Opening, saving and closing projects and their documents.

Part of the project tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any

from ...bridge import get_bridge
from ..bulk import bulk_items_by, removals_together
from . import (
    _CLASS_GEN_PROJECT,
    _CLASS_GEN_SHEET,
    _HIERARCHY_MODES,
    _NET_CLASS_SCOPES,
    _dir_stamps,
    _removal_params,
)


def register(mcp):
    """Register these 15 project tools."""

    # The helpers here are defined after proj_close in this scope, which is
    # fine: the tool looks them up when it is CALLED, after registration
    # finishes.

    #: Titles of Altium's close-time save prompt, before and after "Save
    #: None" is pressed. MEASURED 2026-09-13 on AD 26.10.1.6.
    _CLOSE_PROMPT_TITLES = ("Confirm Save", "Confirm Not Saving")

    @mcp.tool()
    async def proj_create(project_path: str) -> dict[str, Any]:
        """Create a new, empty Altium project, made and saved by Altium.

        The file's extension decides the kind: .PrjPcb a PCB project,
        .PrjHar a harness project (then add a wiring diagram with
        app_create_document kind "HarnessWiringDiagram" and a .WirDoc
        path), .LibPkg an integrated library package. An existing file is
        refused, never overwritten: open it with proj_open.

        Args:
            project_path: Full path for the new project file.

        Returns:
            Dictionary with created project information
        """
        # The folder is made first so Altium's save has somewhere to go.
        import os

        parent = os.path.dirname(project_path)
        if parent:
            try:
                os.makedirs(parent, exist_ok=True)
            except OSError:
                pass
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "project.create",
            {"project_path": project_path},
        )
        return result

    @mcp.tool()
    async def proj_open(project_path: str) -> dict[str, Any]:
        """Open an existing Altium project.

        Args:
            project_path: Full path to the project file

        Returns:
            Dictionary with opened project information
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("project.open", {"project_path": project_path})
        return result

    @mcp.tool()
    async def proj_save(project_path: str | None = None) -> dict[str, Any]:
        """Save the current or specified project.

        Args:
            project_path: Optional path to specific project. If None, saves active project.

        Returns:
            Dictionary confirming save operation
        """
        bridge = get_bridge()
        params = {}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async("project.save", params)
        return result

    @mcp.tool()
    async def proj_close(project_path: str | None = None, save: bool = True) -> dict[str, Any]:
        """Close a project, saving its documents (default) or discarding
        their unsaved edits (save=False).

        Altium closes the FOCUSED project, so this focuses the named one
        first and refuses if it cannot; if any other project closes, it
        stops and reports it as ``closed_instead``. Without saving, it
        clears each member's modified flag so no save prompt appears; if
        one appears anyway it answers "Save None" then "OK", but only
        when every listed document belongs to this project. A prompt
        that lists another project's documents is cancelled, in either
        mode, and the close reported as not done with
        ``foreign_documents``. A document shared with another
        open project loses its edits too. A prompt left open blocks the
        bridge: answer it with app_press_dialog_button.

        Args:
            project_path: Project to close; omit for the focused one (a
                save=False prompt is then left for a human).
            save: Write modified documents first (True) or discard (False).

        Returns:
            ``success``, ``closed`` (checked by looking again),
            ``project_path``; ``prompts_answered`` and ``discarded`` when a
            prompt was answered, ``prompt`` and ``reason`` when one was
            left; otherwise ``discarded`` (members closed unsaved, not
            proof of edits) and ``attempts``.
        """
        import asyncio as _asyncio

        bridge = get_bridge()
        params = {"save": save}
        if project_path:
            params["project_path"] = project_path
        members = None
        if project_path:
            members = await _close_members(bridge, project_path)
        try:
            result = await bridge.send_command_async("project.close", params)
        except Exception as exc:  # the error goes into the result
            prompt = _close_prompt_in(exc)
            if prompt is None:
                raise
            # MEASURED 2026-11-05: closing a library package raised "Confirm
            # Save Locally" listing only OTHER projects' documents. Saving
            # or discarding there acts on work nobody named, so it is
            # cancelled and the close reported as not done.
            loop = _asyncio.get_running_loop()
            foreign = await loop.run_in_executor(
                None, _cancel_foreign_prompt, bridge, members, prompt
            )
            if foreign is not None:
                return {
                    "success": False,
                    "closed": False,
                    "project_path": project_path,
                    "prompt": prompt["title"],
                    "cancelled": foreign["cancelled"],
                    "foreign_documents": foreign["paths"],
                    "reason": (
                        "Altium's save prompt for this close listed "
                        "documents of other projects, so nothing in it "
                        "was saved or discarded. "
                        + (
                            "It was cancelled and the project left open."
                            if foreign["cancelled"]
                            else "Cancel could not be pressed and the prompt is "
                            "still open, blocking the bridge: answer it "
                            'with app_press_dialog_button("Cancel").'
                        )
                    ),
                }
            if save:
                raise
            left = {
                "success": False,
                "closed": False,
                "project_path": project_path,
                "prompt": prompt["title"],
                "prompts_answered": 0,
                "discarded": [],
            }
            if members is None:
                left["reason"] = (
                    "Altium is asking whether to save, and this does not know "
                    "which documents belong to the project: either no "
                    "project_path was given, or the deployed script reports "
                    "member file names rather than paths. Nothing was pressed, "
                    "and the bridge is blocked until the prompt is answered"
                )
                return left

            answered, discarded, refusal = await loop.run_in_executor(
                None, _answer_close_prompts, bridge, members, prompt
            )

            closed = False
            if refusal is None:
                try:
                    listing = await bridge.send_command_async("project.get_open_projects", {})
                    open_paths = {
                        str(p.get("project_path", "")).upper()
                        for p in (listing or {}).get("projects", [])
                    }
                    closed = str(project_path).upper() not in open_paths
                except Exception:  # noqa: BLE001 - the close is checked, not assumed
                    closed = False
            out = {
                "success": closed,
                "closed": closed,
                "project_path": project_path,
                "saved": False,
                "prompts_answered": answered,
                "discarded": sorted(set(discarded)),
            }
            if refusal is not None:
                out["prompt"] = prompt["title"]
                out["reason"] = refusal
            elif not closed:
                out["reason"] = (
                    "the save prompt was answered and the project is still "
                    "open. Reported on a managed project, where calling "
                    "proj_close again closed it"
                )
            return out
        else:
            return _dedupe_discarded(result)

    # Helpers for proj_close.

    def _dedupe_discarded(reply):
        """One entry per path in ``discarded``, first occurrence kept.

        MEASURED: a two-attempt close listed the project file twice,
        because the handler clears again on the second attempt and appends
        what it cleared.
        """
        if isinstance(reply, dict) and isinstance(reply.get("discarded"), list):
            seen: set = set()
            unique = []
            for path in reply["discarded"]:
                key = str(path).upper()
                if key not in seen:
                    seen.add(key)
                    unique.append(path)
            reply = {**reply, "discarded": unique}
        return reply

    def _is_absolute(path: str) -> bool:
        return len(path) > 2 and (path[1] == ":" or path.startswith("\\\\"))

    async def _close_members(bridge, project_path):
        """Upper-cased absolute paths a close of this project may discard.

        Its members and the project file. None when membership cannot be
        established, which disables answering any prompt: a file NAME
        cannot tell two projects' documents apart.
        """
        try:
            docs = await bridge.send_command_async(
                "project.get_documents", {"project_path": project_path}
            )
        except Exception:  # noqa: BLE001 - None: the members are not known
            return None
        if isinstance(docs, dict):
            docs = docs.get("documents", [])
        if not isinstance(docs, list):
            return None
        paths = {str(project_path).upper()}
        for doc in docs:
            path = str(doc.get("file_path", "")) if isinstance(doc, dict) else ""
            if not _is_absolute(path):
                return None
            paths.add(path.upper())
        return paths

    def _close_prompt_in(exc):
        """The close-time save prompt a blocked-bridge error names, or None."""
        report = (getattr(exc, "details", None) or {}).get("dialogs") or {}
        if not isinstance(report, dict):
            return None
        for dialog in report.get("dialogs", []):
            title = str(dialog.get("title", ""))
            if title.startswith(_CLOSE_PROMPT_TITLES):
                return {"title": title, "hwnd": dialog.get("hwnd")}
        return None

    def _prompt_paths(hwnd):
        """Absolute paths a save prompt lists, or None when it cannot be read."""
        from ...ui import uia, windows

        if not (windows.available() and uia.available() and windows.automation_enabled()):
            return None
        read = uia.describe_window(hwnd, depth=6, limit=400)
        return sorted(
            {e.get("name", "") for e in read.get("elements", []) if _is_absolute(e.get("name", ""))}
        )

    def _cancel_foreign_prompt(bridge, members, prompt):
        """Cancel a close prompt that lists another project's documents.

        Returns {paths, cancelled} when it lists foreign paths, else None (the
        prompt lists only members, or membership or the prompt cannot be
        read, and the caller goes on as before).
        """
        from ...ui import uia, windows

        hwnd = prompt.get("hwnd")
        if members is None or not hwnd:
            return None
        listed = _prompt_paths(hwnd)
        if not listed:
            return None
        foreign = [p for p in listed if p.upper() not in members]
        if not foreign:
            return None
        cancelled = bool(uia.invoke(hwnd, "Cancel").get("ok"))
        if cancelled:
            cancelled = windows.wait_for_close(hwnd, timeout=10.0)
        return {"paths": foreign, "cancelled": cancelled}

    def _answer_close_prompts(bridge, members, prompt, budget=30.0):
        """Answer the save prompt: Save None, then OK. Runs in a thread.

        Returns (answered, discarded, refusal). Presses nothing unless
        every document the prompt lists is in ``members``. Loops because
        a close retried by the handler can raise a second prompt.
        """
        import time as _time

        from ...ui import uia, windows

        if not (windows.available() and uia.available()):
            return 0, [], ("UI Automation is not available here, so the prompt was left open")
        if not windows.automation_enabled():
            return (
                0,
                [],
                (
                    f"UI automation is disabled by "
                    f"{windows.UI_AUTOMATION_ENV}, so the prompt was "
                    f"left open"
                ),
            )
        status = bridge.get_altium_status()
        pid = status.get("pid")
        if not pid:
            return (
                0,
                [],
                (
                    status.get("reason")
                    or "no Altium process to answer the prompt in, so it was left open"
                ),
            )

        answered, discarded = 0, []
        hwnd = prompt.get("hwnd")
        deadline = _time.monotonic() + budget
        while hwnd and _time.monotonic() < deadline:
            read = uia.describe_window(hwnd, depth=6, limit=400)
            listed = sorted(
                {
                    e.get("name", "")
                    for e in read.get("elements", [])
                    if _is_absolute(e.get("name", ""))
                }
            )
            if not listed:
                return (
                    answered,
                    discarded,
                    (
                        "could not read which documents the prompt would discard, "
                        "so nothing was pressed"
                    ),
                )
            foreign = [p for p in listed if p.upper() not in members]
            if foreign:
                return (
                    answered,
                    discarded,
                    (
                        "the prompt would also discard documents outside this "
                        "project, so nothing was pressed: " + "; ".join(foreign)
                    ),
                )
            if not uia.invoke(hwnd, "Save None").get("ok"):
                return (
                    answered,
                    discarded,
                    ("Save None could not be pressed, so OK was not pressed either"),
                )
            # OK with the decisions still on Save would SAVE. The retitle
            # is the only visible sign the decisions changed.
            if not windows.wait_until(
                lambda: windows.window_title(hwnd).startswith("Confirm Not Saving"), 5.0
            ):
                return (
                    answered,
                    discarded,
                    (
                        "Save None did not change the decisions within 5 s, so OK "
                        "was not pressed: pressed now it would save"
                    ),
                )
            if not uia.invoke(hwnd, "OK").get("ok"):
                return answered, discarded, "OK could not be pressed"
            windows.wait_for_close(hwnd, timeout=10.0)
            answered += 1
            discarded.extend(listed)

            found = {"hwnd": None}

            def another() -> bool:
                for dialog in windows.dialogs(pid):
                    if dialog.hwnd != hwnd and (dialog.title or "").startswith(
                        _CLOSE_PROMPT_TITLES
                    ):
                        found["hwnd"] = dialog.hwnd
                        return True
                return False

            windows.wait_until(another, 3.0)
            hwnd = found["hwnd"]
        return answered, discarded, None

    @mcp.tool()
    async def proj_list_documents(
        project_path: str | None = None,
    ) -> list[dict[str, Any]]:
        """List all documents in a project.

        Args:
            project_path: Optional path to specific project. If None, uses active project.

        Returns:
            List of document information dictionaries containing:
            - file_name: Document file name
            - file_path: Full file path
            - document_kind: Type of document
        """
        bridge = get_bridge()
        params = {}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async("project.get_documents", params)
        return result

    @mcp.tool()
    async def proj_add_document(
        document_path: str, project_path: str | None = None
    ) -> dict[str, Any]:
        """Add an existing document to a project.

        Args:
            document_path: Full absolute path to the document to add. An
                empty or relative path is refused before anything changes.
            project_path: Optional project path. If None, uses active project.

        Returns:
            added (true when the project now lists the file), already_listed
            (true when it listed it before: nothing added), project_saved.
            NOT_ADDED when the project does not list the file afterwards;
            the project is then not saved.
        """
        bridge = get_bridge()
        params = {"document_path": document_path}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async("project.add_document", params)
        return result

    @mcp.tool()
    @bulk_items_by(removals_together("project.remove_document", _removal_params))
    async def proj_remove_document(
        document_path: str,
        project_path: str | None = None,
        save_project: bool = True,
    ) -> dict[str, Any]:
        """Remove a document from a project.

        Note: This only removes the document from the project, it doesn't delete the file.

        The project file is saved and read back. Altium's save keeps the
        old [DocumentN] sections, so a removed document would come back
        on reopen. When the file lists more than the project holds,
        Altium saves the project as a copy, the original is deleted and
        Altium saves the project back onto no file, which writes only its
        documents. No dialog. A list of items rewrites the file once.

        Args:
            document_path: Full path to the document to remove
            project_path: Optional project path. If None, uses active project.
            save_project: Write the .PrjPcb so the removal lasts (default).
                False leaves it for a later proj_save.

        Returns:
            ``removed`` (gone from the project in memory),
            ``project_saved``, ``in_project_file`` (the file on disk
            still lists it, with ``project_file_entry``) and
            ``stale_sections`` when the file was rewritten (``before``,
            ``after``, ``copy_kept`` naming the copy when the rewrite
            could not finish). ``success`` is true only
            when the file no longer lists it.
        """
        bridge = get_bridge()
        params = {"document_path": document_path}
        if project_path:
            params["project_path"] = project_path
        if not save_project:
            params["save_project"] = "false"
        result = await bridge.send_command_async("project.remove_document", params)
        if save_project:
            from ...prjpcb import finish_removal

            result = await finish_removal(bridge, result)
        return result

    @mcp.tool()
    async def proj_rename_document(
        document_path: str,
        new_name: str,
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Rename a project document, keeping the project and its sheet
        symbols pointing at it.

        Altium saves the document under the new name in the same folder
        (its Save As, unsaved edits included), the project entry follows
        it, every sheet symbol in the project whose file name names the
        old file is changed to the new one, and the project is saved and
        compiled. The old file is left on disk. Refused when the new
        name exists, changes the extension, or the document is in no
        open project.

        Args:
            document_path: Full path of the document.
            new_name: The new file name (extension optional, same kind).
            project_path: The project; defaults to the one holding it.

        Returns:
            ``old_path``, ``new_path``, ``project_path``, ``in_project``,
            ``old_entry_left``, ``entry_moved_last`` (Altium did not move
            the entry, so it was added again at the end),
            ``sheet_symbols`` changed (sheet and new file name),
            ``sheet_symbols_not_changed``, ``project_saved``; ``success``
            when the project lists only the new name and every symbol
            took the change.
        """
        params = {"document_path": document_path, "new_name": new_name}
        if project_path:
            params["project_path"] = project_path
        return await get_bridge().send_command_async("project.rename_document", params)

    @mcp.tool()
    async def proj_get_focused() -> dict[str, Any]:
        """Get information about the currently focused project.

        Returns:
            Dictionary with project information:
            - project_name: Name of the project
            - project_path: Full path to the project file
            - document_count: Number of documents in the project
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("project.get_focused")
        return result

    @mcp.tool()
    async def lib_library_manager(
        action: str, library: str = "", component: str = "", destination: str = "", limit: int = 500
    ) -> dict[str, Any]:
        """Ask Altium's own library manager about a library or a part.

        Args:
            action: ``locate`` (where Altium finds ``component``, in
                ``library`` or across the installed ones when it is
                empty), ``contents`` (the parts of the library at
                ``library``, a full path, with model counts, whether each
                has a footprint and its first datafile; Altium reads only
                a library it has installed or an open project uses, and
                ``known_to_manager`` says which), or ``extract``
                (an IntLib at ``library`` back into its source libraries,
                in ``destination``).
            library: A library name for locate, a full path otherwise.
            component: The part, for locate.
            destination: The folder for extract.
            limit: The most parts contents lists (default 500).
        """
        import os

        action = (action or "").strip().lower()
        if action not in ("locate", "contents", "extract"):
            return {"ok": False, "reason": "action is locate, contents or extract"}
        before: dict[str, float] = {}
        if action == "extract":
            if not destination or not os.path.isabs(destination):
                return {"ok": False, "reason": "destination must be a full path"}
            if not library.lower().endswith(".intlib"):
                return {"ok": False, "reason": "extract takes an .IntLib"}
            os.makedirs(destination, exist_ok=True)
            before = _dir_stamps(destination)
        params = {
            "action": action,
            "library": library,
            "component": component,
            "destination": destination,
            "limit": str(limit),
        }
        out = await get_bridge().send_command_async("project.library_lookup", params, timeout=300.0)
        if action == "extract" and isinstance(out, dict):
            after = _dir_stamps(destination)
            out["files"] = sorted(p for p, t in after.items() if before.get(p) != t)
        return out

    @mcp.tool()
    async def proj_project_setup(
        move_document: str = "",
        move_to_index: int | None = None,
        add_search_path: str = "",
        include_subfolders: bool = False,
        allow_port_net_names: bool | None = None,
        allow_sheet_entry_net_names: bool | None = None,
        hierarchy_mode: str | None = None,
        output_path: str = "",
        append_sheet_number_to_local_nets: bool | None = None,
        pin_swap_by_net_label: bool | None = None,
        pin_swap_by_pin: bool | None = None,
        single_pin_nets: bool | None = None,
        auto_sheet_numbering: bool | None = None,
        class_generation: dict[str, bool] | None = None,
        class_gen_document: str = "",
        sheet_class_generation: dict[str, Any] | None = None,
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Read, or change, a project's document order, library search
        paths, net naming options, net identifier scope, output path,
        pin swap options, single-pin nets, automatic sheet numbering and
        class generation.

        Call with no changes to read. Every change is read back, and
        any that did not take is listed in ``not_applied``. Save the
        project (proj_save) to keep the changes.

        Args:
            move_document: Full path of a document to move.
            move_to_index: Its new position, from 0 (with move_document).
            add_search_path: A folder to add to the library search paths.
            include_subfolders: Search below that folder too.
            allow_port_net_names: Ports name nets.
            allow_sheet_entry_net_names: Sheet entries name nets.
            hierarchy_mode: The net identifier scope: automatic, flat,
                hierarchical, global or strict_hierarchical (or Altium's
                number 0 to 4, in that order).
            output_path: The folder outputs are written to.
            append_sheet_number_to_local_nets: Add the sheet number to
                the names of nets local to one sheet.
            pin_swap_by_net_label: Pin swaps on the board may change
                net labels on the schematic.
            pin_swap_by_pin: Pin swaps on the board may move pins on
                the schematic.
            single_pin_nets: Allow single pin nets.
            auto_sheet_numbering: Altium numbers the sheets itself.
            class_generation: Project-wide class generation flags, any
                of comp_class_manual, comp_class_manual_room,
                net_class_auto_bus, net_class_auto_comp,
                net_class_auto_named_harness, net_class_manual,
                net_class_separate_bus_sections (True / False).
            class_gen_document: Full path of the sheet that
                sheet_class_generation applies to.
            sheet_class_generation: That sheet's flags: comp_class_auto,
                comp_class_auto_room, generate_class_cluster (True /
                False) and net_class_auto_scope (none, local or all).
            project_path: The .PrjPcb. Defaults to the focused project.

        Returns:
            ``documents`` (in project order), ``search_paths``,
            ``generated_documents``, the two naming options,
            ``hierarchy_mode`` (Altium's number) and
            ``hierarchy_mode_name``, ``output_path``,
            ``append_sheet_number_to_local_nets``,
            ``pin_swap_by_net_label``, ``pin_swap_by_pin``,
            ``single_pin_nets``, ``auto_sheet_numbering``, the read-only
            ``name_nets_hierarchically`` and
            ``power_port_names_take_priority``, ``class_generation``
            (``project`` and one entry per sheet), ``changed``, ``moved_from`` / ``moved_to`` and
            ``not_applied``.
        """
        params: dict[str, Any] = {}
        if move_document.strip():
            if move_to_index is None or move_to_index < 0:
                return {"ok": False, "reason": "move_to_index (0 or more) goes with move_document"}
            params["move_document"] = move_document.strip()
            params["move_to_index"] = str(move_to_index)
        elif move_to_index is not None:
            return {"ok": False, "reason": "move_to_index needs move_document"}
        if add_search_path.strip():
            params["add_search_path"] = add_search_path.strip()
            params["include_subfolders"] = "true" if include_subfolders else "false"
        for key, value in (
            ("allow_port_net_names", allow_port_net_names),
            ("allow_sheet_entry_net_names", allow_sheet_entry_net_names),
            ("append_sheet_number_to_local_nets", append_sheet_number_to_local_nets),
            ("pin_swap_by_net_label", pin_swap_by_net_label),
            ("pin_swap_by_pin", pin_swap_by_pin),
        ):
            if value is not None:
                params[key] = "true" if value else "false"
        if hierarchy_mode is not None:
            text = str(hierarchy_mode).strip().lower().replace(" ", "_").replace("-", "_")
            if text in _HIERARCHY_MODES:
                params["hierarchy_mode"] = str(_HIERARCHY_MODES.index(text))
            elif text.isdigit() and int(text) < len(_HIERARCHY_MODES):
                params["hierarchy_mode"] = text
            else:
                return {
                    "ok": False,
                    "reason": "hierarchy_mode is one of "
                    + ", ".join(_HIERARCHY_MODES)
                    + " or 0 to 4",
                }
        if output_path.strip():
            params["output_path"] = output_path.strip()
        for key, value in (
            ("single_pin_nets", single_pin_nets),
            ("auto_sheet_numbering", auto_sheet_numbering),
        ):
            if value is not None:
                params[key] = "true" if value else "false"
        for key, value in (class_generation or {}).items():
            if key not in _CLASS_GEN_PROJECT or not isinstance(value, bool):
                return {
                    "ok": False,
                    "reason": "class_generation takes "
                    + ", ".join(_CLASS_GEN_PROJECT)
                    + " as True / False",
                }
            params[key] = "true" if value else "false"
        if sheet_class_generation:
            if not class_gen_document.strip():
                return {"ok": False, "reason": "sheet_class_generation needs class_gen_document"}
            for key, value in sheet_class_generation.items():
                if key == "net_class_auto_scope":
                    text = str(value).strip().lower()
                    if text in _NET_CLASS_SCOPES:
                        params[key] = str(_NET_CLASS_SCOPES.index(text))
                    elif text in ("0", "1", "2"):
                        params[key] = text
                    else:
                        return {
                            "ok": False,
                            "reason": "net_class_auto_scope is " + ", ".join(_NET_CLASS_SCOPES),
                        }
                elif key in _CLASS_GEN_SHEET and isinstance(value, bool):
                    params[key] = "true" if value else "false"
                else:
                    return {
                        "ok": False,
                        "reason": "sheet_class_generation takes "
                        + ", ".join(_CLASS_GEN_SHEET)
                        + " (True / False) and net_class_auto_scope",
                    }
            params["class_gen_document"] = class_gen_document.strip()
        elif class_gen_document.strip():
            return {"ok": False, "reason": "class_gen_document goes with sheet_class_generation"}
        if project_path:
            params["project_path"] = project_path
        reply = await get_bridge().send_command_async("project.project_setup", params, timeout=60.0)
        if isinstance(reply, dict) and isinstance(reply.get("hierarchy_mode"), int):
            mode = reply["hierarchy_mode"]
            if 0 <= mode < len(_HIERARCHY_MODES):
                reply["hierarchy_mode_name"] = _HIERARCHY_MODES[mode]
        return reply

    # ------------------------------------------------------------------
    # Additional project operations
    # ------------------------------------------------------------------

    @mcp.tool()
    async def proj_list_open() -> dict[str, Any]:
        """List all currently open projects in the Altium workspace.

        Returns:
            Dictionary with "projects" array (each: project_name,
            project_path, document_count) and "count"
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("project.get_open_projects", {})
        return result

    @mcp.tool()
    async def proj_import_document(
        source_path: str,
    ) -> dict[str, Any]:
        """Import a document into the focused project from an external path.

        Altium writes a copy into the project directory (if not already
        there), as Save Copy As, then it is added to the project and the
        project file saved. A file already at the new path is refused.

        Args:
            source_path: Full path to the source document (SchDoc, PcbDoc, etc.)

        Returns:
            Dictionary with success status, source_path, and dest_path
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "project.import_document", {"source_path": source_path}
        )
        return result

    @mcp.tool()
    async def proj_get_path() -> dict[str, Any]:
        """Get the full path of the currently focused project file.

        Returns:
            Dictionary with project_path, project_dir, and project_name
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("project.get_project_path")
        return result

    @mcp.tool()
    async def proj_get_options(
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Get project options: output path, hierarchy mode, compiler settings.

        Returns configuration details including output directory, hierarchy mode,
        document counts, variant count, channel settings, and net naming options.

        Args:
            project_path: Optional project path. If None, uses active project.

        Returns:
            Dictionary with project_name, output_path, hierarchy_mode,
            logical_document_count, physical_document_count, variant_count,
            channel settings, and net naming options
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async("project.get_project_options", params)
        return result
