# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""EasyEDA exports and fabrication outputs.

Part of the easyeda tools; see the package docstring.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from . import (
    _FAB_OPTIONAL,
    _FAB_PARTS,
    _bom_flag,
    _call,
    _save_export,
    _suffix_for_mime,
)


def register(mcp):
    """Register these 23 easyeda tools; return them by name."""

    @mcp.tool()
    async def easyeda_render_image(save_to: str = "") -> dict[str, Any]:
        """Render what the editor is currently showing, as an image.

        Use it. A board can pass every numeric check and still be
        visibly wrong, and this project's own library and placement work
        repeatedly found geometry bugs that scores hid. Looking is the
        check that catches those.

        The editor hands back a Blob, which does not survive JSON, so
        the extension packs it. An unpacked reply is reported as a
        FAILURE rather than as a successful render of nothing: this is
        the one tool whose whole purpose is to put a picture in front of
        someone, and succeeding without one defeats it entirely.

        Args:
            save_to: where to write the image. Without it the encoded
                bytes come back in the reply, which is fine for a small
                view and wasteful for a large one.
        """
        reply = _call("editor.render_image", timeout=120.0)
        if not reply.get("ok"):
            return reply
        if reply.get("rendered") is False:
            return {"ok": False,
                    "reason": str(reply.get("failed")
                                  or "the editor returned no image"),
                    "rendered": False}
        packed = reply.get("image")
        if not isinstance(packed, dict) or not packed.get("base64"):
            return {
                "ok": False,
                "reason": (
                    "the editor returned no usable image. A Blob does not "
                    "survive JSON, so an extension build that does not "
                    "pack it sends an empty object and this reads as a "
                    "render that produced nothing. Import the current "
                    "extension build."),
                "rendered": False,
                "raw_keys": sorted(reply),
            }
        if str(save_to).strip():
            return _save_export({"ok": True, "file": packed,
                                 "verified_live": reply.get("verified_live")},
                                save_to)
        return reply

    @mcp.tool()
    async def easyeda_export_schematic_bom(save_to: str = "") -> dict[str, Any]:
        """The BOM as the schematic generates it.

        Distinct from the PCB BOM on purpose: the two disagree when a
        part is placed on one and not the other, and that disagreement
        is a finding rather than something to hide by picking one.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        
        """
        return _save_export(_call("export.sch_bom", timeout=120.0), save_to)

    @mcp.tool()
    async def easyeda_export_simulation_netlist(save_to: str = "") -> dict[str, Any]:
        """The SPICE netlist for simulation.

        Note the standing rule on this project: a simulation model comes
        from the vendor, never generated. This exports the netlist the
        editor built from models already attached, and does not invent
        any.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        
        """
        return _save_export(_call("export.simulation_netlist", timeout=120.0), save_to)

    @mcp.tool()
    async def easyeda_export_gerber(save_to: str = "") -> dict[str, Any]:
        """Gerber fabrication data.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        """
        return _save_export(_call("export.gerber", timeout=180.0), save_to)

    @mcp.tool()
    async def easyeda_generate_fab_package(
        output_dir: str,
        include: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Everything a fab house needs, in one folder, with a manifest.

        Runs the fabrication exports in turn and writes them side by
        side, then reports every file with its size and every export
        that did not produce one.

        THE PACKAGE IS NOT REPORTED COMPLETE UNLESS IT IS. A folder
        missing the pick-and-place looks exactly like a finished one to
        anybody who did not run it, and that is how a board reaches a
        fab house and comes back with questions a week later. If any
        required export fails, ``ok`` is false and ``missing`` names
        what is not there, even though the other files were written and
        are perfectly good.

        Everything written is listed either way. A partial package is
        worth keeping; it just must not be mistaken for a whole one.

        Drill data is inside the gerber zip on this backend rather than
        being its own export, which is where it differs from Altium.

        Args:
            output_dir: folder to write into. Created if absent.
            include: extras beyond the standard set, any of "pdf",
                "step", "dxf", "ipc2581". These are choices rather than
                omissions, so leaving one out never makes the package
                incomplete.
        """
        import pathlib as _pathlib

        if not str(output_dir or "").strip():
            return {"ok": False, "reason": "output_dir is required"}

        extras = [str(x).strip().lower() for x in (include or [])]
        unknown = [x for x in extras if x not in _FAB_OPTIONAL]
        if unknown:
            # Silently ignoring it would produce a package quietly
            # missing the thing the caller asked for by name.
            return {
                "ok": False,
                "reason": (f"unknown extras {unknown}; choose from "
                           f"{sorted(_FAB_OPTIONAL)}"),
            }

        folder = _pathlib.Path(output_dir)
        folder.mkdir(parents=True, exist_ok=True)

        wanted = list(_FAB_PARTS)
        for name in extras:
            command, filename, timeout = _FAB_OPTIONAL[name]
            wanted.append((name, command, filename, False, timeout))

        written = []
        missing = []
        for name, command, filename, required, timeout in wanted:
            outcome = _save_export(_call(command, timeout=timeout),
                                   str(folder / filename))
            if outcome.get("ok"):
                path = _pathlib.Path(str(outcome.get("path")))
                # Correct the extension to whatever the editor actually
                # produced. The name here is a default, not knowledge.
                suffix = _suffix_for_mime(outcome.get("mime"))
                renamed_from = None
                if suffix and path.suffix.lower() != suffix:
                    target = path.with_suffix(suffix)
                    try:
                        path.replace(target)
                        renamed_from = path.name
                        path = target
                    except OSError:
                        # Keep the file rather than lose it; the wrong
                        # name is recoverable and a failed export is not.
                        pass
                entry = {
                    "part": name,
                    "path": str(path),
                    "size": outcome.get("size"),
                    "mime": outcome.get("mime"),
                    "required": required,
                }
                if renamed_from:
                    entry["renamed_from"] = renamed_from
                written.append(entry)
                continue
            missing.append({
                "part": name,
                "required": required,
                "reason": outcome.get("reason")
                or outcome.get("unavailable")
                or "the export produced no file",
            })

        required_missing = [m["part"] for m in missing if m["required"]]
        result = {
            "ok": not required_missing,
            "output_dir": str(folder),
            "written": written,
            "file_count": len(written),
            "total_bytes": sum(w["size"] or 0 for w in written),
            "missing": missing,
        }
        if required_missing:
            result["reason"] = (
                f"the package is incomplete: {', '.join(required_missing)} "
                f"did not export. The files that did are in "
                f"{folder}, but this is not ready to send to a fab "
                f"house.")
            # The usual cause, and worth saying rather than making
            # somebody guess: these are PCB exports.
            result["check"] = (
                "PCB exports need the board as the focused document; a "
                "schematic tab produces nothing for all of them")
        return result

    @mcp.tool()
    async def easyeda_export_ipc2581(save_to: str = "") -> dict[str, Any]:
        """IPC-2581 fabrication data, the format that carries intent.

        Preferred over Gerber where the fabricator accepts it: netlist
        and stackup travel with the geometry instead of being inferred.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        
        """
        return _save_export(_call("export.ipc2581", timeout=180.0), save_to)

    @mcp.tool()
    async def easyeda_export_ipcd356(save_to: str = "") -> dict[str, Any]:
        """IPC-D-356A netlist for bare-board electrical test.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        """
        return _save_export(_call("export.ipcd356", timeout=180.0), save_to)

    @mcp.tool()
    async def easyeda_import_routing(
        kind: str = "", path: str = "", confirm: bool = False,
    ) -> dict[str, Any]:
        """Import an autorouter or autolayout result back onto the board.

        CLOSES THE ROUND TRIP that ``easyeda_export_dsn`` opens. The
        classic flow is: export a DSN, route it in an external
        autorouter, import the SES back. Only the outward half existed,
        so the loop stopped halfway.

        DESTRUCTIVE, and differently so per kind. A session file or an
        autoroute JSON replaces the board's ROUTING; an autolayout JSON
        replaces the PLACEMENT of every component. Whatever is there is
        discarded. Take an ``easyeda_checkpoint`` first.

        The file is read here and sent as base64, because the editor
        runs in a sandbox with no path this server can name. The
        extension rebuilds it as a File. The NAME travels with it, since
        the editor identifies the format by extension, and a name whose
        extension does not match the kind is refused rather than passed
        on: the wrong format is accepted by the editor and produces a
        board nobody asked for.

        NEVER RUN AGAINST A LIVE EDITOR. Built from the published
        signatures, which settle what the call expects and not what the
        editor does with it.

        Args:
            kind: one of "ses", "route_json", "layout_json".
            path: the file to send.
            confirm: must be true. Nothing happens without it.
        """
        import base64
        import os

        kinds = {"ses": ".ses", "route_json": ".json",
                 "layout_json": ".json"}
        if kind not in kinds:
            return {"ok": False, "reason": (
                f"kind must be one of {', '.join(sorted(kinds))}")}
        if not path.strip():
            return {"ok": False, "reason": "path is required"}
        if not os.path.isfile(path):
            return {"ok": False, "reason": f"no file at {path}"}
        name = os.path.basename(path)
        if not name.lower().endswith(kinds[kind]):
            return {"ok": False, "reason": (
                f"{name} does not end in {kinds[kind]}, which is what "
                f"kind={kind} expects. The editor identifies the format "
                f"by extension and accepts the wrong one silently")}
        if not confirm:
            what = ("the PLACEMENT of every component"
                    if kind == "layout_json" else "the routing")
            return {"ok": False, "reason": (
                f"importing this replaces {what} on the board, and "
                f"whatever is there now is discarded. Take an "
                f"easyeda_checkpoint, then pass confirm=True")}
        with open(path, "rb") as handle:
            payload = base64.b64encode(handle.read()).decode("ascii")
        return _call("pcb.import_routing", {
            "kind": kind,
            "file": {"base64": payload, "name": name},
            "confirm": True,
        }, timeout=300.0)

    @mcp.tool()
    async def easyeda_set_netlist(
        netlist: str = "", netlist_type: str = "", confirm: bool = False,
    ) -> dict[str, Any]:
        """REPLACE the board's entire connectivity from a netlist.

        THE MOST DESTRUCTIVE OPERATION ON THIS BACKEND. Every net on the
        board comes from the text you supply, and whatever it had before
        is gone. Take an ``easyeda_checkpoint`` first.

        The counterpart to reading the netlist, and the way an
        externally generated connectivity reaches the board.

        NOT A FILE IMPORT, despite sitting beside the autorouter
        imports. ``pcb_Net.setNetlist(type, netlist)`` takes a plain
        STRING, so no file plumbing is involved. It also lives on
        ``pcb_Net`` rather than ``pcb_Document``.

        NEVER RUN AGAINST A LIVE EDITOR. Every argument here comes from
        the published reference. The reference settles what the call
        expects, not what the editor does with it, and this one
        rewrites a board.

        Args:
            netlist: the netlist text.
            netlist_type: one of Allegro, DISA, DSNET, EasyEDA, JLCEDA,
                PADS. Leave empty to let the editor decide.
            confirm: must be true. Nothing happens without it.

        Returns:
            Dict with ``applied``, read from the editor's own answer
            rather than assumed.
        """
        if not netlist.strip():
            return {"ok": False, "reason": "netlist text is required"}
        allowed = ("Allegro", "DISA", "DSNET", "EasyEDA", "JLCEDA", "PADS")
        if netlist_type and netlist_type not in allowed:
            return {"ok": False, "reason": (
                f"netlist_type must be one of {', '.join(allowed)}, or "
                f"empty to let the editor decide")}
        if not confirm:
            return {"ok": False, "reason": (
                "set_netlist REPLACES the entire connectivity of the "
                "board. Every net comes from the text supplied and "
                "whatever the board had before is gone. Take an "
                "easyeda_checkpoint, then pass confirm=True")}
        params: dict[str, Any] = {"netlist": netlist, "confirm": True}
        if netlist_type:
            params["netlist_type"] = netlist_type
        return _call("pcb.set_netlist", params, timeout=180.0)

    @mcp.tool()
    async def easyeda_export_netlist(save_to: str = "") -> dict[str, Any]:
        """The PCB netlist file.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        """
        return _save_export(_call("export.netlist", timeout=120.0), save_to)

    @mcp.tool()
    async def easyeda_export_altium(save_to: str = "") -> dict[str, Any]:
        """Export the design as an Altium Designer file.

        Worth knowing about on this project specifically: it is a route
        out of EasyEDA into the primary backend, done by EasyEDA's own
        exporter rather than by a converter written here. Check the
        result before trusting it; a vendor's own export is a better
        starting point than a third-party translation, not a guarantee.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        
        """
        return _save_export(_call("export.altium", timeout=180.0), save_to)

    @mcp.tool()
    async def easyeda_export_bom(save_to: str = "") -> dict[str, Any]:
        """The BOM file, as the editor generates it.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        """
        return _save_export(_call("export.bom", timeout=120.0), save_to)

    @mcp.tool()
    async def easyeda_export_dxf(save_to: str = "") -> dict[str, Any]:
        """The board outline and copper as DXF.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        """
        return _save_export(_call("export.dxf", timeout=120.0), save_to)

    @mcp.tool()
    async def easyeda_export_3d(save_to: str = "") -> dict[str, Any]:
        """The 3D model of the assembled board.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        """
        return _save_export(_call("export.model_3d", timeout=180.0), save_to)

    @mcp.tool()
    async def easyeda_export_pdf(save_to: str = "") -> dict[str, Any]:
        """The board as a PDF, as the editor renders it.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        """
        return _save_export(_call("export.pdf", timeout=180.0), save_to)

    @mcp.tool()
    async def easyeda_export_pick_and_place(save_to: str = "") -> dict[str, Any]:
        """Component centroids for assembly.

        What a fab house needs to populate the board, alongside the
        Gerbers and the BOM.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        
        """
        return _save_export(_call("export.pick_and_place", timeout=120.0), save_to)

    @mcp.tool()
    async def easyeda_export_bom_html(
        output_path: str = "",
        title: str = "Bill of Materials",
        include_excluded: bool = False,
    ) -> dict[str, Any]:
        """Export the board's BOM as a self-contained interactive page.

        One HTML file with no external CSS, JavaScript or EasyEDA
        dependency: sortable columns, a free-text filter, and a toggle
        between grouped (one row per value and footprint) and
        per-component views. Made for mailing to a manufacturer or
        filing with a board release, where the reader has no EDA tool.

        PARTS TICKED OFF THE BOM ARE LEFT OUT, and the count of what was
        left out is reported rather than the list quietly being shorter.
        Mounting holes, fiducials and test points are excluded on
        purpose and are most of what a healthy board excludes.

        A part that does not report the flag is INCLUDED. Absence is not
        a decision to leave it off, and defaulting the other way would
        drop parts from a purchase order on the strength of a missing
        key.

        Reads design.snapshot rather than the components list directly.
        The snapshot handler already resolves the trap that produced a
        measured bug on a live board: footprint and component arrive as
        OBJECTS carrying a name, not as strings, and reading them as
        strings returned an empty value for all 111 parts. Repeating
        that mapping here would reopen the same hole.

        Args:
            output_path: where to write the HTML. Defaults to
                ``bom.html`` in the workspace directory.
            title: heading and page title.
            include_excluded: keep parts marked off the BOM, flagged
                with a column rather than dropped. For checking what
                was excluded, not for sending to a manufacturer.
        """
        from pathlib import Path

        from ...config import get_config
        from ...render.bom_html import render_bom_html

        # The schematic is tried first.
        #
        # A bill of materials is a schematic artefact. Reading it from
        # the board would mean a design cannot produce a BOM until it
        # has been laid out, and the board carries less: the netlist
        # resolves manufacturer, device and footprint for every part,
        # including parts not yet placed.
        #
        # The board snapshot remains the fallback, since it is the only
        # source when a board is open and no schematic is.
        parts = []
        source = "netlist"
        reply = _call("sch.netlist", timeout=60.0)
        if reply.get("ok"):
            raw = reply.get("netlist")
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except (TypeError, ValueError):
                    raw = None
            if isinstance(raw, dict):
                for entry in raw.values():
                    if not isinstance(entry, dict):
                        continue
                    props = entry.get("props")
                    if not isinstance(props, dict):
                        continue
                    designator = str(props.get("Designator") or "").strip()
                    if not designator:
                        continue
                    pins = entry.get("pins")
                    parts.append({
                        "designator": designator,
                        "value": (props.get("Value")
                                  or props.get("Partnumber")
                                  or props.get("DeviceName")
                                  or props.get("Device") or ""),
                        "footprint": (props.get("Origin Footprint")
                                      or props.get("FootprintName")
                                      or props.get("Footprint Name") or ""),
                        "device": (props.get("DeviceName")
                                   or props.get("Device") or ""),
                        "pin_count": len(pins) if isinstance(pins, dict)
                        else 0,
                        "addIntoBom": _bom_flag(props),
                    })

        if not parts:
            source = "board snapshot"
            reply = _call("design.snapshot", timeout=120.0)
            if not reply.get("ok"):
                return reply
            parts = reply.get("parts")

        if not isinstance(parts, list) or not parts:
            # No parts is not a BOM. Writing an empty page here would
            # look like a board with nothing on it.
            return {
                "ok": False,
                "reason": ("the snapshot reported no parts, so there is "
                           "nothing to write. Open the PCB and check "
                           "the editor is answering"),
            }

        # Pin counts come from the snapshot's separate pins list, which
        # is keyed by designator because a flat pad list would lose
        # which part each pad belongs to.
        pin_counts: dict[str, int] = {}
        for pin in reply.get("pins") or []:
            if not isinstance(pin, dict):
                continue
            owner = str(pin.get("designator") or "")
            if owner:
                pin_counts[owner] = pin_counts.get(owner, 0) + 1

        components = []
        excluded = 0
        unflagged = 0
        for part in parts:
            if not isinstance(part, dict):
                continue
            in_bom = part.get("addIntoBom")
            if in_bom is False and not include_excluded:
                excluded += 1
                continue
            if not isinstance(in_bom, bool):
                unflagged += 1
            designator = str(part.get("designator") or "")
            components.append({
                "designator": designator,
                "comment": part.get("value") or "",
                "footprint": part.get("footprint") or "",
                "lib_ref": part.get("device") or "",
                "pins": (part.get("pin_count")
                         if isinstance(part.get("pin_count"), int)
                         else pin_counts.get(designator, 0)),
            })

        html_str = render_bom_html(
            {"components": components, "count": len(components)},
            title=title)

        if output_path:
            target = Path(output_path)
        else:
            target = get_config().workspace_dir / "bom.html"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(html_str, encoding="utf-8")

        result = {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "source": source,
            "html_path": str(target),
            "components": len(components),
            "excluded_from_bom": excluded,
            "bytes": len(html_str),
        }
        if unflagged:
            # Not a failure, but the reader should know the flag was
            # missing rather than believing every part was checked.
            result["parts_without_bom_flag"] = unflagged
            result["note"] = (
                f"{unflagged} parts did not report whether they belong "
                f"on the BOM and were INCLUDED; check them before "
                f"ordering")
        return result

    @mcp.tool()
    async def easyeda_export_test_points(save_to: str = "") -> dict[str, Any]:
        """The test point list.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        """
        return _save_export(_call("export.test_points", timeout=120.0), save_to)

    @mcp.tool()
    async def easyeda_export_flying_probe(save_to: str = "") -> dict[str, Any]:
        """The flying probe test file.

        Electrical test for a run too small to justify a bed-of-nails
        fixture.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        
        """
        return _save_export(_call("export.flying_probe", timeout=120.0), save_to)

    @mcp.tool()
    async def easyeda_export_dsn(save_to: str = "") -> dict[str, Any]:
        """The board as a Specctra DSN file.

        The input format external autorouters take. The route comes back
        as a SES file, which the editor imports.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        
        """
        return _save_export(_call("export.dsn", timeout=180.0), save_to)

    @mcp.tool()
    async def easyeda_export_pcb_info(save_to: str = "") -> dict[str, Any]:
        """The board's fabrication parameters, as a file.

        Stackup, finish and the rest of what a quote needs, in the
        editor's own summary rather than one assembled here.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        
        """
        return _save_export(_call("export.pcb_info", timeout=120.0), save_to)

    @mcp.tool()
    async def easyeda_export_schematic_document(save_to: str = "") -> dict[str, Any]:
        """The schematic as a document file.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        """
        return _save_export(_call("export.schematic_document", timeout=180.0), save_to)

    @mcp.tool()
    async def easyeda_export_schematic_netlist(save_to: str = "") -> dict[str, Any]:
        """The netlist as the schematic editor generates it.

        Different from the PCB netlist export: this one is what the
        schematic says, which is the side to compare against when the
        two disagree.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        
        """
        return _save_export(_call("export.schematic_netlist", timeout=120.0), save_to)

    return {k: v for k, v in locals().items() if callable(v)}
