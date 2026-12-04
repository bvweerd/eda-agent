# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Project outputs: exports, OutJobs and fabrication packages.

Part of the project tools; see the package docstring.
"""

from __future__ import annotations

import re
from typing import Any

from ...bridge import get_bridge
from ...export.variant_bom import apply_variant, find_variant
from ...units import MM_PER_MIL
from ..datasheet_hints import tag_response
from . import _netlist_nodes, _step_option_params


def register(mcp):
    """Register these 18 project tools."""

    @mcp.tool()
    async def proj_export_netlist(
        output_path: str | None = None,
        net_format: str = "pads",
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Write the compiled connectivity to a flat netlist file.

        "pads" (PADS-PCB ASCII) or "tabular" (component,pin,pin_name,net
        CSV). Single-pin and unnamed nets are included.

        Args:
            output_path: Destination file. Defaults to
                workspace/netlist.<ext> if omitted.
            net_format: "pads" (default) or "tabular".
            project_path: Optional project path; uses active if omitted.

        Returns:
            Dictionary with output_path, net_format, net_count, node_count.
        """
        from pathlib import Path

        from ...config import get_config

        fmt = (net_format or "pads").strip().lower()
        if fmt not in ("pads", "tabular"):
            return {
                "success": False,
                "error": f"unknown net_format '{net_format}' (use 'pads' or 'tabular')",
            }

        bridge = get_bridge()
        params: dict[str, Any] = {"limit": "100000"}
        if project_path:
            params["project_path"] = project_path
        data = await bridge.send_command_async("project.get_nets", params)
        pins = data.get("pins", []) if isinstance(data, dict) else []

        nodes, dropped = _netlist_nodes(pins)

        by_net: dict[str, list[tuple[str, str, str, str]]] = {}
        for n in nodes:
            by_net.setdefault(n[3], []).append(n)

        if fmt == "pads":
            lines = ["*PADS-PCB*", "*NET*"]
            for net in sorted(by_net):
                lines.append(f"*SIGNAL* {net}")
                row = "".join(f"{c}.{p} " for c, p, _pn, _net in sorted(by_net[net])).rstrip()
                lines.append(row)
            lines.append("*END*")
            text = "\r\n".join(lines) + "\r\n"
            default_name = "netlist.net"
        else:
            lines = ["component,pin,pin_name,net"]
            for comp, pin, pin_name, net in sorted(nodes):
                lines.append(f"{comp},{pin},{pin_name},{net}")
            text = "\n".join(lines) + "\n"
            default_name = "netlist.csv"

        if output_path:
            out = Path(output_path)
        else:
            out = get_config().workspace_dir / default_name
        out.parent.mkdir(parents=True, exist_ok=True)
        # newline="" writes the line ends as built: text mode on Windows
        # turned the PADS CRLF into CR CR LF.
        out.write_text(text, encoding="utf-8", newline="")

        return {
            "success": True,
            "output_path": str(out),
            "net_format": fmt,
            "net_count": len(by_net),
            "node_count": len(nodes),
            "no_net_rows_dropped": dropped,
        }

    @mcp.tool()
    async def proj_export_jlc_assembly(
        output_dir: str,
        lcsc_parameter: str = "",
        name: str = "",
        not_placed: list[str] | None = None,
        board_path: str = "",
    ) -> dict[str, Any]:
        """Write the BOM and pick-and-place (CPL) files JLCPCB assembly takes.

        BOM: Comment, Designator, Footprint, LCSC Part #, one row per part
        kind. CPL: Designator, Mid X, Mid Y (mm, from the board origin, as
        Altium's own pick-and-place and the Gerbers), Layer (Top/Bottom),
        Rotation (degrees, as Altium shows it). Read from the board and the
        compiled project, so nothing is copied by hand.

        Mid X/Y is each part's ORIGIN: right for a footprint whose origin
        is its centre (every footprint lib_create_footprint_from_package
        makes); a part with its origin elsewhere is placed off by that much.
        Rotations follow Altium; JLC's preview shows each part on its pads,
        so check polarised and bottom-side parts there before ordering.

        Args:
            output_dir: folder for the two files (made when missing).
            lcsc_parameter: the parameter holding the LCSC number. Empty
                tries "LCSC Part #", "LCSC Part Number", "LCSC", "LCSC Part",
                "JLCPCB Part #".
            name: file name stem; default the board's name.
            not_placed: designators meant to be left off the assembly
                (fitted by hand, not fitted). Any other part without an
                LCSC number refuses the export.
            board_path: the .PcbDoc to export. Empty uses the only open
                board; with several open the export is refused until one
                is named.

        Returns:
            ``bom_path``, ``cpl_path``, ``parts``, ``bom_rows``,
            ``without_lcsc`` (designators with no LCSC number) and
            ``origin_mils``.
        """
        import csv
        import os
        from collections import OrderedDict

        bridge = get_bridge()
        board_doc, problem = await _the_board(bridge, board_path)
        if problem:
            return {"ok": False, "reason": problem}
        coords = await bridge.send_command_async("pcb.export_coordinates", {})
        comps = [
            c
            for c in (coords or {}).get("placements", [])
            if isinstance(c, dict) and c.get("designator")
        ]
        if not comps:
            return {"ok": False, "reason": "no components were read from the board"}
        board = await bridge.send_command_async("project.get_board_info", {})
        ox = float((board or {}).get("origin_x", 0) or 0)
        oy = float((board or {}).get("origin_y", 0) or 0)
        info = await bridge.send_command_async(
            "project.get_component_info_batch",
            {
                "designators": "~~".join(str(c["designator"]) for c in comps),
                "with_pin_nets": "false",
            },
            timeout=120.0,
        )
        params_of: dict[str, dict] = {}
        for c in (info or {}).get("components", []) if isinstance(info, dict) else []:
            if isinstance(c, dict) and isinstance(c.get("parameters"), dict):
                params_of[str(c.get("designator"))] = c["parameters"]
        keys = (
            [lcsc_parameter]
            if lcsc_parameter
            else ["LCSC Part #", "LCSC Part Number", "LCSC", "LCSC Part", "JLCPCB Part #"]
        )

        def lcsc(ref: str) -> str:
            got = {k.lower(): v for k, v in params_of.get(ref, {}).items()}
            for k in keys:
                v = str(got.get(k.lower(), "") or "").strip()
                if v and v != "*":
                    return v
            return ""

        groups: OrderedDict[tuple, list[str]] = OrderedDict()
        missing = []
        for c in comps:
            ref = str(c["designator"])
            part = lcsc(ref)
            if not part:
                missing.append(ref)
            key = (str(c.get("comment", "")), str(c.get("footprint", "")), part)
            groups.setdefault(key, []).append(ref)

        from ...preferences import check_on, check_skipped, if_the_user_insists

        checking = check_on("fab_export")
        left_off = {str(d).strip().upper() for d in (not_placed or []) if str(d).strip()}
        unexplained = [r for r in missing if r.upper() not in left_off]
        if checking and unexplained:
            return {
                "ok": False,
                "check": "fab_export",
                "if_the_user_insists": if_the_user_insists("fab_export"),
                "without_lcsc": unexplained,
                "reason": (
                    f"{len(unexplained)} part(s) have no LCSC number in "
                    f"{' / '.join(keys)}: {', '.join(unexplained[:30])}. JLC "
                    "would leave them unplaced without saying so. Add the "
                    "number, or name the parts meant to be left off (fitted "
                    "by hand, not fitted) in not_placed. Nothing was written."
                ),
            }

        stem = (
            name or os.path.splitext(str((coords or {}).get("board_name") or "board"))[0] or "board"
        )
        os.makedirs(output_dir, exist_ok=True)
        bom_path = os.path.join(output_dir, f"{stem}_BOM_JLCPCB.csv")
        cpl_path = os.path.join(output_dir, f"{stem}_CPL_JLCPCB.csv")
        with open(bom_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Comment", "Designator", "Footprint", "LCSC Part #"])
            for (comment, fp, part), refs in groups.items():
                w.writerow([comment, ",".join(refs), fp, part])
        with open(cpl_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
            for c in comps:
                x = (float(c.get("x", 0)) - ox) * MM_PER_MIL
                y = (float(c.get("y", 0)) - oy) * MM_PER_MIL
                side = "Bottom" if str(c.get("side", "")).lower().startswith("b") else "Top"
                w.writerow(
                    [
                        c["designator"],
                        f"{x:.4f}mm",
                        f"{y:.4f}mm",
                        side,
                        f"{float(c.get('rotation', 0)) % 360:g}",
                    ]
                )
        out = {
            "ok": True,
            "board": board_doc,
            "bom_path": bom_path,
            "cpl_path": cpl_path,
            "parts": len(comps),
            "bom_rows": len(groups),
            "without_lcsc": missing,
            "origin_mils": [ox, oy],
        }
        if not checking:
            out["unchecked"] = check_skipped("fab_export")
        elif left_off:
            out["not_placed"] = sorted(left_off)
        if missing:
            out["note"] = (
                f"{len(missing)} parts have no LCSC number in "
                f"{' / '.join(keys)}; JLC leaves them unplaced"
            )
        return out

    @mcp.tool()
    async def proj_get_bom(
        project_path: str | None = None,
        limit: int = 1000,
        variant: str | None = None,
    ) -> dict[str, Any]:
        """Export a full BOM from the compiled project.

        DATASHEET DISCIPLINE: library metadata is NOT authoritative; read
        a part's datasheet before drawing conclusions about it
        (``_datasheet_guidance`` has search queries).

        Every component with designator, comment, footprint, library
        reference and pin nets.

        With ``variant``, the BOM is the one that variant builds: its
        not-fitted parts leave ``components`` (listed in ``not_fitted``),
        an alternate part takes the alternate's library reference and
        footprint (``alternate`` holds its library link), and varied
        parameter values replace the base ones (``varied_parameters``;
        a varied Comment becomes ``comment``). An alternate keeps the base
        comment unless the variant varies it.

        Args:
            project_path: Optional project path. If None, uses active project.
            limit: Max components to return (default 1000).
            variant: A variant's name or description. Leave empty for the
                base design.

        Returns:
            Dictionary with "components" array and "count", "limit",
            "limit_hit" (true when the list stopped at ``limit`` with
            components left over), "skipped_nil", plus
            `_datasheet_guidance` + `_datasheet_parts`. With ``variant``
            also ``variant``, ``not_fitted``, ``alternates``, ``varied``
            and ``entries_not_in_bom``; each component carries
            ``variation`` (none, fitted or alternate).
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"limit": str(limit)}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async("project.get_bom", params)
        if (
            variant
            and variant.strip()
            and isinstance(result, dict)
            and isinstance(result.get("components"), list)
        ):
            vparams: dict[str, Any] = {}
            if project_path:
                vparams["project_path"] = project_path
            listing = await bridge.send_command_async(
                "project.get_variants", vparams, timeout=120.0
            )
            variants = (listing or {}).get("variants") if isinstance(listing, dict) else None
            if not isinstance(variants, list):
                return {
                    "ok": False,
                    "reason": "the project's variants could not be read",
                    "variants_reply": listing,
                }
            chosen = find_variant(variants, variant)
            if chosen is None:
                return {
                    "ok": False,
                    "reason": f"no variant named {variant!r}",
                    "variants": [v.get("name") for v in variants],
                }
            result = {**result, **apply_variant(result["components"], chosen)}
        return tag_response(result, bom=result, context="proj_get_bom")

    @mcp.tool()
    async def proj_export_pdf(output_path: str) -> dict[str, Any]:
        """Open Altium's PRINT dialog for the active document, for a PDF.

        NOT UNATTENDED. This opens the print preview / print setup dialog
        with the user's real printer selected and a live Print button,
        and blocks the bridge until a person finishes or cancels it; a
        wrong press prints paper. ``written`` says whether the PDF exists
        afterwards. For a PDF with nobody at the machine, run an OutJob
        container whose medium is PDF (proj_list_outjob_containers, then
        proj_run_outjob).

        Args:
            output_path: Full path for the output PDF file

        Returns:
            Dictionary confirming export
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("project.export_pdf", {"output_path": output_path})
        return result

    @mcp.tool()
    async def proj_run_output(
        output_type: str,
        output_path: str = "",
    ) -> dict[str, Any]:
        """Generate manufacturing output files from the active PCB.

        Note: These may open Altium's export dialogs for configuration.

        Args:
            output_type: Type of output, "gerber", "drill", "pick_place", "ipc_netlist"
            output_path: Optional output directory/file path

        Returns:
            Dictionary confirming generation
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"output_type": output_type}
        if output_path:
            params["output_path"] = output_path
        result = await bridge.send_command_async("project.generate_output", params, timeout=120.0)
        return result

    # ------------------------------------------------------------------
    # Output generation tools
    # ------------------------------------------------------------------

    @mcp.tool()
    async def proj_export_step(
        output_path: str, board_path: str = "", overwrite: bool = False, options: dict | None = None
    ) -> dict[str, Any]:
        """Export a board to a STEP 3D model with Altium's own exporter.

        First with no dialog, on the options last used in File > Export >
        STEP 3D (``route: "exporter"``). If that writes nothing, through
        File > Export > STEP 3D, answering its three dialogs (``route:
        "dialogs"``, with ``exporter_reason``); any other dialog stops it.
        ``generated`` is true only when a new file is at output_path.

        Args:
            output_path: Full path for the .step file.
            board_path: Focus this .PcbDoc first; it must then be the
                board in front, since the export acts on the front view.
                Omit it to export the board already in front.
            overwrite: Replace an existing file. Off by default, so an
                earlier export is never lost by accident.
            options: Exporter settings to apply first, by the names
                ``proj_step_export_options`` reads (``folded``,
                ``fold_rate``, ``copper_option``, ``holes_option`` ...).
                Altium keeps them for later exports, as the dialog does.
                Applied on the exporter route only.

        Returns:
            ``generated``, ``output_path``, ``size_bytes``, the board that
            was exported (``front_document``) and every dialog answered.
        """
        import asyncio
        import os
        import time as _time

        from ...atomicfile import replace_with_retry
        from ...bridge.exceptions import AltiumError
        from ...ui import windows
        from ..uiauto import _altium_pid

        if not output_path or not os.path.isabs(output_path):
            return {"ok": False, "reason": "output_path must be a full path"}
        existed = os.path.exists(output_path)
        if existed and not overwrite:
            return {
                "ok": False,
                "output_path": output_path,
                "reason": ("a file is already there. Pass overwrite=True to replace it"),
            }
        pid, problem = _altium_pid()
        if problem is not None:
            return problem
        # Altium's exporter cannot write into a folder that is not there,
        # and says so in an "Information" box, as it says "Done!".
        try:
            os.makedirs(os.path.dirname(output_path), exist_ok=True)
        except OSError as e:
            return {
                "ok": False,
                "output_path": output_path,
                "reason": f"the output folder could not be made: {e}",
            }

        bridge = get_bridge()
        if board_path:
            await bridge.send_command_async("pcb.focus_board", {"board_path": board_path})
        front = await bridge.send_command_async(
            "application.get_active_document", {"front": "true"}
        )
        front_path = (front or {}).get("file_path") or ""
        if board_path and (
            os.path.normcase(os.path.normpath(front_path))
            != os.path.normcase(os.path.normpath(board_path))
        ):
            return {
                "ok": False,
                "front_document": front_path,
                "reason": (
                    f"{board_path} is not the board in front, so the export "
                    "would write another board. Nothing was exported"
                ),
            }
        if not front_path.lower().endswith(".pcbdoc"):
            return {
                "ok": False,
                "front_document": front_path,
                "reason": "the document in front is not a board",
            }
        # An existing file is moved aside rather than overwritten through
        # Altium: its "Confirm Save As" sat on top of the Save dialog and
        # the export never ran. It comes back if no new file is written.
        aside = ""
        if existed:
            aside = output_path + ".previous"
            try:
                replace_with_retry(output_path, aside)
            except OSError as e:
                return {
                    "ok": False,
                    "output_path": output_path,
                    "reason": (f"the existing file could not be moved aside: {e}"),
                }
        started = _time.time()

        # Altium's exporter object first: no dialog to answer. The dialog
        # route below stays for a build where it writes nothing.
        api: dict[str, Any] = {}
        try:
            api = (
                await bridge.send_command_async(
                    "project.export_step_api",
                    {"output_path": output_path, **_step_option_params(options)},
                    timeout=600.0,
                )
                or {}
            )
        except AltiumError as e:
            api = {"generated": False, "reason": str(e)}
        if api.get("generated") and os.path.exists(output_path):
            if aside:
                try:
                    os.remove(aside)
                except OSError:
                    pass
            return {
                "ok": True,
                "generated": True,
                "output_path": output_path,
                "size_bytes": os.path.getsize(output_path),
                "front_document": front_path,
                "route": "exporter",
                "dialogs_answered": [],
            }
        api_reason = api.get("reason") or "no new file"

        # The handler blocks in RunProcess until the dialogs are answered,
        # and the bridge gives up on a call as soon as a modal shows, so
        # the call's end says nothing about the export's. The export ends
        # with Altium's "Done!", which is answered too: left open, it
        # blocked the next call.
        call = asyncio.ensure_future(
            bridge.send_command_async(
                "project.export_step", {"output_path": output_path}, timeout=600.0
            )
        )

        def settled() -> bool:
            """A new file whose size has stopped changing."""
            if not os.path.exists(output_path) or os.path.getmtime(output_path) < started - 1:
                return False
            size = os.path.getsize(output_path)
            _time.sleep(1.0)
            return size > 0 and size == os.path.getsize(output_path)

        def answer() -> dict:
            steps = {"export file": "Save", "export options": "OK", "information": "OK"}
            answered: list[str] = []
            deadline = _time.monotonic() + 600.0
            quiet_since = None
            while _time.monotonic() < deadline:
                shown = windows.dialogs(pid)
                for dialog in shown:
                    title = (dialog.title or "").strip().lower()
                    caption = steps.get(title)
                    if caption is None:
                        return {
                            "ok": False,
                            "answered": answered,
                            "reason": (
                                f"an unexpected dialog "
                                f"{dialog.title!r} is open; "
                                "nothing was pressed in it"
                            ),
                        }
                    button = dialog.find_button(caption)
                    if button is None:
                        continue
                    windows.click(button)
                    windows.wait_for_close(dialog.hwnd, timeout=5.0)
                    answered.append(dialog.title)
                    if title == "information":
                        return {"ok": True, "answered": answered}
                    break
                # Nothing on screen once the options are answered is the
                # export running. It is done at "Done!", or, should that
                # never come, once a new file has stopped growing and the
                # screen has stayed empty for a few seconds.
                if shown:
                    quiet_since = None
                elif "Export Options" in answered:
                    quiet_since = quiet_since or _time.monotonic()
                    if _time.monotonic() - quiet_since > 5.0 and settled():
                        return {"ok": True, "answered": answered}
                _time.sleep(0.25)
            return {
                "ok": False,
                "answered": answered,
                "reason": "the export did not finish in ten minutes",
            }

        def late_done(wait_s: float = 30.0) -> list:
            """Answer a "Done!" that comes after the file has settled.

            On a large board it came seconds after the export had been
            judged finished, and blocked the next call (a demo run's BOM
            and pick-and-place both failed on it)."""
            deadline = _time.monotonic() + wait_s
            while _time.monotonic() < deadline:
                for dialog in windows.dialogs(pid):
                    if (dialog.title or "").strip().lower() != "information":
                        return []
                    button = dialog.find_button("OK")
                    if button is not None:
                        windows.click(button)
                        windows.wait_for_close(dialog.hwnd, timeout=5.0)
                        return [dialog.title]
                _time.sleep(0.25)
            return []

        driven = await asyncio.get_running_loop().run_in_executor(None, answer)
        if driven.get("ok") and "Information" not in driven.get("answered", []):
            late = await asyncio.get_running_loop().run_in_executor(None, late_done)
            driven["answered"] = driven.get("answered", []) + late
        try:
            await asyncio.wait_for(call, timeout=30.0)
        except (TimeoutError, AltiumError):
            pass

        # The file can land a few seconds after the last dialog closes.
        written = False
        for _ in range(30):
            written = await asyncio.get_running_loop().run_in_executor(None, settled)
            if written:
                break
            await asyncio.sleep(0.5)

        if aside:
            try:
                if written:
                    os.remove(aside)
                else:
                    replace_with_retry(aside, output_path)
            except OSError:
                pass
        result: dict[str, Any] = {
            "ok": bool(written and driven.get("ok")),
            "generated": bool(written),
            "output_path": output_path,
            "front_document": front_path,
            "route": "dialogs",
            "exporter_reason": api_reason,
            "dialogs_answered": driven.get("answered", []),
        }
        if written:
            result["size_bytes"] = os.path.getsize(output_path)
        if aside and not written:
            result["previous_file_kept"] = os.path.exists(output_path)
        if not driven.get("ok"):
            result["reason"] = driven.get("reason")
        elif not written:
            result["reason"] = "the dialogs were answered and no new file is there"
        return result

    @mcp.tool()
    async def proj_create_outjob(
        project_path: str,
        source_outjob: str = "",
        outjob_name: str = "",
        output_dir: str = "",
        use_fallback: bool = False,
    ) -> dict[str, Any]:
        """Give a project an OutJob by copying one in the user's own style.

        It invents no outputs: it copies an existing OutJob (the user's
        own, or one Altium ships), points each output at this project's
        documents, writes every container to ``output_dir``, and adds the
        copy to the project. Altium saves the project's file itself, so
        when Altium does not save, the project gets none. Run it afterwards
        with proj_run_outjob or proj_generate_fab_package.

        ASK THE USER FIRST. With no ``source_outjob`` nothing is written:
        the reply lists the OutJobs found in open projects. Ask the user
        which one to copy, or how they prefer their outputs (Gerber
        format and units, drill files, pick-and-place, BOM, folders) and
        pick the closest. Altium's own templates are a fallback, used
        only with ``use_fallback`` once the user has agreed. While the
        dashboard's Saving switch is off it is refused and writes nothing.

        Args:
            project_path: The target .PrjPcb.
            source_outjob: The .OutJob to copy.
            outjob_name: File name for the copy; defaults to the source's.
            output_dir: Absolute folder for the outputs; defaults to
                "Project Outputs for <project>" beside the project.
            use_fallback: With no source, copy Altium's shipped
                Fabrication template. Only once the user has agreed.

        Returns:
            ``outjob_path``, the ``outputs`` it holds, which documents
            were ``retargeted`` and which were left ``unmapped``, and the
            containers Altium reads back from it.
        """
        import glob
        import os

        from ... import outjob
        from ...config import get_config
        from ...saving import refused, saving_off

        bridge = get_bridge()
        if not source_outjob and use_fallback:
            # Altium installs its OutputJobs templates under the shared
            # Public profile, which Windows names in PUBLIC.
            public = os.environ.get("PUBLIC", "")
            shipped = (
                sorted(
                    glob.glob(
                        os.path.join(
                            public, "Documents", "Altium", "*", "OutputJobs", "Fabrication.OutJob"
                        )
                    )
                )
                if public
                else []
            )
            if not shipped:
                return {
                    "ok": False,
                    "reason": ("Altium's shipped OutputJobs templates were not found"),
                }
            source_outjob = shipped[-1]
        if not source_outjob:
            open_docs = await bridge.send_command_async("application.get_open_documents")
            docs = open_docs.get("result", open_docs) if isinstance(open_docs, dict) else open_docs
            found = sorted(
                {
                    d.get("file_path", "")
                    for d in docs or []
                    if str(d.get("file_path", "")).lower().endswith(".outjob")
                }
            )
            return {
                "ok": False,
                "needs_input": True,
                "candidates": found,
                "reason": (
                    "nothing was written. Ask the user which OutJob to "
                    "copy (one of the candidates, or a path), or how "
                    "they prefer their outputs, then call again with "
                    "source_outjob. use_fallback=True copies Altium's "
                    "shipped Fabrication template, only once the user "
                    "has agreed to it."
                ),
            }

        if saving_off():
            return refused("A new OutJob is a file written into the project's folder.")
        if not os.path.isfile(source_outjob):
            return {"ok": False, "reason": f"{source_outjob} is not a file"}
        if not project_path.lower().endswith(".prjpcb"):
            return {"ok": False, "reason": "project_path must be a .PrjPcb"}
        project_dir = os.path.dirname(project_path)
        stem = os.path.splitext(os.path.basename(project_path))[0]
        target = os.path.join(project_dir, outjob_name or os.path.basename(source_outjob))
        if not target.lower().endswith(".outjob"):
            target += ".OutJob"
        if os.path.exists(target):
            return {
                "ok": False,
                "outjob_path": target,
                "reason": (
                    "a file of that name is already there and is never "
                    "overwritten; pass another outjob_name"
                ),
            }
        output_dir = output_dir or os.path.join(project_dir, f"Project Outputs for {stem}")

        listing = await bridge.send_command_async(
            "project.get_documents", {"project_path": project_path}
        )
        members = listing.get("result", listing) if isinstance(listing, dict) else listing
        documents = [d.get("file_path", "") for d in members or [] if d.get("file_path")]
        if not documents:
            return {
                "ok": False,
                "reason": ("Altium lists no documents in that project; open it first"),
            }

        # The board's own copper layers, planes included, for the Gerber
        # layer set: Altium's shipped template plots four signal layers and
        # no plane, and a demo board's planes were left out of its Gerbers.
        codes: list[int] = []
        boards = {os.path.basename(d).lower() for d in documents if d.lower().endswith(".pcbdoc")}
        if boards:
            # With no board in front the read is refused: the layer set then
            # stays the template's own and the reply says so.
            try:
                stack = await bridge.send_command_async("pcb.get_layer_stackup", {})
            except Exception:  # noqa: BLE001 - no stack: the outjob uses defaults
                stack = None
            # Only the project's own board: the stack read is the focused one.
            if isinstance(stack, dict) and str(stack.get("board_name", "")).lower() in boards:
                codes = outjob.copper_layer_codes(
                    int(layer.get("layer_id") or 0) for layer in stack.get("layers") or []
                )

        with open(source_outjob, "rb") as fh:
            data, report = outjob.clone(
                fh.read(), project_path, documents, output_dir, copper_codes=codes
            )
        if not codes:
            report["copper_layers_note"] = (
                "the board's layer stack could not be read, so the Gerber "
                "layer set is the template's own: check it plots every "
                "copper and plane layer"
            )
        # Altium writes the project's file. The clone is staged in the bridge
        # workspace and Altium saves it as the target, so no OutJob lands in
        # the project unless Altium itself saved it.
        staging = os.path.join(get_config().workspace_dir, "outjob_staging")
        os.makedirs(staging, exist_ok=True)
        staged = os.path.join(staging, os.path.basename(target))
        with open(staged, "wb") as fh:
            fh.write(data)
        why = ""
        saved: Any = None
        try:
            saved = await bridge.send_command_async(
                "application.save_document_copy",
                {"file_path": staged, "copy_path": target, "kind": "OUTPUTJOB"},
                timeout=120.0,
            )
        except Exception as exc:  # noqa: BLE001 - the error goes into the result
            why = str(exc) or type(exc).__name__
        finally:
            try:
                os.remove(staged)
            except OSError:
                pass
        if not (isinstance(saved, dict) and saved.get("written") and os.path.isfile(target)):
            if not why and isinstance(saved, dict):
                why = str(saved.get("error") or saved.get("message") or "")
            return {
                "ok": False,
                "outjob_path": target,
                "source_outjob": source_outjob,
                "reason": (
                    "Altium did not save the OutJob, so the project "
                    "was not given one" + (f": {why}" if why else "")
                ),
            }

        added = await bridge.send_command_async(
            "project.add_document", {"document_path": target, "project_path": project_path}
        )
        read_back = await bridge.send_command_async(
            "project.get_outjob_containers", {"outjob_path": target}, timeout=30.0
        )
        return {
            "ok": bool((read_back or {}).get("containers")),
            "outjob_path": target,
            "source_outjob": source_outjob,
            "output_dir": output_dir,
            "outputs": outjob.outputs(data),
            **report,
            "added_to_project": added,
            "containers_read_by_altium": (read_back or {}).get("containers"),
        }

    @mcp.tool()
    async def proj_export_dxf(output_path: str = "") -> dict[str, Any]:
        """Export the active PCB to DXF (AutoCAD) format.

        Requires an active PCB document. If output_path is omitted,
        Altium may show a file-save dialog.

        Args:
            output_path: Full path for the output .dxf file (optional)

        Returns:
            Dictionary confirming the export
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if output_path:
            params["output_path"] = output_path
        result = await bridge.send_command_async("project.export_dxf", params, timeout=120.0)
        return result

    @mcp.tool()
    async def proj_export_image(
        output_path: str,
        format: str = "pdf",
        width: int = 1920,
        height: int = 1080,
        document_path: str = "",
        project_path: str = "",
        dpi: int = 150,
        page: int = 1,
    ) -> dict[str, Any]:
        """Export a schematic sheet or a board to PDF, PNG, JPG or BMP.

        WITH ``document_path``: that .SchDoc or .PcbDoc is printed by
        Altium whatever is in front, loaded or not, with no dialog. A
        temporary one-output OutJob in the bridge's workspace is added to
        the document's project, its PDF container is run, and it is taken
        out again; the project's file and folder are not written, and the
        document in front is put back. Altium may still show the project
        as modified. A board gives two pages, top and bottom mirrored;
        png / jpg / bmp are ``page`` of that PDF at ``dpi``. The project
        must be open; a free document has no route here.

        WITHOUT it: the FOCUSED document, PDF only, through Altium's
        Print, which on some builds opens the print preview and waits.
        An old file at ``output_path`` is deleted first.

        Args:
            output_path: Full path of the file to write; its folder must
                exist. An old file there is replaced.
            format: "pdf" (default), "png", "jpg" or "bmp".
            width, height: Unused.
            document_path: Full path of the .SchDoc / .PcbDoc to print.
            project_path: Its open .PrjPcb, when more than one open
                project lists the document.
            dpi: Picture resolution, 20 to 1200.
            page: The PDF page to draw, from 1.

        Returns:
            With ``document_path``: ``success``, ``output_path``,
            ``format``, ``kind``, ``project_path``, ``pages``,
            ``file_size_bytes``, ``width_px`` / ``height_px`` for a
            picture, ``outjob_removed``, ``restored_front``; ``error`` and
            ``details`` when nothing was written, with ``outjob_left``
            when the temporary OutJob could not be taken out. Without:
            the path, ``file_exists`` and ``file_size_bytes``.
        """
        import os

        if document_path:
            return await _export_document(
                output_path, format, document_path, project_path, dpi, page
            )
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "project.export_image",
            {
                "output_path": output_path,
                "format": format,
                "width": str(width),
                "height": str(height),
            },
            timeout=120.0,
        )
        if isinstance(result, dict) and result.get("success"):
            exists = os.path.exists(output_path)
            result["file_exists"] = exists
            if exists:
                try:
                    result["file_size_bytes"] = os.path.getsize(output_path)
                except OSError:
                    pass
                # A file that is there is not yet a PDF: an empty or cut
                # off print job leaves one too (issue #94 asks that the
                # output decode). Every PDF starts with %PDF-.
                head = b""
                try:
                    with open(output_path, "rb") as fh:
                        head = fh.read(5)
                except OSError:
                    pass
                if str(format).lower() == "pdf" and head != b"%PDF-":
                    result["success"] = False
                    result["error"] = "EXPORT_FILE_INVALID"
                    result["details"] = (
                        f"{output_path} exists but is not a PDF (it starts "
                        f"with {head!r}). The print did not complete."
                    )
            else:
                # Pascal claimed success but file is missing - downgrade
                # to an explicit error so callers don't trust a phantom
                # success.
                result["success"] = False
                result["error"] = "EXPORT_FILE_MISSING"
                result["details"] = (
                    f"Pascal reported success but {output_path} does not "
                    f"exist on disk. The synthetic-OutJob silent path may "
                    f"not be supported on this Altium build."
                )
        return result

    def _same_file(a, b) -> bool:
        import os

        if not a or not b:
            return False
        return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(
            os.path.normpath(str(b))
        )

    async def _projects_holding(bridge, document_path) -> list[str]:
        """The open projects that list ``document_path``, as Altium answers."""
        reply = await bridge.send_command_async("project.get_open_projects", {})
        rows = reply.get("projects", []) if isinstance(reply, dict) else []
        found = []
        for row in rows:
            path = str((row or {}).get("project_path") or "")
            if not path:
                continue
            try:
                listing = await bridge.send_command_async(
                    "project.get_documents", {"project_path": path}
                )
            except Exception:  # noqa: BLE001 - an unreadable project holds nothing known
                continue
            members = listing.get("result", listing) if isinstance(listing, dict) else listing
            if isinstance(members, dict):
                members = members.get("documents") or []
            if any(
                _same_file((d or {}).get("file_path"), document_path)
                for d in members or []
                if isinstance(d, dict)
            ):
                found.append(path)
        return found

    async def _export_document(output_path, format, document_path, project_path, dpi, page):
        """proj_export_image with document_path: one named document printed
        through a temporary one-output OutJob.

        The OutJob has to be a document of the printed document's project,
        so it is added for the run and taken out again, both in memory
        only: the project is not saved at either step, and the OutJob's
        file stays in the bridge's workspace. The document in front is put
        back, also when the run fails."""
        import os
        import shutil
        import uuid

        from ...config import get_config
        from ...export import document_print as dp

        fmt = dp.format_of(format)
        base = {
            "success": False,
            "document": document_path,
            "format": fmt or str(format),
            "output_path": output_path,
        }
        if fmt is None:
            return {
                **base,
                "error": "IMAGE_FORMAT_UNSUPPORTED",
                "details": f"format {format!r}: use pdf, png, jpg or bmp",
            }
        kind = dp.kind_of(document_path)
        if kind is None:
            return {
                **base,
                "error": "DOCUMENT_KIND_UNSUPPORTED",
                "details": "document_path must be a .SchDoc or a .PcbDoc",
            }
        if not os.path.isfile(document_path):
            return {
                **base,
                "error": "DOCUMENT_NOT_FOUND",
                "details": f"{document_path} is not a file",
            }
        if not os.path.isabs(output_path) or not os.path.isdir(os.path.dirname(output_path)):
            return {
                **base,
                "error": "OUTPUT_DIR_MISSING",
                "details": f"the folder of {output_path} does not exist",
            }
        if isinstance(dpi, bool) or not isinstance(dpi, int) or not 20 <= dpi <= 1200:
            return {**base, "error": "BAD_DPI", "details": "dpi is 20 to 1200"}
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            return {**base, "error": "BAD_PAGE", "details": "page counts from 1"}

        bridge = get_bridge()
        holding = await _projects_holding(bridge, document_path)
        if project_path:
            if not any(_same_file(p, project_path) for p in holding):
                return {
                    **base,
                    "error": "PROJECT_NOT_FOUND",
                    "candidates": holding,
                    "details": (f"{project_path} is not an open project that lists the document"),
                }
        elif len(holding) != 1:
            return {
                **base,
                "candidates": holding,
                "error": "PROJECT_AMBIGUOUS" if holding else "PROJECT_NOT_FOUND",
                "details": (
                    "several open projects list the document; name one with project_path"
                    if holding
                    else "no open project lists the document: open its project first (proj_open)"
                ),
            }
        else:
            project_path = holding[0]
        base.update(kind=kind, project_path=project_path)

        front = ""
        try:
            got = await bridge.send_command_async(
                "application.get_active_document", {"front": "true"}
            )
            front = str((got or {}).get("file_path") or "")
        except Exception:  # noqa: BLE001 - no front document to give back
            front = ""

        stamp = uuid.uuid4().hex[:8]
        work = os.path.join(get_config().workspace_dir, "export_staging", stamp)
        os.makedirs(work, exist_ok=True)
        # The OutJob names its document relative to the project's folder:
        # given a full path Altium stops on "Missing file". The OutJob
        # itself runs from the workspace once the project lists it.
        outjob = os.path.join(work, f"eda_export_{stamp}.OutJob")
        pdf = os.path.join(work, f"export_{stamp}.pdf")
        with open(outjob, "w", encoding="utf-8", newline="") as fh:
            fh.write(
                dp.build_outjob(
                    dp.relative_to_project(document_path, project_path),
                    kind,
                    work,
                    os.path.basename(pdf),
                )
            )

        reply = dict(base)
        added = False
        try:
            try:
                add = await bridge.send_command_async(
                    "project.add_document",
                    {
                        "document_path": outjob,
                        "project_path": project_path,
                        "save_project": "false",
                    },
                )
                added = isinstance(add, dict) and bool(add.get("success"))
                if not added:
                    reply.update(error="OUTJOB_NOT_ADDED", details=f"Altium answered {add!r}")
                else:
                    run = await _send_run(
                        bridge, {"container_name": dp.CONTAINER, "outjob_path": outjob}, 120.0
                    )
                    if isinstance(run, dict):
                        for key in ("dialog", "dialog_message", "run_raised"):
                            if run.get(key):
                                reply[key] = run[key]
                        if run.get("error_box_answered"):
                            reply["altium_error"] = run["error_box_answered"]
            except Exception as exc:  # noqa: BLE001 - the error goes into the result
                reply.update(error="EXPORT_FAILED", details=str(exc) or type(exc).__name__)
            finally:
                try:
                    await bridge.send_command_async(
                        "application.close_document",
                        {"file_path": outjob, "discard": "true"},
                        timeout=120.0,
                    )
                except Exception:  # noqa: BLE001 - closing the outjob is housekeeping
                    pass
                removed = not added
                if added:
                    try:
                        rem = await bridge.send_command_async(
                            "project.remove_document",
                            {
                                "document_path": outjob,
                                "project_path": project_path,
                                "save_project": "false",
                            },
                        )
                        removed = isinstance(rem, dict) and bool(rem.get("removed"))
                    except Exception as exc:  # noqa: BLE001 - the error goes into the result
                        reply["remove_error"] = str(exc) or type(exc).__name__
                reply["outjob_removed"] = removed
                if front:
                    now = ""
                    try:
                        await bridge.send_command_async(
                            "application.set_active_document", {"file_path": front}
                        )
                        got = await bridge.send_command_async(
                            "application.get_active_document", {"front": "true"}
                        )
                        now = str((got or {}).get("file_path") or "")
                    except Exception:  # noqa: BLE001 - the front is checked and reported below
                        now = ""
                    reply["restored_front"] = _same_file(now, front)

            if not os.path.isfile(pdf):
                if "error" not in reply:
                    said = reply.get("dialog") or reply.get("run_raised")
                    reply.update(
                        error="EXPORT_FILE_MISSING",
                        details=(
                            "the OutJob ran and wrote no PDF"
                            + (f"; Altium said: {said}" if said else "")
                        ),
                    )
                return reply
            reply["pages"] = dp.pdf_pages(pdf)
            if os.path.exists(output_path):
                os.remove(output_path)
            if fmt == "pdf":
                shutil.copyfile(pdf, output_path)
            else:
                shot = dp.render_page(pdf, output_path, fmt, dpi, page)
                reply.update({k: v for k, v in shot.items() if k != "ok"})
                if not shot.get("ok"):
                    reply["error"] = "RENDER_FAILED"
                    reply["details"] = reply.pop("reason", "")
                    return reply
            reply.pop("error", None)
            reply.pop("details", None)
            reply["success"] = os.path.isfile(output_path)
            reply["file_size_bytes"] = os.path.getsize(output_path) if reply["success"] else 0
            return reply
        finally:
            if reply.get("outjob_removed", True):
                shutil.rmtree(work, ignore_errors=True)
            else:
                # A file the project still lists is kept: deleting it would
                # leave a missing document in the project.
                reply["outjob_left"] = outjob

    @mcp.tool()
    async def proj_list_outjob_containers(outjob_path: str = "") -> dict[str, Any]:
        """List all output containers defined in an OutJob file.

        Run one with `proj_run_outjob`.

        Args:
            outjob_path: Path to the .OutJob file. If omitted, uses the
                         first OutJob found in the focused project.

        Returns:
            Dictionary with "outjob_path" and "containers" array (each:
            name, type, outputs, output_names, output_path, output_dir,
            index), read through Altium's OutJob API.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if outjob_path:
            params["outjob_path"] = outjob_path
        result = await bridge.send_command_async("project.get_outjob_containers", params)
        return result

    @mcp.tool()
    async def proj_run_outjob(
        container_name: str,
        outjob_path: str = "",
        fresh_window_seconds: float = 5.0,
        fab: str = "",
        fab_tier: str = "standard",
        outer_oz: float = 1.0,
        fab_limits: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute a specific output container from an OutJob file.

        Containers are listed by `proj_list_outjob_containers`; both
        generated-file and publish (PDF) containers run.

        SUCCESS MEANS A FILE WAS WRITTEN under ``output_dir`` after the
        run started; a container bound to a managed release or with its
        outputs off runs cleanly and writes nothing. Output written
        elsewhere reads as ``success: false``, and ``reason`` says what
        was examined.

        The OutJob is opened if needed and made the ACTIVE document
        first: Altium writes nothing for a container whose OutJob is
        not active. A dialog Altium raises during the run (an error
        after the files are out, say) comes back as ``dialog`` with the
        files found so far, not as a bare failure; close it before the
        next call. An error Altium raises without a dialog comes back as
        ``run_raised`` with the files found. OutJobs an earlier run
        opened are closed first, unless they have unsaved changes.

        Args:
            container_name: Name of the output container to execute
            outjob_path: Path to the .OutJob file. If omitted, uses the
                         first OutJob found in the focused project.
            fresh_window_seconds: files modified up to this many seconds
                before the run started still count as written, for file
                systems with coarse timestamps. Default 5s.
            fab, fab_tier, outer_oz: the fab the files go to
                (design_list_fab_vendors), its tier and the finished outer
                copper in oz. A container writing Gerber, NC drill, ODB++
                or IPC-2581 is not run until the board is inside that
                fab's published limits (``fab_check``).
            fab_limits: with fab "custom", the user's own figures in mils
                (min_track, min_gap, min_drill, min_annular_ring,
                min_hole_to_hole, min_mask_sliver, copper_to_edge;
                copper_layer_counts a list), for a fab with no data here.

        Returns:
            ``success``, ``container_name``, ``container_type``,
            ``output_dir``, ``output_dir_exists``, ``files_written`` (a
            count), ``written`` (up to 50 paths), ``fab_check``, and
            ``reason`` when nothing was written.
        """
        import time as _time

        bridge = get_bridge()
        refusal, checked = await _fab_gate(
            bridge, outjob_path, [container_name], fab, fab_tier, outer_oz, fab_limits
        )
        if refusal:
            return {"success": False, "container_name": container_name, **refusal}
        params: dict[str, Any] = {"container_name": container_name}
        if outjob_path:
            params["outjob_path"] = outjob_path
            busy = _locked_outputs(await _outjob_output_dir(bridge, outjob_path, container_name))
            if busy:
                return {
                    "success": False,
                    "container_name": container_name,
                    "files_in_use": busy,
                    "reason": (
                        "these outputs are open in another program (a PDF "
                        "viewer?), and Altium stops with an Error dialog when "
                        "it cannot overwrite one: close them and run again. "
                        "Nothing was run."
                    ),
                }
        started_at = _time.time()
        result = await _send_run(bridge, params, 120.0)
        judged = _judge_outjob_run(result, started_at, fresh_window_seconds)
        if isinstance(judged, dict) and checked:
            judged = {**judged, **checked}
        return judged

    async def _the_board(bridge, board_path):
        """``(board, problem)``: the board a board-wide export reads, brought
        forward. Altium otherwise answers from whichever board it resolves,
        and with two open an export of one came out with the other's parts."""
        from ...bridge.exceptions import AltiumError

        if not board_path:
            try:
                docs = await bridge.send_command_async("application.get_open_documents", {})
            except AltiumError as e:
                return "", f"the open documents could not be listed: {e}"
            docs = docs if isinstance(docs, list) else (docs or {}).get("documents") or []
            boards = sorted(
                {
                    str(d.get("file_path") or "")
                    for d in docs
                    if isinstance(d, dict)
                    and str(d.get("file_path") or "").lower().endswith(".pcbdoc")
                }
            )
            if not boards:
                return "", "no board is open"
            if len(boards) > 1:
                return "", (
                    "several boards are open; name the one to export with "
                    "board_path: " + "; ".join(boards)
                )
            board_path = boards[0]
        try:
            await bridge.send_command_async(
                "pcb.focus_board", {"board_path": board_path}, timeout=120.0
            )
        except AltiumError as e:
            return "", f"could not bring {board_path} forward: {e}"
        return board_path, ""

    async def _outjob_board(bridge, outjob_path):
        """The .PcbDoc of the open project that lists ``outjob_path``, as
        Altium holds it, or ""."""
        from ...bridge.exceptions import AltiumError

        want = str(outjob_path or "").lower()
        if not want:
            return ""
        try:
            listing = await bridge.send_command_async("project.get_open_projects", {})
        except AltiumError:
            return ""
        projects = (listing or {}).get("projects") or [] if isinstance(listing, dict) else []
        for proj in projects:
            prj = str((proj or {}).get("project_path") or "")
            if not prj.lower().endswith(".prjpcb"):
                continue
            try:
                docs = await bridge.send_command_async(
                    "project.get_documents", {"project_path": prj}
                )
            except AltiumError:
                continue
            docs = docs if isinstance(docs, list) else (docs or {}).get("documents") or []
            paths = [str((d or {}).get("file_path") or "") for d in docs if isinstance(d, dict)]
            if any(p.lower() == want for p in paths):
                boards = [p for p in paths if p.lower().endswith(".pcbdoc")]
                return boards[0] if boards else ""
        return ""

    async def _fab_gate(bridge, outjob_path, containers, fab, fab_tier, outer_oz, fab_limits=None):
        """``(refusal, note)`` for containers about to write fab files: the
        board checked against ``fab`` first. Nothing to check when no
        container writes a fab output."""
        from ...bridge.exceptions import AltiumError
        from ...design import fab_library
        from ...design.fab_check import check_board
        from ...export.outjob_outputs import fab_kinds
        from ...preferences import check_on, check_skipped, if_the_user_insists

        if not check_on("fab_export"):
            return None, {"unchecked": check_skipped("fab_export")}
        try:
            listing = await bridge.send_command_async(
                "project.get_outjob_containers",
                {"outjob_path": outjob_path} if outjob_path else {},
                timeout=30.0,
            )
        except AltiumError:
            listing = {}
        listing = listing if isinstance(listing, dict) else {}
        path = str(listing.get("outjob_path") or outjob_path or "")
        kinds = fab_kinds(listing.get("containers") or [], containers)
        if not kinds:
            return None, {}
        hint = if_the_user_insists("fab_export")
        if not str(fab or "").strip():
            return {
                "check": "fab_export",
                "if_the_user_insists": hint,
                "fab_outputs": kinds,
                "reason": (
                    f"these outputs ({', '.join(kinds)}) are what a fab builds "
                    "from: name the fab (fab=...) so the board is checked "
                    "against its published limits first. Fabs with data: "
                    + ", ".join(v["vendor"] for v in fab_library.list_vendors())
                    + "; or fab 'custom' with fab_limits, your own figures"
                ),
            }, {}
        board = await _outjob_board(bridge, path)
        if board:
            try:
                await bridge.send_command_async("pcb.focus_board", {"board_path": board})
            except AltiumError as e:
                return {
                    "check": "fab_export",
                    "if_the_user_insists": hint,
                    "reason": f"could not bring {board} forward to check it: {e}",
                }, {}
        try:
            stats = await bridge.send_command_async("pcb.get_fab_stats", {}, timeout=120.0)
            rules = await bridge.send_command_async("pcb.get_design_rules", {}, timeout=120.0)
        except AltiumError as e:
            return {
                "check": "fab_export",
                "if_the_user_insists": hint,
                "reason": f"the board could not be read to check it: {e}",
            }, {}
        checked = check_board(
            stats if isinstance(stats, dict) else {},
            (rules or {}).get("rules") or [] if isinstance(rules, dict) else [],
            fab,
            tier=fab_tier,
            outer_oz=outer_oz,
            limits=fab_limits,
        )
        checked["board"] = (
            board or str((rules or {}).get("board_path") or "")
            if isinstance(rules, dict)
            else board
        )
        checked["fab_outputs"] = kinds
        if not checked["ok"]:
            return {
                "check": "fab_export",
                "if_the_user_insists": hint,
                "fab_check": checked,
                "reason": checked["reason"],
            }, {}
        return None, {"fab_check": checked}

    def _locked_outputs(output_dir):
        """Files in a container's output folder another program holds
        open, so that Altium cannot overwrite them. A second run of a
        take's OutJob stopped on an Altium "Error" modal naming the
        Fabrication.pdf the first run wrote, still open."""
        import os
        from pathlib import Path

        if not output_dir:
            return []
        busy = []
        folder = Path(output_dir)
        if not folder.is_dir():
            return []
        for path in folder.rglob("*"):
            if not path.is_file():
                continue
            try:
                fd = os.open(str(path), os.O_RDWR | os.O_APPEND)
                os.close(fd)
            except PermissionError:
                busy.append(str(path))
            except OSError:
                pass
            if len(busy) >= 20:
                break
        return busy

    async def _send_run(bridge, params, timeout):
        """One container run. A dialog Altium raises during or after the
        run comes back as a reply to judge, not an exception: the output is
        often written already (a NullReference error after a full Gerber
        set, 2026-10-21), and only the folder can say so."""
        from ...bridge.exceptions import AltiumTimeoutError

        outjob = params.get("outjob_path", "")
        # Asked before the run: once a dialog holds Altium, nothing can be.
        folder = (
            await _outjob_output_dir(bridge, outjob, params["container_name"]) if outjob else ""
        )
        try:
            return await bridge.send_command_async("project.run_outjob", params, timeout=timeout)
        except AltiumTimeoutError as exc:
            dialogs = (exc.details or {}).get("dialogs")
            if not dialogs:
                raise
            return {
                "process_issued": True,
                "container_name": params["container_name"],
                "output_dir": folder,
                "outjob_path": outjob,
                "dialog": dialogs.get("summary", ""),
                "dialog_message": [
                    line for d in dialogs.get("dialogs", []) for line in d.get("message", [])
                ][:6],
            }

    async def _outjob_output_dir(bridge, outjob_path, container_name):
        """The container's output folder, as Altium's OutJob reports it."""
        from ...bridge.exceptions import AltiumError

        try:
            listed = (
                await bridge.send_command_async(
                    "project.get_outjob_containers", {"outjob_path": outjob_path}
                )
                or {}
            )
        except AltiumError:
            return ""
        for container in listed.get("containers") or []:
            if isinstance(container, dict) and container.get("name") == container_name:
                return container.get("output_dir") or ""
        return ""

    # Shared by the three OutJob tools, so they cannot disagree about what
    # "produced" means. Defined after proj_run_outjob in this scope, which
    # is fine: the tools look these up when they are CALLED, by which time
    # registration has finished.
    def _scan_output_dir(output_dir, started_at, fresh_window_seconds):
        """(exists, files) for one container's output directory.

        ``files`` is every file under it, each flagged ``newly_produced``
        when its mtime is at or after the run start less the window.
        """
        from pathlib import Path

        if not output_dir:
            return False, []
        root = Path(output_dir)
        if not root.is_dir():
            return False, []
        cutoff = started_at - float(fresh_window_seconds)
        files: list[dict[str, Any]] = []
        for f in root.rglob("*"):
            try:
                if not f.is_file():
                    continue
                st = f.stat()
            except OSError:
                continue
            files.append(
                {
                    "path": str(f),
                    "size": st.st_size,
                    "modified_at": st.st_mtime,
                    "newly_produced": st.st_mtime >= cutoff,
                }
            )
        return True, files

    def _drill_report_duplicates(paths):
        """Each fresh NC drill report that lists holes at the same point.

        MEASURED 2026-10-30: after 279 via holes were resized, the drill
        file held 5 holes while every other output looked right, and the
        report said "Two holes at same point : 279". The report is the
        only place that says so, so it is read after every run.
        """
        from pathlib import Path

        found = []
        for p in paths:
            if not str(p).lower().endswith(".drr"):
                continue
            try:
                text = Path(p).read_text(encoding="latin-1", errors="replace")
            except OSError:
                continue
            counts = [
                int(m.group(1)) for m in re.finditer(r"(?i)holes at same point\s*:\s*(\d+)", text)
            ]
            if counts or re.search(r"(?i)holes at same point", text):
                found.append({"report": str(p), "count": sum(counts) or 1})
        return found

    def _judge_outjob_run(run, started_at, fresh_window_seconds):
        """A run reply with ``success`` decided by what was written.

        The handler reports only that the process was issued. Anything
        that is not a normal reply is passed through untouched.
        """
        if not isinstance(run, dict) or run.get("error"):
            return run
        out = dict(run)
        out_dir = run.get("output_dir") or ""
        exists, files = _scan_output_dir(out_dir, started_at, fresh_window_seconds)
        fresh = [f["path"] for f in files if f["newly_produced"]]
        out["output_dir_exists"] = exists
        out["files_written"] = len(fresh)
        out["written"] = fresh[:50]
        out["success"] = bool(fresh)
        duplicates = _drill_report_duplicates(fresh)
        if duplicates:
            out["success"] = False
            out["drill_duplicates"] = duplicates
            out["reason"] = (
                "the drill report says holes share a point, and the NC "
                "drill file leaves such holes out: "
                + "; ".join(f"{d['report']}: {d['count']}" for d in duplicates)
                + ". Close and reopen the board, then run the output again"
            )
            return out
        if run.get("dialog"):
            out["reason"] = (
                f"Altium raised a dialog during the run and the bridge "
                f"stopped waiting: {run['dialog']}. "
                + (
                    f"{len(fresh)} file(s) were written under {out_dir} anyway. "
                    if fresh
                    else "Nothing new was found in the output folder. "
                    if out_dir
                    else "Pass outjob_path so the output folder can be checked. "
                )
                + "Close the dialog (app_list_open_dialogs) before the "
                "next call"
            )
            return out
        if run.get("run_raised"):
            out["reason"] = "Altium raised an error during the run. " + (
                f"{len(fresh)} file(s) were written under {out_dir}; check that the set is complete"
                if fresh
                else "Nothing new was found in the output folder"
            )
            return out
        if not fresh:
            if run.get("outjob_active") is False:
                out["reason"] = (
                    "the container ran, but the OutJob was not the active "
                    "document, and Altium writes nothing then. Make it "
                    "active with app_set_active_document and run again"
                )
            elif not out_dir:
                out["reason"] = (
                    "the container ran, but the OutJob gives it no output "
                    "path, so there was no folder to check and no file is "
                    "known to have been written"
                )
            elif not exists:
                out["reason"] = (
                    f"the container ran, but {out_dir} does not exist, so "
                    f"nothing was written there. A container bound to a "
                    f"managed release, or with its outputs switched off, "
                    f"runs cleanly and writes no local file"
                )
            else:
                out["reason"] = (
                    f"the container ran, but no file under {out_dir} was "
                    f"written or changed after it started. Outputs switched "
                    f"off in the OutJob, or bound to a managed release, "
                    f"produce this"
                )
        return out

    @mcp.tool()
    async def proj_run_outjob_all(
        outjob_path: str = "",
        include_files: bool = True,
        fresh_window_seconds: float = 5.0,
        fab: str = "",
        fab_tier: str = "standard",
        outer_oz: float = 1.0,
        fab_limits: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run every container in an OutJob and report what each produced.

        Each container runs through ``proj_run_outjob`` in order, and its
        ``output_dir`` files written since it started are flagged
        ``newly_produced``.

        Args:
            outjob_path: Path to the .OutJob. Omit to use the first one
                in the focused project.
            include_files: List each container's files (default True).
            fresh_window_seconds: Files modified up to this long before a
                container started still count as new. Default 5 s.
            fab, fab_tier, outer_oz: as proj_run_outjob; nothing runs
                when a container writes fab files and the board is
                outside the fab's limits.

        Returns:
            Dict with ``ok``, ``outjob_path``, ``containers_run``
            (list of container names), ``results`` (per-container
            dicts each with ``container``, ``container_type``,
            ``output_dir``, ``ok``, ``files``).
        """
        import time as _time

        bridge = get_bridge()
        list_params: dict[str, Any] = {}
        if outjob_path:
            list_params["outjob_path"] = outjob_path
        listing = await bridge.send_command_async(
            "project.get_outjob_containers",
            list_params,
            timeout=30.0,
        )
        if not isinstance(listing, dict):
            return {"ok": False, "reason": "container listing failed"}
        containers = listing.get("containers") or []
        if not containers:
            return {
                "ok": True,
                "containers_run": [],
                "results": [],
                "reason": "no containers in OutJob",
            }
        names = [c.get("name") if isinstance(c, dict) else str(c) for c in containers]
        refusal, checked = await _fab_gate(
            bridge,
            outjob_path or str(listing.get("outjob_path") or ""),
            [n for n in names if n],
            fab,
            fab_tier,
            outer_oz,
            fab_limits,
        )
        if refusal:
            return {"ok": False, "containers_run": [], "results": [], **refusal}

        per_container: list[dict[str, Any]] = []
        for c in containers:
            name = c.get("name") if isinstance(c, dict) else str(c)
            if not name:
                continue
            started_at = _time.time()
            params: dict[str, Any] = {"container_name": name}
            if outjob_path:
                params["outjob_path"] = outjob_path
                busy = _locked_outputs(await _outjob_output_dir(bridge, outjob_path, name))
                if busy:
                    per_container.append(
                        {
                            "container": name,
                            "ok": False,
                            "files_in_use": busy,
                            "reason": "outputs open in another program; close them "
                            "and run again (not run)",
                        }
                    )
                    continue
            run = await _send_run(bridge, params, 300.0)
            judged = _judge_outjob_run(run, started_at, fresh_window_seconds)
            judged = judged if isinstance(judged, dict) else {}
            out_dir = judged.get("output_dir")
            exists, files = _scan_output_dir(out_dir, started_at, fresh_window_seconds)
            entry: dict[str, Any] = {
                "container": name,
                # From what was written, not from the handler, which
                # reports only that the process was issued.
                "ok": bool(judged.get("success")),
                "container_type": judged.get("container_type"),
                "output_dir": out_dir,
                "output_dir_exists": exists,
                "files_written": judged.get("files_written", 0),
                "files": files if include_files else [],
            }
            if not entry["ok"] or judged.get("dialog") or judged.get("run_raised"):
                entry["reason"] = judged.get("reason", "")
            per_container.append(entry)
            # A dialog blocks every later run; stop and say so.
            if judged.get("dialog"):
                break

        produced = [r for r in per_container if r["ok"]]
        names = [c.get("name") if isinstance(c, dict) else str(c) for c in containers]
        return {
            "ok": bool(produced),
            "not_run": names[len(per_container) :],
            "containers_with_output": len(produced),
            "reason": ""
            if produced
            else (
                "no container wrote a file under its output_dir; each result says what was checked"
            ),
            "outjob_path": (
                outjob_path or (per_container[0].get("output_dir") if per_container else "")
            ),
            "containers_run": [r["container"] for r in per_container],
            "results": per_container,
            **checked,
        }

    @mcp.tool()
    async def proj_generate_fab_package(
        outjob_path: str = "",
        include_step: bool = False,
        include_dxf: bool = False,
        fresh_window_seconds: float = 5.0,
        fab: str = "",
        fab_tier: str = "standard",
        outer_oz: float = 1.0,
        fab_limits: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Generate a fabrication package from an OutJob (Gerbers, NC drill,
        IPC-356, pick-and-place, assembly, BOM) and report every file produced.

        Those formats exist only as OutJob containers, so this runs every
        container in the OutJob and lists the files each wrote; STEP and
        DXF are optional extra exports. The OutJob's outputs must already
        be enabled: a script cannot switch them on.

        Args:
            outjob_path: path to the .OutJob; omit to use the first one in the
                focused project.
            include_step: also export a STEP 3D model of the active PCB.
            include_dxf: also export a DXF of the active PCB.
            fresh_window_seconds: files modified within this window before a
                container ran still count as newly produced.
            fab, fab_tier, outer_oz: as proj_run_outjob; nothing is
                generated while the board is outside the fab's limits.

        Returns:
            {"ok", "outjob_path", "containers_run", "results" (per-container
             with output_dir + files), "extras" (step/dxf results),
             "all_files" (flat list of newly-produced file paths)}.
        """
        import time as _time

        bridge = get_bridge()
        list_params: dict[str, Any] = {}
        if outjob_path:
            list_params["outjob_path"] = outjob_path
        listing = await bridge.send_command_async(
            "project.get_outjob_containers",
            list_params,
            timeout=30.0,
        )
        if not isinstance(listing, dict):
            return {"ok": False, "reason": "container listing failed"}
        containers = listing.get("containers") or []
        if not containers:
            return {
                "ok": False,
                "reason": "no OutJob containers found; create and configure an "
                "OutJob (Gerber, NC drill, etc.) before generating a fab package",
            }
        names = [c.get("name") if isinstance(c, dict) else str(c) for c in containers]
        refusal, checked = await _fab_gate(
            bridge,
            outjob_path or str(listing.get("outjob_path") or ""),
            [n for n in names if n],
            fab,
            fab_tier,
            outer_oz,
            fab_limits,
        )
        if refusal:
            return {"ok": False, "containers_run": [], "results": [], **refusal}
        per_container: list[dict[str, Any]] = []
        all_files: list[str] = []
        for c in containers:
            name = c.get("name") if isinstance(c, dict) else str(c)
            if not name:
                continue
            started_at = _time.time()
            params: dict[str, Any] = {"container_name": name}
            if outjob_path:
                params["outjob_path"] = outjob_path
                busy = _locked_outputs(await _outjob_output_dir(bridge, outjob_path, name))
                if busy:
                    per_container.append(
                        {
                            "container": name,
                            "ok": False,
                            "files_in_use": busy,
                            "reason": "outputs open in another program; close them "
                            "and run again (not run)",
                        }
                    )
                    continue
            run = await _send_run(bridge, params, 300.0)
            judged = _judge_outjob_run(run, started_at, fresh_window_seconds)
            judged = judged if isinstance(judged, dict) else {}
            out_dir = judged.get("output_dir")
            exists, files = _scan_output_dir(out_dir, started_at, fresh_window_seconds)
            all_files.extend(f["path"] for f in files if f["newly_produced"])
            entry: dict[str, Any] = {
                "container": name,
                "container_type": judged.get("container_type"),
                # From what was written, not from the handler, which
                # reports only that the process was issued.
                "ok": bool(judged.get("success")),
                "output_dir": out_dir,
                "output_dir_exists": exists,
                "files_written": judged.get("files_written", 0),
                "files": files,
            }
            if not entry["ok"] or judged.get("dialog") or judged.get("run_raised"):
                entry["reason"] = judged.get("reason", "")
            per_container.append(entry)
            # A dialog blocks every later run, and the extras too.
            if judged.get("dialog"):
                return {
                    "ok": False,
                    "reason": ("stopped at " + name + ": " + entry.get("reason", "")),
                    "outjob_path": outjob_path,
                    "containers_run": [r["container"] for r in per_container],
                    "not_run": [
                        c.get("name") if isinstance(c, dict) else str(c) for c in containers
                    ][len(per_container) :],
                    "results": per_container,
                    "extras": {},
                    "all_files": sorted(set(all_files)),
                }

        extras: dict[str, Any] = {}
        if include_step:
            # Next to the other outputs, named after the board in front,
            # through proj_export_step, which answers the exporter's
            # dialogs; the bare command waits on them forever.
            import os

            front = await bridge.send_command_async(
                "application.get_active_document", {"front": "true"}
            )
            board = (front or {}).get("file_path") or ""
            out_dir = next((r["output_dir"] for r in per_container if r.get("output_dir")), "")
            if board and out_dir:
                stem = os.path.splitext(os.path.basename(board))[0]
                extras["step"] = await proj_export_step(
                    os.path.join(out_dir, stem + ".step"), overwrite=True
                )
            else:
                extras["step"] = {
                    "ok": False,
                    "reason": ("no board in front or no output folder to put it in"),
                }
        if include_dxf:
            extras["dxf"] = await bridge.send_command_async("project.export_dxf", {}, timeout=120.0)

        return {
            "ok": bool(all_files),
            "reason": ""
            if all_files
            else (
                "no container wrote a file under its output_dir, so there "
                "is no fabrication package; each result says what was "
                "checked"
            ),
            "outjob_path": outjob_path,
            "containers_run": [r["container"] for r in per_container],
            "results": per_container,
            "extras": extras,
            "all_files": sorted(set(all_files)),
            **checked,
        }

    @mcp.tool()
    async def proj_step_export_options(options: dict | None = None) -> dict[str, Any]:
        """Read, or change, the settings Altium's STEP exporter keeps.

        These are the settings File > Export > STEP 3D last used, kept
        between exports: export the folded rigid-flex board, copper,
        holes, how 3D models and parts are written, and the part name
        suffix. ``proj_export_step`` uses whatever is set here. Nothing
        is exported by this call.

        Args:
            options: Settings to write, by name: ``folded`` (bool),
                ``fold_rate`` (int), ``component_option``,
                ``models_option``, ``holes_option``, ``copper_option``
                (Altium's codes, read them first), ``mechanical_pad_holes``,
                ``electrical_pad_holes``, ``free_pad_holes``,
                ``barrels_only``, ``cover_layer`` (bool),
                ``component_suffix_type`` (int), ``component_suffix``
                (text). Omit to read only.

        Returns:
            Every setting as it now reads, ``not_taken`` (names that did
            not take) and ``read_errors``.
        """
        try:
            params = _step_option_params(options)
        except (ValueError, TypeError) as e:
            return {"ok": False, "reason": str(e)}
        return await get_bridge().send_command_async("project.step_options", params)

    @mcp.tool()
    async def proj_output_panel(last: int = 100, clear: bool = False) -> dict[str, Any]:
        """Read the lines in Altium's Output panel, newest last.

        Altium writes progress and results of many processes there
        (compiles, generators, scripts). ``clear`` empties the panel after
        reading, so the next read shows only what came since.
        """
        if last < 1:
            return {"ok": False, "reason": "last is 1 or more"}
        params = {"last": str(last)}
        if clear:
            params["clear"] = "true"
        return await get_bridge().send_command_async("project.output_panel", params)

    @mcp.tool()
    async def proj_add_generated_document(file_path: str, project_path: str = "") -> dict[str, Any]:
        """List a file the project produced under its Generated documents.

        For a report, PDF, STEP or drawing written outside an OutJob, so it
        shows with the project. The file itself is not changed. ``listed``
        is true once the project holds it.
        """
        import os

        if not file_path or not os.path.isabs(file_path):
            return {"ok": False, "reason": "file_path must be a full path"}
        if not os.path.isfile(file_path):
            return {"ok": False, "reason": f"no file at {file_path}"}
        params = {"file_path": file_path}
        if project_path:
            params["project_path"] = project_path
        return await get_bridge().send_command_async("project.add_generated_document", params)

    @mcp.tool()
    async def proj_make_schematic_library(
        out_path: str,
        add_to_project: bool = False,
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Make a schematic library of every symbol placed in the project.

        Altium's Make Schematic Library, run without its dialogs, then
        saved. One sheet of the project must be loaded
        (proj_load_sheets). The new library stays open in Altium.

        Args:
            out_path: Full path of the new .SchLib.
            add_to_project: Add the library to the project.
            project_path: The .PrjPcb. Defaults to the focused project.

        Returns:
            ``saved``, ``written`` (a new file is at out_path),
            ``sheet`` (the one it ran from) and ``in_project``.
        """
        import os

        if not out_path or not os.path.isabs(out_path):
            return {"ok": False, "reason": "out_path must be a full path"}
        if not out_path.lower().endswith(".schlib"):
            return {"ok": False, "reason": "out_path is a .SchLib"}
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        before = os.path.getmtime(out_path) if os.path.isfile(out_path) else None
        params: dict[str, Any] = {
            "out_path": out_path,
            "add_to_project": "true" if add_to_project else "false",
        }
        if project_path:
            params["project_path"] = project_path
        bridge = get_bridge()
        reply = await bridge.send_command_async(
            "project.make_schematic_library", params, timeout=300.0
        )
        if isinstance(reply, dict) and "sheet" in reply:
            # Altium opens the new library in the editor and leaves it
            # unsaved (measured on AD 26.11), so it is saved here.
            saved = await bridge.send_command_async(
                "application.save_document", {"file_path": out_path}, timeout=60.0
            )
            reply["saved"] = bool(isinstance(saved, dict) and saved.get("saved"))
            after = os.path.getmtime(out_path) if os.path.isfile(out_path) else None
            reply["written"] = after is not None and after != before
        return reply

    @mcp.tool()
    async def proj_make_integrated_library(
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Make an integrated library of every part the project places.

        Altium's Design > Make Integrated Library, which runs with no
        dialog: the symbols and footprints of the placed parts are
        compiled into "<project>.IntLib" in the project folder,
        replacing one already there. One document of the project must
        be open (proj_load_sheets).

        Args:
            project_path: The .PrjPcb. Defaults to the focused project.

        Returns:
            ``intlib``, ``built`` (a new file is there, read from its
            time), ``bytes`` and the ``focused_document`` it ran from.
        """
        import asyncio
        import os

        params: dict[str, Any] = {}
        if project_path:
            params["project_path"] = project_path
        bridge = get_bridge()
        path = project_path
        if not path:
            focused = await bridge.send_command_async("project.get_project_path")
            path = focused.get("project_path") if isinstance(focused, dict) else None
        if not path:
            return {"ok": False, "reason": "no project is focused; pass project_path"}
        intlib = os.path.splitext(path)[0] + ".IntLib"
        before = os.path.getmtime(intlib) if os.path.isfile(intlib) else None
        reply = await bridge.send_command_async(
            "project.make_integrated_library", params, timeout=600.0
        )
        if not isinstance(reply, dict) or "project" not in reply:
            return reply
        intlib = os.path.splitext(reply["project"])[0] + ".IntLib"
        # The compile can finish writing a moment after the call returns.
        for _ in range(20):
            after = os.path.getmtime(intlib) if os.path.isfile(intlib) else None
            if after is not None and (before is None or after > before):
                break
            await asyncio.sleep(0.5)
        built = after is not None and (before is None or after > before)
        reply.update(
            intlib=intlib,
            built=built,
            bytes=os.path.getsize(intlib) if os.path.isfile(intlib) else 0,
        )
        if not built:
            reply["reason"] = (
                "no new IntLib after the run; read Altium's Messages panel for compile errors"
            )
        return reply
