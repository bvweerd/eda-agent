# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""PCB outputs: exports, renders, files, libraries and board statistics.

Part of the pcb tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any

from ...bridge import get_bridge
from ..editor_options import run_options
from . import _GERBER_OPTIONS, _PRINT_OPTIONS, source_pcblib


def register(mcp):
    """Register these 21 pcb tools."""

    @mcp.tool()
    async def pcb_gerber_options(
        units: int | None = None,
        decimals: int | None = None,
        sort_output: bool | None = None,
        software_arcs: bool | None = None,
        centre_on_film: bool | None = None,
        embed_apertures: bool | None = None,
        panelize: bool | None = None,
        g54: bool | None = None,
        relief_shapes_allowed: bool | None = None,
        flash_pads_only: bool | None = None,
        flash_all_fills: bool | None = None,
        plus_tolerance_mils: float | None = None,
        minus_tolerance_mils: float | None = None,
        film_x_mils: float | None = None,
        film_y_mils: float | None = None,
        border_mils: float | None = None,
        max_aperture_mils: float | None = None,
    ) -> dict[str, Any]:
        """Read, or set, the Gerber setup saved in the active board: the
        units and decimals, apertures, flashing, film size and border.

        Call with nothing to read; every option set is read back.
        proj_generate_fab_package writes the files.

        Args:
            units: Altium's number for the Gerber units (read it first).
            decimals: Altium's number for the coordinate format.
            sort_output: Sort the plot output.
            software_arcs: Write arcs as short straight segments.
            centre_on_film: Centre the plots on the film.
            embed_apertures: Write the apertures into each file (RS-274X).
            panelize: Plot the panel's layers.
            g54: Write G54 before each aperture change.
            relief_shapes_allowed: Allow relief apertures.
            flash_pads_only: Flash pad shapes only.
            flash_all_fills: Flash every fill.
            plus_tolerance_mils / minus_tolerance_mils: Aperture match
                tolerances.
            film_x_mils / film_y_mils: Film size.
            border_mils: Border around the plot.
            max_aperture_mils: Largest aperture.

        Returns:
            ``board``, ``options`` (by these names), ``changed``,
            ``not_applied``, ``refused`` and ``unknown``.
        """
        values = {
            "units": units,
            "decimals": decimals,
            "sort_output": sort_output,
            "software_arcs": software_arcs,
            "centre_on_film": centre_on_film,
            "embed_apertures": embed_apertures,
            "panelize": panelize,
            "g54": g54,
            "relief_shapes_allowed": relief_shapes_allowed,
            "flash_pads_only": flash_pads_only,
            "flash_all_fills": flash_all_fills,
            "plus_tolerance_mils": plus_tolerance_mils,
            "minus_tolerance_mils": minus_tolerance_mils,
            "film_x_mils": film_x_mils,
            "film_y_mils": film_y_mils,
            "border_mils": border_mils,
            "max_aperture_mils": max_aperture_mils,
        }
        for key, value in values.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if value < 0:
                    return {"ok": False, "reason": f"{key} is 0 or more"}
                if key.endswith("_mils"):
                    values[key] = float(value)
        return await run_options("pcb.output_options", _GERBER_OPTIONS, values, {"group": "gerber"})

    @mcp.tool()
    async def pcb_print_options(
        scale: float | None = None,
        scale_to_fit_page: bool | None = None,
        x_correction: float | None = None,
        y_correction: float | None = None,
        show_holes: bool | None = None,
        printer_fonts: bool | None = None,
        software_arcs: bool | None = None,
        pad_nets: bool | None = None,
        pad_numbers: bool | None = None,
        border_mils: float | None = None,
        composite_type: int | None = None,
        batch_type: int | None = None,
    ) -> dict[str, Any]:
        """Read, or set, the print setup saved in the active board:
        scale, fit to page, corrections, holes and pad labels.

        Call with nothing to read; every option set is read back.
        proj_export_pdf prints.

        Args:
            scale: Print scale (1 is full size).
            scale_to_fit_page: Fit the board to the page instead.
            x_correction / y_correction: Scale corrections for the
                printer (1 is none).
            show_holes: Draw the holes.
            printer_fonts: Print text with the printer's fonts.
            software_arcs: Draw arcs as short straight segments.
            pad_nets: Print net names on pads.
            pad_numbers: Print pad numbers.
            border_mils: Border around the print.
            composite_type / batch_type: Altium's numbers for how layers
                are combined and split into pages (read them first).

        Returns:
            ``board``, ``options`` (by these names), ``changed``,
            ``not_applied``, ``refused`` and ``unknown``.
        """
        values = {
            "scale": scale,
            "scale_to_fit_page": scale_to_fit_page,
            "x_correction": x_correction,
            "y_correction": y_correction,
            "show_holes": show_holes,
            "printer_fonts": printer_fonts,
            "software_arcs": software_arcs,
            "pad_nets": pad_nets,
            "pad_numbers": pad_numbers,
            "border_mils": border_mils,
            "composite_type": composite_type,
            "batch_type": batch_type,
        }
        for key in ("scale", "x_correction", "y_correction"):
            if values[key] is not None:
                if values[key] <= 0:
                    return {"ok": False, "reason": f"{key} is more than 0"}
                values[key] = float(values[key])
        for key in ("border_mils", "composite_type", "batch_type"):
            if values[key] is not None and values[key] < 0:
                return {"ok": False, "reason": f"{key} is 0 or more"}
        if border_mils is not None:
            values["border_mils"] = float(border_mils)
        return await run_options("pcb.output_options", _PRINT_OPTIONS, values, {"group": "print"})

    @mcp.tool()
    async def pcb_export_component_model(
        designator: str,
        out_path: str,
    ) -> dict[str, Any]:
        """Write one placed part's 3D model, as it sits on the board, to
        a STEP file. No dialog.

        proj_export_step writes the whole board; lib_export_3d_model
        writes a model from a library footprint.

        Args:
            designator: The part, e.g. "U1".
            out_path: Full path of the .step file to write.

        Returns:
            ``saved`` (what Altium answered) and ``written`` (a file is
            at out_path that was not there before, or is newer).
        """
        import os

        if not designator.strip():
            return {"ok": False, "reason": "designator is required"}
        if not out_path or not os.path.isabs(out_path):
            return {"ok": False, "reason": "out_path must be a full path"}
        if os.path.splitext(out_path)[1].lower() not in (".step", ".stp"):
            return {"ok": False, "reason": "out_path is a .step or .stp file"}
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        before = os.path.getmtime(out_path) if os.path.isfile(out_path) else None
        reply = await get_bridge().send_command_async(
            "pcb.export_component_model",
            {"designator": designator.strip(), "out_path": out_path},
            timeout=120.0,
        )
        if isinstance(reply, dict) and "saved" in reply:
            after = os.path.getmtime(out_path) if os.path.isfile(out_path) else None
            reply["written"] = after is not None and after != before
        return reply

    @mcp.tool()
    async def pcb_save_copy_as(
        target_path: str,
        source_path: str = "",
        backup: bool = True,
    ) -> dict[str, Any]:
        """Write the open board to another path, as File > Save Copy As.

        The target gets the board as it is in Altium, unsaved edits
        included; the open document keeps its path, project and modified
        state. An existing target is overwritten, after Altium saves it
        as ``<target>.bak`` with ``backup`` (default); a target open in
        Altium is refused. The copy joins no project.

        Args:
            target_path: Full path of the .PcbDoc to write.
            source_path: The open board to copy. Empty uses the focused
                board, or the only one open; several open with none
                focused is refused rather than guessed.
            backup: Keep the overwritten target as ``<target>.bak``.

        Returns:
            {"source", "target", "target_existed", "written",
            "open_board_path", "backup"} or an error. ``written`` is read
            from the target's file time, not assumed.
        """
        from pathlib import Path

        bridge = get_bridge()
        params = {"target_path": target_path}
        if source_path:
            params["board_path"] = source_path
        check = await bridge.send_command_async(
            "pcb.save_copy_as", {**params, "check_only": "true"}
        )
        if not isinstance(check, dict) or "target_exists" not in check:
            return check
        if backup and check.get("target_exists"):
            params["backup_path"] = target_path + ".bak"
        # Altium will not write into a folder that does not exist, and said
        # only written:false. The folder is made, and the reply says so.
        folder = Path(target_path).parent
        created_folder = ""
        if not folder.is_dir():
            try:
                folder.mkdir(parents=True)
                created_folder = str(folder)
            except OSError as e:
                return {
                    "success": False,
                    "written": False,
                    "error": f"the folder {folder} does not exist and "
                    f"could not be made: {e}. Nothing was written.",
                }
        result = await bridge.send_command_async("pcb.save_copy_as", params)
        if isinstance(result, dict):
            result.setdefault("backup", "")
            if created_folder:
                result["created_folder"] = created_folder
        return result

    @mcp.tool()
    async def pcb_make_library(
        out_path: str = "",
        add_to_project: bool = False,
        board_path: str = "",
    ) -> dict[str, Any]:
        """Make a PCB library of every footprint on a board, and save it.

        Altium's Design > Make PCB Library, which runs with no dialog.
        Altium names the library after the board, with a digit added
        when that name is taken, and leaves an empty file of that name
        until it is saved; with ``out_path`` the library is saved there
        instead and that empty file is removed. The saved library is then
        closed, because until it is reopened its footprints read in the
        board's frame.

        Args:
            out_path: Full path of the .PcbLib to write. Empty keeps
                Altium's name beside the board. An existing file is
                refused.
            add_to_project: Add the library to the board's project.
            board_path: The .PcbDoc. Defaults to the focused board.

        Returns:
            ``library`` (where it was saved), ``saved``, ``bytes``,
            ``footprint_count``, ``footprints``, ``made_as`` (Altium's
            name for it), ``added_to_project`` and ``closed``.
        """
        import os

        params: dict[str, Any] = {"add_to_project": "true" if add_to_project else "false"}
        if out_path:
            if not os.path.isabs(out_path) or not out_path.lower().endswith(".pcblib"):
                return {"ok": False, "reason": "out_path is a full path to a .PcbLib"}
            if os.path.exists(out_path):
                return {"ok": False, "reason": f"{out_path} exists; pick another name"}
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            params["out_path"] = out_path
        if board_path:
            params["board_path"] = board_path
        reply = await get_bridge().send_command_async("pcb.make_library", params, timeout=300.0)
        if not isinstance(reply, dict) or "library" not in reply:
            return reply
        lib = reply["library"]
        reply["bytes"] = os.path.getsize(lib) if os.path.isfile(lib) else 0
        if reply.get("saved"):
            closed = await get_bridge().send_command_async(
                "application.close_document", {"file_path": lib}, timeout=60.0
            )
            reply["closed"] = bool(isinstance(closed, dict) and closed.get("closed"))
        made = reply.get("made_as") or ""
        # The empty file Altium leaves under its own name (measured on AD
        # 26.11) goes once the library is saved elsewhere.
        if (
            made
            and os.path.normcase(made) != os.path.normcase(lib)
            and os.path.isfile(made)
            and os.path.getsize(made) == 0
        ):
            try:
                os.remove(made)
                reply["removed_empty_file"] = made
            except OSError:
                pass
        return reply

    @mcp.tool()
    async def pcb_get_pad_via_library(
        board_path: str = "",
        library_path: str = "",
    ) -> dict[str, Any]:
        """The pad and via templates a board holds, or a .PvLib holds.

        A board keeps its own pad/via library of the templates its pads
        and vias use. With ``library_path`` the .PvLib file is opened and
        read instead. Either way the installed pad/via libraries are
        listed too. Changes nothing.

        Args:
            board_path: The .PcbDoc. Defaults to the focused board.
            library_path: A .PvLib to read instead of a board.

        Returns:
            ``board_templates`` (or ``templates`` for a .PvLib)
            [{name, description, id, used_by}] and
            ``installed_libraries`` [{name, path, templates}].
        """
        params: dict[str, Any] = {}
        if library_path:
            if not library_path.lower().endswith(".pvlib"):
                return {"ok": False, "reason": "library_path is a .PvLib"}
            params["library_path"] = library_path
        elif board_path:
            params["board_path"] = board_path
        return await get_bridge().send_command_async(
            "pcb.get_pad_via_library", params, timeout=120.0
        )

    @mcp.tool()
    async def pcb_add_pad_via_template(
        component: str = "",
        pad: str = "",
        x: float | None = None,
        y: float | None = None,
        board_path: str = "",
    ) -> dict[str, Any]:
        """Make a pad or via template in the board's own pad/via library.

        From a pad (``component`` and ``pad``) or a via (``x``, ``y`` in
        mil from the board origin). Altium names the template from the
        object's shape and sizes, as "r55_60r14". The object itself is
        not linked to the template. Save the board to keep it.

        Args:
            component: Designator of the part that has the pad.
            pad: The pad's name on that part.
            x: A via's x, mil.
            y: A via's y, mil.
            board_path: The .PcbDoc. Defaults to the focused board.

        Returns:
            ``templates_before``, ``templates_after`` and
            ``board_templates`` read back.
        """
        params: dict[str, Any] = {}
        if component or pad:
            if not (component and pad):
                return {"ok": False, "reason": "give both component and pad"}
            if x is not None or y is not None:
                return {"ok": False, "reason": "give a pad or a via position, not both"}
            params.update(component=component, pad=pad)
        else:
            if x is None or y is None:
                return {"ok": False, "reason": "give component and pad, or x and y of a via"}
            params.update(x=repr(float(x)), y=repr(float(y)))
        if board_path:
            params["board_path"] = board_path
        return await get_bridge().send_command_async(
            "pcb.add_pad_via_template", params, timeout=120.0
        )

    @mcp.tool()
    async def pcb_make_pad_via_library(
        out_path: str,
        install: bool = False,
        board_path: str = "",
    ) -> dict[str, Any]:
        """Write a board's pad and via templates to a new .PvLib file.

        A new pad/via library is made, each template of the board's own
        library is copied into it, and it is saved; Altium puts one
        default template in every new pad/via library, so that one is
        there too. The saved library is closed, and ``install`` then adds
        it to the installed pad/via libraries, read back from that list.

        Args:
            out_path: Full path of the .PvLib to write; an existing file
                is refused.
            install: Install the new library.
            board_path: The .PcbDoc. Defaults to the focused board.

        Returns:
            ``board_templates``, ``copied``, ``saved``, ``closed``,
            ``installed`` and ``templates`` (the new library's, read back).
        """
        import os

        if not out_path or not os.path.isabs(out_path) or not out_path.lower().endswith(".pvlib"):
            return {"ok": False, "reason": "out_path is a full path to a .PvLib"}
        if os.path.exists(out_path):
            return {"ok": False, "reason": f"{out_path} exists; pick another name"}
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        params: dict[str, Any] = {"out_path": out_path}
        if board_path:
            params["board_path"] = board_path
        bridge = get_bridge()
        reply = await bridge.send_command_async("pcb.make_pad_via_library", params, timeout=300.0)
        if not isinstance(reply, dict) or "saved" not in reply:
            return reply
        reply["installed"] = False
        if reply.get("saved"):
            # Closed first: installing the library Altium has just made
            # leaves the installed list without it, while the same file
            # installs once closed or reopened (measured on AD 26.11).
            closed = await bridge.send_command_async(
                "application.close_document", {"file_path": out_path}, timeout=60.0
            )
            reply["closed"] = bool(isinstance(closed, dict) and closed.get("closed"))
        if install and reply.get("saved"):
            # An install sent at once does not show in the installed list;
            # the same install a couple of seconds later does (measured on
            # AD 26.11), so it is repeated until the list has the file.
            import asyncio

            listing_params = {"board_path": reply["board"]} if reply.get("board") else {}
            for attempt in range(6):
                if attempt:
                    await asyncio.sleep(1.0)
                await bridge.send_command_async(
                    "library.install_library", {"library_path": out_path}, timeout=120.0
                )
                listing = await bridge.send_command_async(
                    "pcb.get_pad_via_library", listing_params, timeout=120.0
                )
                paths = (
                    [
                        os.path.normcase(lib.get("path", ""))
                        for lib in (listing.get("installed_libraries") or [])
                    ]
                    if isinstance(listing, dict)
                    else []
                )
                if os.path.normcase(out_path) in paths:
                    reply["installed"] = True
                    break
        return reply

    @mcp.tool()
    async def pcb_clear_source_footprint_library(
        designator_filter: list[str] | None = None,
    ) -> dict[str, Any]:
        """Clear ``Comp.SourceFootprintLibrary`` on board components.

        A component remembers the library it came from, so after that
        library is renamed or moved, updates fail with "library not
        found". Clearing it makes Altium re-match by name from the
        Available Libraries: install the new library, run this, then the
        ECO.

        Args:
            designator_filter: Restrict to these designators
                (e.g. ``["U1", "U5"]``). ``None`` / empty clears all
                components on the board. Match is case-sensitive
                whole-string.

        Returns:
            Dict with ``{total, cleared}``. ``total`` counts components
            inspected after filter; ``cleared`` counts ones that
            actually had a non-empty SourceFootprintLibrary cleared.
        """
        bridge = get_bridge()
        params: dict[str, str] = {}
        if designator_filter:
            # A '|' inside a designator splits into two filter entries,
            # and a fragment like 'R1' matches a real component whose
            # library pin this tool then clears. Refuse rather than
            # strip.
            bad = [d for d in designator_filter if "|" in str(d)]
            if bad:
                return {
                    "ok": False,
                    "reason": f"designators {bad} contain '|', which is the "
                    "wire-format separator; fragments could match "
                    "other components, so the call is refused",
                }
            params["designator_filter"] = "|".join(str(d) for d in designator_filter)
        return await bridge.send_command_async(
            "pcb.clear_source_footprint_library",
            params,
            timeout=30.0,
        )

    @mcp.tool()
    async def pcb_update_footprints_from_library(
        designators: list[str],
        library_path: str = "",
        board_path: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Refresh placed parts from their edited PcbLib, with no ECO.

        For a footprint fixed in its library (silk, pads, 3D body) when
        the project ECO would also propose every other difference. Each
        part is replaced by a
        fresh copy from the library that keeps its side, rotation,
        position, designator and comment text as placed, locked state,
        pad nets by pad name, and its schematic link (SourceUniqueId and
        SourceHierarchicalPath, which multi-channel designs match on).

        A part is replaced only when the library holds its pattern and
        every pad that carried a net exists on the new footprint;
        otherwise it is left as it was and the reason is given. Routed
        copper is not touched, so check connectivity where pads moved.

        The part's PARAMETERS (LCSC number, manufacturer and the rest) are
        NOT carried over. Run proj_sync_pcb after a refresh, before writing
        a BOM from the board; pcb_component_parameters reads them.

        Args:
            designators: The parts to refresh, e.g. ``["C12", "J3"]``.
            library_path: The .PcbLib to load from. Empty uses each
                part's own SourceFootprintLibrary; for an integrated
                library that is its source .PcbLib, found beside it or up
                to three folders above (an IntLib is never opened: Altium
                asks to install or extract it).
            board_path: Focus this .PcbDoc first. Omit for the board in
                front.
            dry_run: Report what would be refreshed and change nothing.

        Returns:
            ``updated``, ``failed`` and per part ``ok``, ``pattern``,
            ``library``, ``pads_before``/``pads_after``, ``nets_bound``
            and a ``reason`` when it was left alone.
        """
        bad = [d for d in designators if "|" in str(d) or not str(d).strip()]
        if not designators or bad:
            return {
                "ok": False,
                "reason": (
                    "give one or more designators, none empty or containing "
                    f"'|', the wire-format separator: {bad}"
                ),
            }
        import os

        bridge = get_bridge()
        if board_path:
            focused = await bridge.send_command_async("pcb.focus_board", {"board_path": board_path})
            if not (focused or {}).get("focused", True):
                return {"ok": False, "reason": "could not focus that board", "focus": focused}
        names = [str(d).strip() for d in designators]
        plan = await bridge.send_command_async(
            "pcb.update_footprints_from_library",
            {"designators": "|".join(names), "library_path": library_path, "dry_run": "true"},
            timeout=120.0,
        )
        if not isinstance(plan, dict) or "items" not in plan:
            return plan
        board = plan.get("board") or board_path

        # LoadFromLibrary does not fail on a library that lacks the
        # pattern. MEASURED: pointed at a .PcbLib that does not exist, it
        # loaded the footprint from elsewhere, most likely the board's own
        # copy, and the part "refreshed" to exactly what it was. So each
        # library is checked to exist and to hold the pattern first.
        held: dict[str, set] = {}
        refused: list[dict[str, Any]] = []
        passing: list[str] = []
        library_of: dict[str, str] = {}
        plan_items: dict[str, dict] = {}
        for item in plan["items"]:
            if not item.get("ok"):
                refused.append(item)
                continue
            lib = item.get("library") or ""
            # A part can name its library without a folder: look beside
            # the board, where a project keeps its own libraries.
            if lib and not os.path.isabs(lib) and board:
                beside = os.path.join(os.path.dirname(str(board)), lib)
                if os.path.isfile(beside):
                    lib = beside
            source = source_pcblib(lib)
            if source is None:
                refused.append(
                    {
                        **item,
                        "ok": False,
                        "reason": (
                            f"{lib!r} is an integrated library and no source .PcbLib of "
                            "that name was found beside it; opening it would ask to "
                            "install or extract it, so pass library_path=<its .PcbLib>"
                        ),
                    }
                )
                continue
            if source != lib:
                item = {**item, "integrated_library": lib}
            if source != item.get("library"):
                item = {**item, "library": source}
            lib = source
            if not os.path.isfile(lib):
                refused.append(
                    {
                        **item,
                        "ok": False,
                        "reason": (
                            f"{lib!r} is not a library file on disk, so the "
                            "footprint would come from elsewhere; pass library_path"
                        ),
                    }
                )
                continue
            if lib not in held:
                listing = await bridge.send_command_async(
                    "library.get_footprints", {"library_path": lib}
                )
                held[lib] = {
                    str(f.get("name", "")).upper() for f in (listing or {}).get("footprints", [])
                }
            if str(item.get("pattern", "")).upper() not in held[lib]:
                refused.append(
                    {**item, "ok": False, "reason": (f"{item.get('pattern')} is not in {lib}")}
                )
                continue
            passing.append(item["designator"])
            library_of[item["designator"]] = lib
            plan_items[item["designator"]] = item
        if held and board:
            await bridge.send_command_async("pcb.focus_board", {"board_path": board})

        if dry_run or not passing:
            items = [plan_items[d] for d in passing] + refused
            return {
                "updated": 0,
                "would_update": len(passing),
                "failed": len(refused),
                "dry_run": dry_run,
                "board": board,
                "items": items,
            }
        # One call per library, always a .PcbLib: the handler loads every
        # part it is given from one library_path, and a part's own source
        # can be an IntLib, which Altium asks to install or extract.
        groups: dict[str, list[str]] = {}
        for d in passing:
            groups.setdefault(library_of[d], []).append(d)
        done: dict[str, Any] = {"updated": 0, "failed": 0, "items": [], "board": board}
        for lib, names_in in groups.items():
            reply = await bridge.send_command_async(
                "pcb.update_footprints_from_library",
                {"designators": "|".join(names_in), "library_path": lib, "dry_run": "false"},
                timeout=300.0,
            )
            if not isinstance(reply, dict) or "items" not in reply:
                return reply
            done["updated"] += reply.get("updated", 0)
            done["failed"] += reply.get("failed", 0)
            done["items"] += reply["items"]
            for key in ("board", "note", "warnings"):
                if key in reply and key != "board":
                    done.setdefault(key, reply[key])
        done["items"] += refused
        done["failed"] += len(refused)
        return done

    @mcp.tool()
    async def pcb_get_fab_stats() -> dict[str, Any]:
        """DFM (Design For Manufacturing) summary -- the numbers fab
        houses ask for on their quote forms.

        One IPC call returns:
          - ``board_width_mm``, ``board_height_mm``, ``board_area_mm2``
          - ``num_copper_layers``
          - ``vias_total``, ``vias_through``, ``vias_blind``,
            ``vias_buried``
          - ``pads_plated``, ``pads_unplated``, ``pads_slotted``
          - ``min_annular_ring_mils`` (plated holes, vias and pads)
          - ``min_track_width_mils`` (all copper layers)
          - ``smallest_hole_mils``, ``largest_hole_mils``,
            ``distinct_hole_count``

        Compare them with the chosen fab's published capabilities
        (``design_load_fab_profile``). Aspect ratio is not included; it
        needs ``pcb_get_layer_stackup``.

        Returns:
            Dict with all keys above. All linear measurements use the
            stated unit suffix (``_mm`` vs ``_mils``).
        """
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.get_fab_stats", {})

    @mcp.tool()
    async def pcb_render_png(
        path: str,
        dpi: int = 300,
        side: str = "top",
        config_type: str = "",
        config: str = "",
        show: bool = True,
    ) -> Any:
        """Draw the board as Altium itself draws it, into a PNG file.

        Altium's own renderer, so the picture is the board as the editor
        shows it (layers, colours, the view configuration), not a redraw
        from read-back data like ``pcb_render_svg``.

        Args:
            path: Full path of the .png to write.
            dpi: 25 to 2400 (default 300).
            side: ``top`` or ``bottom``.
            config_type, config: A view configuration to draw with; empty
                uses the board's current one.
            show: Also return the picture itself (scaled to 1568 pixels on
                its long side), so you see it without reading the file.

        Returns:
            ``written`` (a new file is there), ``size_bytes``,
            ``return_code`` (Altium's) and ``problem``; then the picture.
        """
        import os

        if not path or not os.path.isabs(path) or not path.lower().endswith(".png"):
            return {"ok": False, "reason": "path must be a full path to a .png"}
        if side not in ("top", "bottom"):
            return {"ok": False, "reason": "side is top or bottom"}
        if not 25 <= int(dpi) <= 2400:
            return {"ok": False, "reason": "dpi must be 25 to 2400"}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        out = await get_bridge().send_command_async(
            "pcb.render_png",
            {
                "path": path,
                "dpi": str(int(dpi)),
                "side": side,
                "config_type": config_type,
                "config": config,
            },
            timeout=300.0,
        )
        if not isinstance(out, dict):
            return out
        out["size_bytes"] = os.path.getsize(path) if os.path.isfile(path) else 0
        from ..images import with_picture

        return with_picture(out, path, show and bool(out["size_bytes"]))

    @mcp.tool()
    async def pcb_save_board_text(path: str, format: str = "json") -> dict[str, Any]:
        """Write the whole board to a JSON or ASCII text file, for diffs.

        Altium's own text form of the board, written to a separate file:
        the board document is not saved, renamed or marked changed
        (``board_name_kept`` confirms it). Two dumps of the same board
        compare line by line, which a binary PcbDoc does not.

        Args:
            path: Full path of the file to write; never the board itself.
            format: ``json`` or ``ascii``.
        """
        import os

        format = (format or "").lower()
        if format not in ("json", "ascii"):
            return {"ok": False, "reason": "format is json or ascii"}
        if not path or not os.path.isabs(path):
            return {"ok": False, "reason": "path must be a full path"}
        if path.lower().endswith((".pcbdoc", ".pcblib")):
            return {"ok": False, "reason": "path must not be an Altium document"}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        out = await get_bridge().send_command_async(
            "pcb.save_board_text", {"path": path, "format": format}, timeout=300.0
        )
        if isinstance(out, dict):
            out["size_bytes"] = os.path.getsize(path) if os.path.isfile(path) else 0
        return out

    @mcp.tool()
    async def pcb_hole_symbols(
        show: bool, symbol_size: float = 50, symbol_type: int = 0, layer_pair: int = 0
    ) -> dict[str, Any]:
        """Show or hide the drill symbols Altium draws on every hole.

        Args:
            show: True draws them, False removes them.
            symbol_size: Symbol size in mils (default 50).
            symbol_type: Altium's symbol style code (default 0).
            layer_pair: Which drill pair's holes (index, default 0).
        """
        return await get_bridge().send_command_async(
            "pcb.hole_symbols",
            {
                "show": "true" if show else "false",
                "symbol_size": str(symbol_size),
                "symbol_type": str(int(symbol_type)),
                "layer_pair": str(int(layer_pair)),
            },
        )

    @mcp.tool()
    async def pcb_file_info() -> dict[str, Any]:
        """The file format version the board was last saved in, and its id."""
        return await get_bridge().send_command_async("pcb.file_info", {})

    @mcp.tool()
    async def pcb_export_stackup_csv(output_path: str = "") -> dict[str, Any]:
        """Write the layer stackup to a conventional fab CSV report.

        Fetches the structured stackup (``pcb_get_layer_stackup``) and writes
        it as the board-house stackup table: one row per physical layer,
        copper and dielectric interleaved top-to-bottom, thickness in mil and
        mm, dielectric constant where it applies. Columns: index, layer, type,
        material, thickness_mil, thickness_mm, dielectric_constant.

        Args:
            output_path: Destination .csv file. Defaults to
                ``workspace/<board>_stackup.csv``.

        Returns:
            {"output_path", "rows", "layer_count", "total_thickness_mils"} or
            an error dict if the board / stackup could not be read.
        """
        from pathlib import Path

        from ...config import get_config
        from ...export.stackup_csv import format_stackup_csv, stackup_total_thickness_mils

        bridge = get_bridge()
        from ...bridge.stackup import layer_stackup

        stackup = await layer_stackup(bridge)
        if not isinstance(stackup, dict) or "layers" not in stackup:
            return {"success": False, "error": "could not read layer stackup (open a .PcbDoc)"}

        csv_text = format_stackup_csv(stackup)
        if output_path:
            out = Path(output_path)
        else:
            board = str(stackup.get("board_name") or "board").strip() or "board"
            safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in board)
            out = get_config().workspace_dir / f"{safe}_stackup.csv"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(csv_text, encoding="utf-8")

        # rows = data rows (exclude the header line).
        rows = max(0, csv_text.count("\n") - 1)
        return {
            "success": True,
            "output_path": str(out),
            "rows": rows,
            "layer_count": stackup.get("layer_count", len(stackup.get("layers") or [])),
            "total_thickness_mils": round(stackup_total_thickness_mils(stackup), 3),
        }

    @mcp.tool()
    async def pcb_embedded_data(
        # str, not Optional[str]: offered "string or null", Claude Code
        # parsed JSON-looking text into an object and the call was refused.
        # The None default still tells a missing text from an empty one.
        action: str,
        name: str = "",
        text: str = None,  # type: ignore[assignment]  # noqa: RUF013
    ) -> dict[str, Any]:
        """Keep named text records inside the board file, out of sight.

        Each record is an Altium embedded object on Mechanical1: it is saved
        with the PcbDoc, survives close and reopen, and is neither drawn nor
        selectable on the canvas, so a designer cannot move or delete it by
        accident. The data is plain text: encode JSON or anything else
        yourself; it comes back exactly as written. Not for secrets: anyone
        who opens the file can read it. Several records can share a name
        (another writer may have made one), so read, write and delete act
        on every record with that name, in board order.

        Args:
            action: ``list`` (every record: ``name``, ``length``, ``head`` =
                the first 200 characters, ``layer``), ``read`` (the full
                ``text`` of each record named ``name``), ``write`` (replace
                the text of every record named ``name``, or make one when
                there is none) or ``delete`` (remove every record named
                ``name``).
            name: The record's name, matched exactly (case and spaces
                count). Required for read, write and delete.
            text: The record's text, required for write. Sent unchanged.

        Returns:
            list: ``count`` and ``records``. read: ``found`` and ``records``
            with ``text``. write: ``created``, ``updated``, ``length`` and
            ``exact`` (the text read back equals the text sent). delete:
            ``deleted``. The board is marked modified after a write or a
            delete; save it to keep the change.

        Name and text are Latin-1 (U+0000 to U+00FF): an embedded record
        holds 8-bit text, so other characters are refused here rather than
        stored changed. Encode them first, for example as JSON with
        ``ensure_ascii=True``.
        """
        act = action.strip().lower() if isinstance(action, str) else ""
        if act not in ("list", "read", "write", "delete"):
            return {"ok": False, "reason": "action is list, read, write or delete"}
        if act != "list" and (not isinstance(name, str) or not name.strip()):
            return {"ok": False, "reason": f"name is required for {act}"}
        if act == "write" and not isinstance(text, str):
            return {"ok": False, "reason": "text is required for write"}
        for label, value in (
            ("name", name if act != "list" else ""),
            ("text", text if act == "write" else ""),
        ):
            wide = [c for c in value if ord(c) > 0xFF]
            if wide:
                return {
                    "ok": False,
                    "reason": (
                        f"{label} holds {len(wide)} character(s) beyond Latin-1 "
                        f"(first {wide[0]!r}, U+{ord(wide[0]):04X}); an embedded "
                        f"record holds 8-bit text and would store them changed. Encode them first, e.g. JSON "
                        f"with ensure_ascii=True"
                    ),
                }
        ask: dict[str, str] = {"action": act}
        if act != "list":
            ask["name"] = name
        if act == "write":
            ask["text"] = text
        return await get_bridge().send_command_async("pcb.embedded_data", ask)

    @mcp.tool()
    async def pcb_special_strings(
        action: str = "list",
        names: str = "",
    ) -> dict[str, Any]:
        """List Altium's special strings on the active board, or resolve some.

        A special string is a text such as ``.Layer_Count`` that Altium
        draws as a value (``8``). Read only: nothing is left on the board.

        Args:
            action: ``list`` (default): every special string name Altium
                offers on a board, plus the names that belong to this board
                (for example ``.Total_Thickness(Board Layer Stack)``).
                ``resolve``: the value of each text in ``names``.
            names: For resolve, a ``|`` separated list of up to 200 texts,
                each a name (``.Layer_Count|.Total_Thickness|.Via_Count``)
                or mixed text (``Rev .Layer_Count/.Via_Count``).

        Each text is resolved the only way found to work from a script:
        placed as a temporary free text on the top overlay at the board
        origin, its converted string read, and removed again in the same
        call (one edit). Altium may still mark the board modified and keep
        an undo step that changes nothing.

        Only strings that a free text on a board can show resolve. Part
        strings (``.Designator``, ``.Comment``, a part parameter such as
        ``.Tolerance``) resolve only on a part's own text, and project
        parameters (``.Designer``) only on a board inside a project; on a
        free text they come back unresolved. Layer strings answer for the
        top overlay, where the text sits.

        Returns:
            list: ``count``, ``capped`` (the walk stopped at 2000),
            ``names`` and ``board_names``. resolve: ``count``, ``placed``,
            ``removed`` and ``strings``: per text ``name``, ``value`` (as
            Altium draws it), ``resolved`` (value present and different
            from the name) and ``underlying`` (the text as written, read
            back).
        """
        act = action.strip().lower() if isinstance(action, str) else ""
        if act not in ("list", "resolve"):
            return {"ok": False, "reason": "action is list or resolve"}
        if act == "list":
            return await get_bridge().send_command_async("pcb.special_strings", {"action": "list"})
        items = [n for n in names.split("|") if n.strip()] if isinstance(names, str) else []
        if not items:
            return {
                "ok": False,
                "reason": (
                    "names is required for resolve: a '|' list such as .Layer_Count|.Via_Count"
                ),
            }
        if len(items) > 200:
            return {"ok": False, "reason": f"at most 200 names in one call, got {len(items)}"}
        return await get_bridge().send_command_async(
            "pcb.special_strings", {"action": "resolve", "names": "|".join(items)}
        )

    @mcp.tool()
    async def pcb_get_board_statistics() -> dict[str, Any]:
        """Get comprehensive statistics for the active PCB board.

        Returns counts of all object types, total trace length, board
        dimensions, and layer count. Useful for design reviews and
        progress tracking.

        Returns:
            Dictionary with track_count, via_count, pad_count,
            component_count, fill_count, text_count, polygon_count,
            unrouted_connections, total_trace_length_mils,
            board_width_mils, board_height_mils, board_area_sq_mils,
            layer_count, and board_name. ``unrouted_connections``
            counts stored ratsnest lines, which can be out of date;
            pcb_get_unrouted_nets re-derives them first.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_board_statistics", {})
        return result

    @mcp.tool()
    async def pcb_export_coordinates() -> dict[str, Any]:
        """Export component placement coordinates formatted for pick-and-place (like `pcb_get_components`, but the pick-and-place shape: adds side, omits bbox detail).

        Returns designator, footprint, comment, position (x, y),
        rotation, layer, and side (Top/Bottom) for every component.
        Useful for manufacturing pick-and-place machine programming.

        Returns:
            Dictionary with "placements" array (each with designator,
            footprint, comment, x, y, rotation, layer, side) and "count"
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.export_coordinates", {})
        return result
