# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""EasyEDA projects, documents, panels and checkpoints.

Part of the easyeda tools; see the package docstring.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from . import (
    _as_list,
    _call,
    _checkpoint_dir,
    _destructive_refusal,
    _local_extension_build,
)


def register(mcp):
    """Register these 41 easyeda tools; return them by name."""

    @mcp.tool()
    async def easyeda_ping() -> dict[str, Any]:
        """Is an EasyEDA editor connected, and to which document?

        The editor dials out to this server rather than being driven by
        it, so a failure here usually means the extension is not running
        rather than that EasyEDA is closed. The reply names the current
        document kind, because a PCB command aimed at a schematic tab is
        meaningless and finding that out from a confusing error is worse
        than being told.

        It also reports whether the editor is running THIS tree's build
        of the extension. That is not housekeeping: an extension that
        is installed, enabled and months old is indistinguishable from
        a current one in EasyEDA's Extensions Manager, same name, same
        uuid, same size. A whole session was once spent reading "the
        export fix is broken" off an editor that was simply running a
        build from before the fix.

        Returns:
            The editor's reply plus ``build_matches`` (True, False, or
            None when either side cannot say) and, when it does not
            match, ``build_warning`` naming both builds and the remedy.
        """
        reply = _call("system.ping", timeout=5.0)
        if not reply.get("ok"):
            return reply

        # Names the expected version and the file to import, and
        # repeats the permission the editor needs before it will open a
        # connection at all.
        from ...bridge.easyeda_expected import check as _version_check

        reply.update(_version_check(reply.get("build")))

        expected = _local_extension_build()
        reported = reply.get("build")
        if not expected or not reported:
            # Never guess from silence: an extension predating the
            # stamp reports no build, and calling that stale would cry
            # wolf on every one of them.
            reply["build_matches"] = None
        elif reported == expected:
            reply["build_matches"] = True
        else:
            reply["build_matches"] = False
            reply["build_warning"] = (
                f"the editor is running extension build {reported}, but "
                f"this server's tree builds {expected}. Anything you "
                f"test is the OLDER code. Rebuild with "
                f"extensions/easyeda/build.py and re-import the .eext; "
                f"re-importing the same version number is a silent "
                f"no-op, so bump the version in extension.json first.")

        # Which runtimes are reachable, not just which one answered.
        # EasyEDA gives each document type its own extension host, so
        # "connected" was never the question a caller actually has:
        # with only a PCB tab open every sch_* call fails, and the
        # reply here said `document: "pcb"` and left the reader to
        # infer the rest. Now it says what is missing and why.
        try:
            from ...bridge import easyeda_bridge as _eb

            status = _eb.get_easyeda_bridge().status()
        except Exception:                              # noqa: BLE001
            return reply

        contexts = status.get("editor_contexts") or []
        reply["editors_connected"] = status.get("editors_connected")
        reply["editor_contexts"] = contexts
        if status.get("editors_connected") == 1:
            reply["single_runtime_note"] = (
                "one editor runtime is connected, so only the commands "
                "that document type provides will work. Open the other "
                "document (a schematic alongside a PCB, or the reverse) "
                "and connect it too if a whole sch-to-PCB flow is "
                "wanted; the bridge keeps both and routes by namespace.")
        return reply

    @mcp.tool()
    async def easyeda_get_capabilities() -> dict[str, Any]:
        """Which parts of the EasyEDA API exist in the CURRENT context.

        EasyEDA loads its API per document type: its own pro-api
        manifest declares separate services for default, sch, symbol,
        pcb and panel. On the start page only the reduced default
        surface is present, so every pcb_* and sch_* class is undefined
        and every read fails with "Cannot read properties of
        undefined". Those failures look like defects in this project
        and are not.

        Read this FIRST when commands fail in a way that makes no
        sense. One call reports which classes the editor actually
        injected and what each can do, which sixty-four failing probes
        can only hint at.

        The answer depends on the open document, so it is a measurement
        of this moment rather than a property of the editor.
        """
        return _call("system.capabilities", timeout=30.0)

    @mcp.tool()
    async def easyeda_invoke(
        class_name: str,
        method: str,
        args: Optional[list[Any]] = None,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Call any EasyEDA API method directly.

        The escape hatch, and the reason new capability no longer costs
        an extension re-import. Everything else here is a named tool
        over one or two of these calls; this reaches the rest of the 92
        classes without new extension code.

        WHAT IT IS FOR: measuring. A method whose arguments or reply
        shape nobody has seen can be tried here, once, and what it
        answers decides whether a proper tool is worth writing. Several
        features currently rest on a guessed reply shape precisely
        because there was no way to ask.

        WHAT IT IS NOT FOR: routine work. A named tool validates its
        arguments, reports what the editor answered rather than
        assuming, and carries the accumulated knowledge of what goes
        wrong. This has none of that, so anything worth doing twice is
        worth a tool.

        DESTRUCTIVE METHODS NEED confirm. Any method starting delete,
        remove, clear, destroy or reset is refused without it, on both
        sides. Otherwise this would be a hole straight through every
        confirm guard in the surface.

        The value comes back exactly as the editor gave it, including
        null and false. Those are how this API declines, and reading a
        falsey answer as success is the single most common bug this
        backend has produced.

        Args:
            class_name: an API class, e.g. "pcb_Layer". Call
                easyeda_get_capabilities for what exists in the current
                document.
            method: the method on it, e.g. "getAllLayers".
            args: positional arguments, in order.
            confirm: required for a destructive-looking method.
        """
        if not str(class_name or "").strip():
            return {"ok": False, "reason": "class_name is required"}
        if not str(method or "").strip():
            return {"ok": False, "reason": "method is required"}
        refusal = _destructive_refusal(class_name, method, confirm)
        if refusal:
            return refusal
        arg_list = _as_list(args, "args")
        if isinstance(arg_list, dict):
            return arg_list
        params: dict[str, Any] = {
            "class_name": class_name, "method": method,
            "args": arg_list,
        }
        if confirm:
            params["confirm"] = True
        return _call("system.invoke", params, timeout=60.0)

    @mcp.tool()
    async def easyeda_invoke_batch(
        calls: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Several easyeda_invoke calls in one round trip.

        What makes the generic path usable for real work. A per-item
        loop over a hundred primitives is a hundred round trips; this
        is one, and the editor runs them in order.

        Each result is reported individually. A failure in the middle
        does not lose the answers either side of it, because a partial
        result naming what failed is usable and an exception is not.

        Args:
            calls: a list of ``{"class_name", "method", "args",
                "confirm"}`` dicts, same fields as easyeda_invoke.
        """
        call_list = _as_list(calls, "calls")
        if isinstance(call_list, dict):
            return call_list
        if not call_list:
            return {"ok": False, "reason": "calls must not be empty"}
        cleaned = []
        for index, call in enumerate(call_list):
            if not isinstance(call, dict):
                # Reached only for a genuine non-object entry now. A JSON
                # STRING used to land here as its first character, and
                # "call 0 is not an object" then pointed at the caller's
                # data instead of at the type of the argument.
                return {"ok": False,
                        "reason": f"call {index} is not an object, it is a "
                                  f"{type(call).__name__}"}
            if not str(call.get("class_name") or "").strip():
                return {"ok": False,
                        "reason": f"call {index} has no class_name"}
            if not str(call.get("method") or "").strip():
                return {"ok": False,
                        "reason": f"call {index} has no method"}
            refusal = _destructive_refusal(
                call["class_name"], call["method"],
                call.get("confirm") is True)
            if refusal:
                # Refuse the WHOLE batch rather than running the calls
                # around it. The editor executes a batch in order, so a
                # partial run would leave the design half changed with
                # no record of where it stopped.
                refusal["reason"] = (f"call {index}: {refusal['reason']}")
                return refusal
            entry_args = _as_list(call.get("args"), f"call {index} args")
            if isinstance(entry_args, dict):
                return entry_args
            entry = {"class_name": call["class_name"],
                     "method": call["method"],
                     "args": entry_args}
            if call.get("confirm") is True:
                entry["confirm"] = True
            cleaned.append(entry)
        return _call("system.batch", {"calls": cleaned}, timeout=180.0)

    @mcp.tool()
    async def easyeda_list_boards() -> dict[str, Any]:
        """Every PCB in the open project, with the current one marked."""
        return _call("pcb.list_boards")

    @mcp.tool()
    async def easyeda_save() -> dict[str, Any]:
        """Save the current PCB document."""
        return _call("pcb.save", timeout=60.0)

    @mcp.tool()
    async def easyeda_open_document(uuid: str = "") -> dict[str, Any]:
        """Open a document in the editor by uuid.

        Args:
            uuid: from a schematic, PCB or project listing.
        """
        if not str(uuid).strip():
            return {"ok": False, "reason": "uuid is required"}
        reply = _call("editor.open_document", timeout=60.0,
                      params={"uuid": uuid})
        if not reply.get("ok") or reply.get("opened") is False:
            return reply
        if reply.get("ready") is not None:
            # A build that waits for readability itself. Nothing to add.
            return reply

        # Wait for the document to become readable, for extension
        # builds that do not wait themselves.
        #
        # openDocument returns before the document can answer reads, so
        # a read issued immediately afterwards times out while the same
        # read a moment later succeeds.
        #
        # Polling ping is cheap and asks the one question that requires
        # the document to be loaded. The outcome is reported, because
        # opened but not readable is a distinct state that must not be
        # returned as a plain success.
        import time as _time

        deadline = _time.time() + 6.0
        kind = None
        while _time.time() < deadline:
            probe = _call("system.ping", timeout=8.0)
            kind = str(probe.get("document") or "") if probe.get("ok") else ""
            if kind in ("pcb", "schematic"):
                break
            _time.sleep(0.25)
        reply["ready"] = kind in ("pcb", "schematic")
        reply["document"] = kind
        if not reply["ready"]:
            reply["warning"] = (
                f"the document opened but reports kind {kind!r}, so a "
                f"read now may hang. Retry, or open it in the editor")
        return reply

    @mcp.tool()
    async def easyeda_activate_document(tab_id: str = "") -> dict[str, Any]:
        """Switch to an already-open TAB, by its tab id.

        Different from opening a document: this brings a tab that is
        already there to the front, and it is how a session moves
        between the schematic and the board.

        That matters more here than it would elsewhere. EasyEDA serves a
        different API depending on which document is focused, so most
        pcb_* reads answer nothing at all from a schematic tab and the
        reverse. Switching first is the fix for a whole family of
        "returned nothing" results.

        A TAB ID IS NOT A DOCUMENT UUID, and nothing converts one to the
        other. ``easyeda_open_document`` returns ``tab_id``, which is
        the only place in the API one can be obtained; if you have only
        a uuid, open the document instead. This previously passed a
        document uuid, which the call does not accept.

        Args:
            tab_id: from ``easyeda_open_document``.
        """
        if not str(tab_id).strip():
            return {"ok": False, "reason": (
                "tab_id is required: activateDocument takes a tab id, not "
                "a document uuid, and nothing converts between them. "
                "easyeda_open_document returns tab_id")}
        return _call("editor.activate_document", timeout=60.0,
                     params={"tab_id": tab_id})

    @mcp.tool()
    async def easyeda_save_schematic() -> dict[str, Any]:
        """Save the current schematic document.

        Separate from ``easyeda_save``, which saves the PCB. Saving one
        does not save the other, and assuming it does is how edits get
        lost.
        """
        return _call("sch.save", timeout=60.0)

    @mcp.tool()
    async def easyeda_get_environment() -> dict[str, Any]:
        """Which EasyEDA this is, and whether it is online.

        Worth reading FIRST when something behaves oddly. Pro, JLCEDA
        Pro and the private edition do not expose the same API surface,
        and offline mode changes what a library call can reach, so a
        failure that looks like a bug here is often an edition or a
        connectivity difference. Reporting it lets that be attributed
        rather than guessed at.
        """
        return _call("sys.environment")

    @mcp.tool()
    async def easyeda_list_boards_dmt() -> dict[str, Any]:
        """Boards in the workspace, at the document-manager level.

        Distinct from ``easyeda_list_boards``, which lists the PCBs in
        the open project.
        """
        return _call("dmt.boards")

    @mcp.tool()
    async def easyeda_list_panels() -> dict[str, Any]:
        """Panels in the workspace.

        A panel is how several boards are stepped and repeated for
        fabrication, so it is where an array that differs from the board
        it was built from would show up.
        """
        return _call("dmt.panels")

    @mcp.tool()
    async def easyeda_get_current_panel() -> dict[str, Any]:
        """The panel document currently open, if one is.

        No panel open is a normal answer rather than a failure, and it
        comes back as ``open: false`` so a caller can tell it apart from
        a read that went wrong.
        """
        return _call("dmt.current_panel")

    @mcp.tool()
    async def easyeda_get_panel(uuid: str) -> dict[str, Any]:
        """One panel by uuid, from easyeda_list_panels.

        Args:
            uuid: the panel's identifier.
        """
        if not str(uuid or "").strip():
            return {"ok": False, "reason": "uuid is required"}
        return _call("dmt.panel_info", {"uuid": uuid})

    @mcp.tool()
    async def easyeda_create_panel(name: str = "") -> dict[str, Any]:
        """Create a panel document.

        This is where a panelised fabrication starts on EasyEDA, and it
        is NOT the same thing as Altium's step-and-repeat: it makes the
        document, and nothing here arranges boards inside it. dmt_Panel
        has no add, insert or place method and neither does dmt_Board,
        so populating the panel appears not to be exposed to extensions
        at all. Treat this as document management.

        NAMING IS A SECOND STEP. ``createPanel()`` takes no arguments,
        so the panel is created with the editor's default name and then
        renamed. The reply reports ``created`` and ``named`` separately,
        because a panel that exists under the wrong name is a different
        outcome from one that was never made. Before this the name was
        passed to a method that does not accept it and was silently
        dropped, so the rename never happened at all.

        Args:
            name: what to call it. Applied by a follow-up rename. Left
                empty, the editor's default name stands.
        """
        params = {}
        if str(name or "").strip():
            params["name"] = name
        return _call("dmt.create_panel", params)

    @mcp.tool()
    async def easyeda_rename_panel(uuid: str, name: str) -> dict[str, Any]:
        """Rename a panel document.

        Args:
            uuid: the panel's identifier.
            name: the new name.
        """
        if not str(uuid or "").strip():
            return {"ok": False, "reason": "uuid is required"}
        if not str(name or "").strip():
            return {"ok": False, "reason": "name is required"}
        return _call("dmt.rename_panel", {"uuid": uuid, "name": name})

    @mcp.tool()
    async def easyeda_delete_panel(
        uuid: str,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Delete a panel document. There is no undo.

        Checkpoints on this backend save ONE open document, so a deleted
        panel is not something this side can put back.

        Args:
            uuid: the panel's identifier.
            confirm: must be true. Nothing is sent without it.
        """
        if not str(uuid or "").strip():
            return {"ok": False, "reason": "uuid is required"}
        if not confirm:
            return {
                "ok": False,
                "reason": ("pass confirm=true to delete this panel; "
                           "there is no undo"),
            }
        return _call("dmt.delete_panel", {"uuid": uuid, "confirm": True})

    @mcp.tool()
    async def easyeda_get_project_info() -> dict[str, Any]:
        """The open project: name, uuid, and what it contains."""
        return _call("proj.info")

    @mcp.tool()
    async def easyeda_list_schematic_pages() -> dict[str, Any]:
        """Pages of the current schematic.

        A multi-page schematic is the normal case on anything real, and
        a tool that only ever saw page one would silently report a
        fraction of the design.
        """
        return _call("sch.list_pages")

    # ---- projects ---------------------------------------------------

    @mcp.tool()
    async def easyeda_list_projects() -> dict[str, Any]:
        """Every project uuid the editor lists.

        Uuids only. Pair with ``easyeda_get_project`` for names, which is
        two calls rather than one but avoids a list that goes stale in a
        different way from the editor's own.

        AN EMPTY LIST DOES NOT MEAN NO PROJECTS. Measured on a live
        editor with a team project open and working: the list came back
        empty while the project's own uuid answered
        ``easyeda_get_project`` perfectly. So when the list is empty this
        also reports the OPEN project separately, because "0 projects"
        while the user is looking at one reads as a broken tool.
        """
        reply = _call("proj.list")
        if not reply.get("ok"):
            return reply
        uuids = reply.get("project_uuids")
        if uuids:
            return reply

        info = _call("proj.info")
        project = info.get("project") if info.get("ok") else None
        reply["open_project"] = project if isinstance(project, dict) else None
        reply["note"] = (
            "the editor listed no projects. That is its own answer rather "
            "than a failed read, and it has been seen while a project was "
            "open and working, so it does not mean there are none. Any "
            "open project is reported here as open_project")
        return reply

    @mcp.tool()
    async def easyeda_get_project(uuid: str) -> dict[str, Any]:
        """One project's details, by uuid.

        Args:
            uuid: the project.
        """
        if not uuid.strip():
            return {"ok": False, "reason": "uuid is required"}
        return _call("proj.get", {"uuid": uuid})

    @mcp.tool()
    async def easyeda_open_project(uuid: str) -> dict[str, Any]:
        """Open a project in the editor.

        Changes what every other tool here is looking at, so a command
        sent immediately after may land on a document that is still
        loading.

        Args:
            uuid: the project.
        """
        if not uuid.strip():
            return {"ok": False, "reason": "uuid is required"}
        return _call("proj.open", {"uuid": uuid}, timeout=120.0)

    @mcp.tool()
    async def easyeda_create_project(
        name: str, internal_name: str = "", description: str = "",
        team_uuid: str = "", folder_uuid: str = "",
    ) -> dict[str, Any]:
        """Create a project.

        Args:
            name: the display name.
            internal_name: the short name, if it should differ from the
                display name.
            description: free text.
            team_uuid: create it under a team rather than personally.
            folder_uuid: put it in a folder.
        """
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        params: dict[str, Any] = {"name": name}
        for key, value in (("internal_name", internal_name),
                           ("description", description),
                           ("team_uuid", team_uuid),
                           ("folder_uuid", folder_uuid)):
            if value:
                params[key] = value
        return _call("proj.create", params, timeout=120.0)

    @mcp.tool()
    async def easyeda_compare_schematic_pcb() -> dict[str, Any]:
        """Do the schematic and the board hold the same components?

        Compared by designator, which is the only identifier both sides
        carry. Two lists that disagree mean the board has not been
        updated from the schematic, or has been updated and edited
        since.

        This is this project's comparison, not the editor's, and the
        reason is narrower than "EasyEDA has none".

        The editor does carry comparison calls. ``sys_Tool`` documents
        ``netlistComparison(netlist1, netlist2)``, marked beta with an
        unspecified return, and a live capture also shows
        ``pcbComparison`` and ``schematicComparison``, which the
        published reference does not describe at all. All three take
        two artefacts the CALLER supplies rather than reading the open
        design, so they answer a different question from this one.

        The other candidate, ``import_schematic_changes``, APPLIES the
        schematic rather than reporting on it: running it to find out
        what differs would change the board to answer a question about
        it.

        So this compares designator lists itself. Reaching for
        ``netlistComparison`` would mean exporting both netlists first
        and trusting an unspecified reply shape.
        """
        schematic = _call("sch.components", timeout=60.0)
        if not schematic.get("ok"):
            return schematic
        board = _call("pcb.components", timeout=60.0)
        if not board.get("ok"):
            return board

        def _designators(payload: dict, key: str) -> tuple[dict, int, int]:
            """(by designator, sheets skipped, items with no designator).

            The component list
            contains SHEETS as well as parts, told apart by
            ``componentType``, and a part's ``name`` is a display
            FORMULA (``={Partnumber}``) rather than a designator. The
            earlier version fell back to ``name``, so a part missing its
            designator was keyed by that formula and turned up as a
            component present in the schematic and absent from the
            board: a difference that does not exist.
            """
            out: dict[str, dict] = {}
            sheets = unidentified = 0
            for item in payload.get(key) or []:
                if not isinstance(item, dict):
                    continue
                kind = str(item.get("componentType") or "").strip().lower()
                if kind and kind != "part":
                    sheets += 1
                    continue
                designator = str(item.get("designator") or "").strip()
                if not designator:
                    # Counted, never guessed at. A part with no
                    # designator cannot be matched, and saying so beats
                    # inventing a key that always mismatches.
                    unidentified += 1
                    continue
                out[designator] = item
            return out, sheets, unidentified

        sch, sch_sheets, sch_unnamed = _designators(schematic, "components")
        pcb, _, pcb_unnamed = _designators(board, "components")

        only_schematic = sorted(set(sch) - set(pcb))
        only_board = sorted(set(pcb) - set(sch))

        return {
            "ok": True,
            "verified_live": board.get("verified_live"),
            "schematic_count": len(sch),
            "pcb_count": len(pcb),
            "sheets_skipped": sch_sheets,
            "schematic_without_designator": sch_unnamed,
            "pcb_without_designator": pcb_unnamed,
            "in_schematic_only": only_schematic,
            "in_pcb_only": only_board,
            "matched": len(set(sch) & set(pcb)),
            "consistent": not only_schematic and not only_board,
            "note": ("a part with no designator is counted, not matched: "
                     "an unannotated schematic reports differences that "
                     "annotation, not editing, resolves"),
        }

    @mcp.tool()
    async def easyeda_checkpoint(label: str = "") -> dict[str, Any]:
        """Save the open document so a later change can be undone.

        Worth taking before ``easyeda_run_plan`` or any of the
        confirm-guarded tools, which is the whole reason it exists.

        Captures ONE document, the open one, not the project. The Altium
        side snapshots a whole project directory; this backend has no
        directory the server can reach, so what is saved is the document
        the editor currently has.

        Args:
            label: a note to recognise it by later.
        """
        import time

        captured = _call("sys.document_source", timeout=120.0)
        if not captured.get("ok"):
            return captured

        source = captured.get("source")
        if not isinstance(source, str) or not source:
            # An empty source would restore an empty document, which is
            # a worse outcome than not having a checkpoint at all.
            return {"ok": False, "reason": (
                "the editor returned no document source, so there is "
                "nothing to restore from and no checkpoint was made")}

        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
        checkpoint_id = f"{stamp}-{abs(hash(source)) % 10000:04d}"
        record = {
            "id": checkpoint_id,
            "label": label,
            "document": captured.get("document", ""),
            "name": captured.get("name", ""),
            "captured": stamp,
            "source": source,
        }
        path = _checkpoint_dir() / f"{checkpoint_id}.json"
        path.write_text(json.dumps(record), encoding="utf-8")

        return {
            "ok": True,
            "checkpoint_id": checkpoint_id,
            "label": label,
            "document": record["document"],
            "name": record["name"],
            "size": len(source),
        }

    @mcp.tool()
    async def easyeda_list_checkpoints() -> dict[str, Any]:
        """Checkpoints taken on this machine, newest first."""

        out = []
        for path in sorted(_checkpoint_dir().glob("*.json"), reverse=True):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                # A corrupt file is reported rather than skipped: a
                # checkpoint that cannot be read is exactly what someone
                # needs to know before relying on it.
                out.append({"id": path.stem, "unreadable": True})
                continue
            out.append({
                "id": record.get("id", path.stem),
                "label": record.get("label", ""),
                "document": record.get("document", ""),
                "name": record.get("name", ""),
                "captured": record.get("captured", ""),
                "size": len(record.get("source", "")),
            })
        return {"ok": True, "checkpoints": out, "count": len(out)}

    @mcp.tool()
    async def easyeda_restore_checkpoint(
        checkpoint_id: str, confirm: bool = False, force: bool = False,
    ) -> dict[str, Any]:
        """Put a saved document back, replacing what is open.

        DESTRUCTIVE: it replaces the whole open document. Refused
        unless ``confirm`` is true.

        Refused as well when the open document is not the one the
        checkpoint came from. Restoring a snapshot of board A over board
        B destroys B and looks like a successful restore, which is the
        worst shape a safety net can fail in. ``force`` overrides that
        for the case where the document was legitimately renamed.

        Args:
            checkpoint_id: from ``easyeda_list_checkpoints``.
            confirm: must be true for anything to happen.
            force: restore even onto a different document.
        """

        if not confirm:
            return {"ok": False, "reason": (
                "restore_checkpoint replaces the whole open document. "
                "Pass confirm=True if that is intended.")}

        path = _checkpoint_dir() / f"{checkpoint_id}.json"
        if not path.is_file():
            return {"ok": False, "reason": (
                f"no checkpoint {checkpoint_id!r}")}
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {"ok": False, "reason": f"checkpoint unreadable: {exc}"}

        source = record.get("source")
        if not isinstance(source, str) or not source:
            return {"ok": False, "reason": (
                "the checkpoint holds no source; restoring it would "
                "empty the document")}

        if not force:
            current = _call("sys.document_source", timeout=120.0)
            if not current.get("ok"):
                return current
            here = str(current.get("name") or "")
            there = str(record.get("name") or "")
            if there and here and here != there:
                return {"ok": False, "reason": (
                    f"this checkpoint was taken on {there!r} and the open "
                    f"document is {here!r}. Restoring would replace a "
                    f"different design and report success. Pass "
                    f"force=True only if it was renamed.")}

        return _call("sys.set_document_source",
                     {"source": source, "confirm": True}, timeout=180.0)

    # ---- removing documents ------------------------------------------
    #
    # The Altium side has proj_remove_document, proj_delete_sheet and
    # proj_close; EasyEDA had nothing. These exist because a live
    # capabilities read confirmed the methods behind them.
    # Four other project-level gaps measured that day (annotate, variant
    # management, replace-component, project parameters) have no method
    # on any of the 92 classes, so they are not written rather than not
    # yet written.

    @mcp.tool()
    async def easyeda_delete_schematic(
        uuid: str, confirm: bool = False,
    ) -> dict[str, Any]:
        """Delete a schematic and every page in it.

        DESTRUCTIVE. Refused unless ``confirm`` is true, and the
        extension refuses independently, so a caller that forgets on one
        side is still stopped on the other.

        Take a checkpoint first: ``easyeda_checkpoint`` saves the open
        document, and this removes a whole schematic, which no
        checkpoint here can put back.

        Args:
            uuid: the schematic to delete; list them with
                ``easyeda_list_schematics``.
            confirm: must be true for anything to happen.
        """
        if not uuid.strip():
            return {"ok": False, "reason": (
                "uuid is required; list them with easyeda_list_schematics")}
        if not confirm:
            return {"ok": False, "reason": (
                "delete_schematic removes the schematic and every page in "
                "it. Pass confirm=True if that is intended.")}
        return _call("proj.delete_schematic",
                     {"uuid": uuid, "confirm": True}, timeout=30.0)

    @mcp.tool()
    async def easyeda_delete_schematic_page(
        uuid: str, confirm: bool = False,
    ) -> dict[str, Any]:
        """Delete one page of a schematic.

        DESTRUCTIVE, and the narrower of the two: this removes a single
        sheet rather than the whole schematic.

        Args:
            uuid: the page; list them with
                ``easyeda_list_schematic_pages``.
            confirm: must be true for anything to happen.
        """
        if not uuid.strip():
            return {"ok": False, "reason": (
                "uuid is required; list pages with "
                "easyeda_list_schematic_pages")}
        if not confirm:
            return {"ok": False, "reason": (
                "delete_schematic_page removes the page and everything "
                "drawn on it. Pass confirm=True if that is intended.")}
        return _call("proj.delete_schematic_page",
                     {"uuid": uuid, "confirm": True}, timeout=30.0)

    @mcp.tool()
    async def easyeda_delete_pcb(
        uuid: str, confirm: bool = False,
    ) -> dict[str, Any]:
        """Delete a board, including its routing.

        DESTRUCTIVE. The routing is the expensive part: a board deleted
        by mistake is hours of work, and nothing on this side can
        restore it.

        Args:
            uuid: the board; list them with ``easyeda_list_boards``.
            confirm: must be true for anything to happen.
        """
        if not uuid.strip():
            return {"ok": False, "reason": (
                "uuid is required; list boards with easyeda_list_boards")}
        if not confirm:
            return {"ok": False, "reason": (
                "delete_pcb removes the board, including its routing. "
                "Pass confirm=True if that is intended.")}
        return _call("proj.delete_pcb",
                     {"uuid": uuid, "confirm": True}, timeout=30.0)

    @mcp.tool()
    async def easyeda_delete_project(
        uuid: str, confirm: bool = False,
    ) -> dict[str, Any]:
        """NOT POSSIBLE on EasyEDA. Delete the parts, or use the UI.

        EasyEDA'S API CANNOT DELETE A PROJECT. ``dmt_Project`` offers
        create, open, move and the info reads, and no other class
        deletes one either: the document tree can remove a board, a
        folder, a panel, a PCB, a schematic and a schematic page, but
        never the project itself.

        This previously called a method that does not exist, so it threw
        a TypeError AFTER the caller had confirmed a destructive
        operation. It now refuses up front and says what can be deleted.

        Use ``easyeda_delete_schematic``, ``easyeda_delete_pcb`` or
        ``easyeda_delete_panel`` for the contents, and the EasyEDA UI
        for the project.

        Args:
            uuid: accepted and unused, so an existing caller gets the
                explanation rather than a signature error.
            confirm: accepted and unused, for the same reason.
        """
        return {"ok": False, "reason": (
            "EasyEDA has no project-delete API. dmt_Project offers "
            "create, open, move and the info reads, and nothing "
            "anywhere deletes a project. Delete the contents with "
            "easyeda_delete_schematic, easyeda_delete_pcb or "
            "easyeda_delete_panel, and the project itself from the "
            "EasyEDA UI.")}

    @mcp.tool()
    async def easyeda_close_document(uuid: str) -> dict[str, Any]:
        """Close an open document without deleting anything.

        The counterpart to ``easyeda_open_document``, and deliberately
        not confirm-guarded: nothing is removed, and what happens to
        unsaved changes is the editor's own business.

        Args:
            uuid: the document to close.
        """
        if not uuid.strip():
            return {"ok": False, "reason": "uuid is required"}
        return _call("editor.close_document", {"uuid": uuid})

    # ---- creating documents ------------------------------------------

    @mcp.tool()
    async def easyeda_create_schematic(name: str = "") -> dict[str, Any]:
        """Add a schematic to the open project.

        Part of the from-scratch path: create the project, then a
        schematic and a board inside it. Without these the backend can
        only work on something a human made first, which is the
        difference between editing a design and authoring one.

        Args:
            name: what to call it. The editor picks a default when
                empty.
        """
        params: dict[str, Any] = {}
        if name:
            params["name"] = name
        return _call("proj.create_schematic", params, timeout=60.0)

    @mcp.tool()
    async def easyeda_create_schematic_page(uuid: str) -> dict[str, Any]:
        """Add a page to an existing schematic.

        Args:
            uuid: the schematic, from ``easyeda_list_schematics``.
        """
        if not uuid.strip():
            return {"ok": False, "reason": "uuid is required"}
        return _call("proj.create_schematic_page", {"uuid": uuid},
                     timeout=60.0)

    @mcp.tool()
    async def easyeda_create_pcb(name: str = "") -> dict[str, Any]:
        """Add a board to the open project.

        Args:
            name: what to call it. The editor picks a default when
                empty.
        """
        params: dict[str, Any] = {}
        if name:
            params["name"] = name
        return _call("proj.create_pcb", params, timeout=60.0)

    @mcp.tool()
    async def easyeda_set_title_block(
        fields: dict[str, Any] | None = None, show: bool = True,
    ) -> dict[str, Any]:
        """Fill in the current schematic page's title block.

        What a printed sheet is identified by: title, author, revision,
        date. A design that reaches a fabricator with an empty title
        block is a real problem and an easy one to leave until last.

        Args:
            fields: field name to ``{"value": ..., "showTitle": bool,
                "showValue": bool}``. The field names are the editor's
                own, so read an existing sheet before guessing them.
            show: whether the title block is displayed at all. Setting
                fields while this is false fills in a block nobody sees.
        """
        params: dict[str, Any] = {"show": show}
        if fields:
            params["fields"] = dict(fields)
        return _call("sch.set_title_block", params)

    @mcp.tool()
    async def easyeda_get_workspaces() -> dict[str, Any]:
        """Workspaces the editor knows about, and which is current.

        Worth checking before creating anything: a project made in the
        wrong workspace is found by nobody looking for it.
        """
        return _call("sys.workspaces")

    @mcp.tool()
    async def easyeda_get_team() -> dict[str, Any]:
        """The current team, whose uuid every folder operation needs.

        EasyEDA files folders under a team even for a personal
        workspace, so this is the first call of any folder workflow.
        """
        return _call("dmt.team")

    @mcp.tool()
    async def easyeda_list_folders(team_uuid: str = "") -> dict[str, Any]:
        """Every project folder in a team, with its details.

        Args:
            team_uuid: from ``easyeda_get_team``.
        """
        if not str(team_uuid).strip():
            return {"ok": False, "reason": (
                "team_uuid is required; read it from easyeda_get_team")}
        return _call("dmt.folders", {"team_uuid": team_uuid},
                     timeout=120.0)

    @mcp.tool()
    async def easyeda_create_folder(
        team_uuid: str = "", name: str = "",
        parent_folder_uuid: str = "", description: str = "",
    ) -> dict[str, Any]:
        """Create a project folder, top-level or nested.

        Signature verified against the installed api-types.d.ts:
        the team uuid comes first everywhere in the folder API.

        Args:
            team_uuid: from ``easyeda_get_team``.
            name: the folder's name.
            parent_folder_uuid: parent for a nested folder; top-level
                when empty.
            description: optional description.
        """
        if not str(team_uuid).strip():
            return {"ok": False, "reason": (
                "team_uuid is required; read it from easyeda_get_team")}
        if not str(name).strip():
            return {"ok": False, "reason": "name is required"}
        return _call("dmt.create_folder", {
            "team_uuid": team_uuid, "name": name,
            "parent_folder_uuid": parent_folder_uuid,
            "description": description,
        })

    @mcp.tool()
    async def easyeda_move_project_to_folder(
        project_uuid: str = "", folder_uuid: str = "",
    ) -> dict[str, Any]:
        """Move a project into a folder, or to the top level.

        Args:
            project_uuid: from ``easyeda_list_projects``.
            folder_uuid: the destination; empty moves the project OUT
                of any folder, back to the top level, which is the
                documented meaning of omitting it.
        """
        if not str(project_uuid).strip():
            return {"ok": False, "reason": (
                "project_uuid is required; find it with "
                "easyeda_list_projects")}
        return _call("dmt.move_project_to_folder", {
            "project_uuid": project_uuid, "folder_uuid": folder_uuid,
        })

    return {k: v for k, v in locals().items() if callable(v)}
