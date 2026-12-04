# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Drawing

Part of the generic tools; see the package docstring.
"""

from __future__ import annotations

import asyncio
from typing import Any

from ...bridge import get_bridge
from ...scope import to_wire as scope_to_wire
from ...units import format_length
from ..library import _mils
from . import POWER_PORT_STYLES


def register(mcp):
    """Register these 16 generic tools."""

    @mcp.tool()
    async def sch_place_comment(
        text: str, x: float, y: float, document: str = ""
    ) -> dict[str, Any]:
        """Post an Altium 365 review comment at a point on a schematic.

        A comment is kept only on a project saved to an Altium 365
        Workspace. On a local project it is placed but stays unsaved, and
        closing the project asks "Save To Workspace" (Yes moves the
        project into the Workspace, No drops the comment). A free sheet
        offers no comment at all. There is no API for comments, so this
        drives the interface: Place > Comment, Jump To Location to the
        point, then the popup's text box and Post. It brings Altium to the
        front and leaves the view zoomed in on the point.

        Args:
            text: The comment.
            x, y: The point on the sheet, in mils.
            document: The schematic's full path. Empty uses the focused
                document, which must be a schematic.

        Returns:
            ``ok``, ``posted``, ``document``, ``x``, ``y`` and ``kept``
            (where the comment is stored); or ``ok: False`` with
            ``reason`` and, when Altium refused, ``altium`` with its
            message. The posted text is not read back: the Comments and
            Tasks panel cannot be read.
        """
        # Here and not with the interface tools, which send no bridge
        # command: this one focuses its document through the bridge first.
        import os

        from ...bridge.exceptions import AltiumError
        from ...ui import comments, menu, uia
        from ..uiauto import _altium_pid

        if not str(text or "").strip():
            return {"ok": False, "reason": "text is empty; Altium posts no empty comment"}
        pid, problem = _altium_pid()
        if problem is not None:
            return problem
        if not uia.available() or not menu.available():
            return {
                "ok": False,
                "reason": ("placing a comment needs UI Automation, pywin32 and comtypes"),
            }

        bridge = get_bridge()
        if document:
            try:
                await bridge.send_command_async(
                    "application.set_active_document", {"file_path": document}
                )
            except AltiumError as exc:
                # A project's sheet can be listed but not loaded yet; open
                # it as app_set_active_document does.
                if "not loaded" not in str(exc).lower() or not os.path.isfile(document):
                    raise
                await bridge.send_command_async(
                    "application.run_process",
                    {
                        "process_name": "WorkspaceManager:OpenObject",
                        "parameters": f"ObjectKind=Document|FileName={document}",
                    },
                )
                await bridge.send_command_async(
                    "application.set_active_document", {"file_path": document}
                )
        active = await bridge.send_command_async("application.get_active_document", {}) or {}
        path = str(active.get("file_path") or "")
        kind = str(active.get("document_kind") or "").upper()
        if kind not in ("SCH", "SCHDOC") and not path.lower().endswith(".schdoc"):
            return {
                "ok": False,
                "document": path,
                "reason": (
                    f"the focused document is {kind or 'none'}, not a schematic. "
                    f"Pass document= with the sheet's path"
                ),
            }
        if not menu.bring_to_front(pid):
            return {"ok": False, "reason": "could not focus Altium"}

        loop = asyncio.get_running_loop()
        out = await loop.run_in_executor(
            None, lambda: comments.place(pid, float(x), float(y), str(text))
        )
        out["document"] = path
        return out

    @mcp.tool()
    async def sch_stub_pins(
        stub_length_mils: float = 100,
        only_designators: list[str] | None = None,
    ) -> dict[str, Any]:
        """Draw a short wire stub + net label on every unconnected schematic pin.

        Each floating pin (as `proj_get_unconnected_pins` finds them) gets
        a wire out from its end and a net label "<designator>_<pin_number>",
        so ERC reports it as a named single-pin net.

        Args:
            stub_length_mils: Length of each stub wire in mils (default 100)
            only_designators: If given, only stub pins on these components

        Returns:
            Dictionary with "stubbed" and "failed" counts, plus the pin list
            that was acted on
        """
        bridge = get_bridge()
        floating = await bridge.send_command_async("generic.get_unconnected_pins", {}, timeout=60.0)
        pins = floating.get("unconnected_pins", []) if isinstance(floating, dict) else []
        if only_designators:
            wanted = {d.upper() for d in only_designators}
            pins = [p for p in pins if str(p.get("designator", "")).upper() in wanted]
        if not pins:
            return {"stubbed": 0, "failed": 0, "pins": [], "note": "no unconnected pins found"}

        records = []
        for p in pins:
            desig = str(p.get("designator", "")).strip()
            pin_num = str(p.get("pin_number", "")).strip()
            if not desig or not pin_num:
                continue
            label = f"{desig}_{pin_num}"
            records.append(f"{desig},{pin_num},{label}")

        result = await bridge.send_command_async(
            "generic.stub_pins",
            {"pins": "|".join(records), "stub_length_mils": _mils(stub_length_mils)},
            timeout=120.0,
        )
        if isinstance(result, dict):
            result["pins"] = records
        return result

    @mcp.tool()
    async def sch_place_rectangle(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        solid: bool = False,
        line_width: int = 1,
    ) -> dict[str, Any]:
        """Place a rectangle shape on the active schematic (decorative only).

        Args:
            x1, y1, x2, y2: Opposite corners in mils
            solid: Fill the rectangle (default False = outline only)
            line_width: 1 (small), 2 (medium), 3 (large)

        Returns:
            Dictionary confirming rectangle placement
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_rectangle",
            {
                "x1": str(x1),
                "y1": str(y1),
                "x2": str(x2),
                "y2": str(y2),
                "solid": "true" if solid else "false",
                "line_width": str(line_width),
            },
        )
        return result

    @mcp.tool()
    async def sch_place_line(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        line_width: int = 1,
    ) -> dict[str, Any]:
        """Place a decorative line on the active schematic.

        This is a graphic line, not a signal wire. Use `sch_place_wires`
        for electrical connections. Use this for hand-drawn borders,
        arrows, diagram overlays.

        Args:
            x1, y1, x2, y2: Endpoints in mils
            line_width: 1 (small), 2 (medium), 3 (large)

        Returns:
            Dictionary confirming line placement
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_line",
            {
                "x1": str(x1),
                "y1": str(y1),
                "x2": str(x2),
                "y2": str(y2),
                "line_width": str(line_width),
            },
        )
        return result

    @mcp.tool()
    async def sch_place_note(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        text: str,
    ) -> dict[str, Any]:
        """Place a text-box note on the active schematic.


        Args:
            x1, y1, x2, y2: Note box corners in mils
            text: Note content

        Returns:
            Dictionary confirming note placement
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_note",
            {
                "x1": str(x1),
                "y1": str(y1),
                "x2": str(x2),
                "y2": str(y2),
                "text": text,
            },
        )
        return result

    @mcp.tool()
    async def sch_autoposition_labels(
        names: list[str] | None = None,
        method: str = "rotate",
    ) -> dict[str, Any]:
        """Put part designators and comments, and sheet-symbol names and file
        names, back where Altium positions them, on the active schematic.

        For labels left at the sheet origin (the bottom-left corner) or
        anywhere odd after a scripted placement. Each label's auto-position
        is turned back on and Altium is made to position it, as rotating a
        part and rotating it back does by hand. A label moved on purpose
        (obj_modify Designator.Location.X) loses that position.

        Args:
            names: Designators and sheet names to fix; none means every
                part and sheet symbol on the sheet.
            method: What makes Altium reposition: "rotate" (90 degrees and
                back), "move" (one grid step and back) or "modify" (an
                edit with no change).

        Returns:
            ``count`` and per object ``name``, ``kind``, ``location`` and
            every label ``before`` and ``after`` (x, y in mils and
            autoposition).
        """
        names = [str(n).strip() for n in (names or []) if str(n).strip()]
        bad = [n for n in names if "|" in n]
        if bad:
            return {"ok": False, "reason": f"a name cannot contain '|': {bad}"}
        if method not in ("rotate", "move", "modify"):
            return {"ok": False, "reason": "method is rotate, move or modify"}
        return await get_bridge().send_command_async(
            "generic.autoposition_labels", {"names": "|".join(names), "method": method}
        )

    @mcp.tool()
    async def sch_place_bus_entry(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
    ) -> dict[str, Any]:
        """Place a bus entry (45 degree stub) connecting a wire to a bus.

        Bus entries are the angled stubs that tap a single-signal wire
        off a bus line. Start point should sit on the bus; end point
        should sit on the wire (both usually at 45 degrees offset).

        Args:
            x1, y1: Start coordinates in mils (typically on the bus)
            x2, y2: End coordinates in mils (typically on the wire)

        Returns:
            Dictionary confirming bus entry placement
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_bus_entry",
            {"x1": str(x1), "y1": str(y1), "x2": str(x2), "y2": str(y2)},
        )
        return result

    @mcp.tool()
    async def sch_place_bus(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
    ) -> dict[str, Any]:
        """Place a bus segment between two XY coordinates on the active schematic.

        Name it with a net label in bus syntax (DATA[0..7]), then add bus
        entries and wires.

        Args:
            x1: Start X coordinate in mils
            y1: Start Y coordinate in mils
            x2: End X coordinate in mils
            y2: End Y coordinate in mils

        Returns:
            Dictionary confirming bus placement with coordinates
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_bus",
            {"x1": str(x1), "y1": str(y1), "x2": str(x2), "y2": str(y2)},
        )
        return result

    @mcp.tool()
    async def sch_place_net_label(
        text: str,
        x: float,
        y: float,
        orientation: int = 0,
    ) -> dict[str, Any]:
        """Place a net label at coordinates on the active schematic.

        The label takes the font most of the sheet's net labels use, and
        Altium's native net-label maroon (Color 128) always.

        Args:
            text: Net name for the label (e.g., "VCC", "GND", "SDA")
            x: X coordinate in mils
            y: Y coordinate in mils
            orientation: Label rotation (0=0deg, 1=90deg, 2=180deg, 3=270deg)

        Returns:
            Dictionary confirming placement
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_net_label",
            {
                "text": text,
                "x": str(x),
                "y": str(y),
                "orientation": str(orientation),
            },
        )
        return result

    @mcp.tool()
    async def sch_place_port(
        name: str,
        x: float,
        y: float,
        style: str = "right",
        io_type: str = "bidirectional",
        width: float = 0,
        font_id: int = 0,
    ) -> dict[str, Any]:
        """Place a port on the active schematic for inter-sheet connectivity.

        Args:
            name: Port name (maps to net name)
            x: X coordinate in mils
            y: Y coordinate in mils
            style: The port's axis: "horizontal" (also "none", "left",
                "right", "left_right") or "vertical" (also "top",
                "bottom"). Altium keeps only the axis; the arrows follow
                io_type and the end that is wired.
            io_type: I/O direction, "unspecified", "output", "input", "bidirectional"
            width: Port length in mils. Auto-size is turned off so it
                holds; 0 leaves the port sizing itself to its name.
            font_id: The port's font. 0 takes the font the sheet's ports
                already use, else its net labels' font.

        Returns:
            ``font_id``, ``width`` and ``auto_size`` read back.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_port",
            {
                "name": name,
                "x": _mils(x),
                "y": _mils(y),
                "style": style,
                "io_type": io_type,
                "width": _mils(width),
                "font_id": str(int(font_id)),
            },
        )
        return result

    @mcp.tool()
    async def sch_tidy_port_references(
        sheet_path: str,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Move each port's cross-reference off its wire, to the free end.

        A port moved without its wire keeps its "Sheet[zone]" reference on
        the wired end, over the wire. Each reference goes 20 mil past the
        free end. Vertical ports are ``skipped``. The sheet is not saved.

        Args:
            sheet_path: The .SchDoc.
            dry_run: True (default) only lists what would move.

        Returns:
            ``to_move`` (port, which end is wired and how that was decided,
            x and justification now and new), ``already_right``,
            ``skipped`` (with why), ``orphan_references``; once written
            ``moved`` and ``not_moved``.
        """
        from ...design.port_reference_side import place_references

        bridge = get_bridge()
        scope = scope_to_wire(f"doc:{sheet_path}")

        async def query(kind: str, fields: str, where: str = "") -> list:
            reply = await bridge.send_command_async(
                "generic.query_objects",
                {"scope": scope, "object_type": kind, "filter": where, "properties": fields},
            )
            return (reply.get("objects") or []) if isinstance(reply, dict) else []

        ports = await query("ePort", "Name,Location.X,Location.Y,Width,Style,ConnectedEnd")
        references = await query(
            "eParameter", "Name,Text,Location.X,Location.Y,Justification", "Name=CrossRef"
        )
        result = place_references(
            ports,
            await query("eWire", "Vertices"),
            references,
            await query("ePin", "ConnectionX,ConnectionY"),
        )
        result.update(
            sheet_path=sheet_path, dry_run=dry_run, ports=len(ports), references=len(references)
        )
        if not references:
            result["note"] = (
                "The sheet has no CrossRef parameters: Port Cross "
                "References is off, or the project was not compiled "
                "after turning it on."
            )
        if dry_run:
            return result
        moved: list[dict] = []
        not_moved: list[dict] = []
        for entry in result["to_move"]:
            reply = await bridge.send_command_async(
                "generic.modify_objects",
                {
                    "scope": scope,
                    "object_type": "eParameter",
                    "filter": "|".join(
                        [
                            "Name=CrossRef",
                            f"Location.X={_mils(entry['x'])}",
                            f"Location.Y={_mils(entry['y'])}",
                        ]
                    ),
                    "set": "|".join(
                        [
                            f"Location.X={_mils(entry['new_x'])}",
                            f"Justification={entry['new_justification']}",
                        ]
                    ),
                },
            )
            matched = reply.get("matched", 0) if isinstance(reply, dict) else 0
            (moved if matched == 1 else not_moved).append({"port": entry["port"], "reply": reply})
        result.update(moved=moved, not_moved=not_moved)
        return result

    @mcp.tool()
    async def sch_place_power_port(
        text: str,
        x: float,
        y: float,
        style: str = "circle",
        orientation: int = -1,
        font_id: int = 0,
    ) -> dict[str, Any]:
        """Place a power port symbol (VCC, GND, etc.) on the active schematic.

        Args:
            text: Net name for the power port (e.g., "VCC", "GND", "+3V3")
            x: X coordinate in mils
            y: Y coordinate in mils
            style: Symbol style:
                "circle", circle symbol (default, typical for VCC)
                "arrow", arrow symbol
                "bar", bar/line symbol
                "wave", wave symbol
                "gnd_power", power ground symbol
                "gnd_signal", signal ground symbol
                "gnd_earth", earth ground symbol
                Any other name is refused rather than drawn as a circle.
            orientation: which way the glyph points from the connection
                point: 0=right, 1=up, 2=left, 3=down. Leave at -1 to let
                the bridge decide by style: the three ground glyphs point
                down, the supply glyphs (circle, arrow, bar, wave) point up.
            font_id: The net name's font. 0 takes the font the sheet's
                power ports already use, else its net labels' font.

        Returns:
            The placement, with the ``font_id`` the power port got.
        """
        style = (style or "circle").strip().lower()
        if style not in POWER_PORT_STYLES:
            return {
                "success": False,
                "error": f"Unknown power port style {style!r}. Use one of: "
                + ", ".join(POWER_PORT_STYLES),
            }
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_power_port",
            {
                "text": text,
                "x": _mils(x),
                "y": _mils(y),
                "style": style,
                "orientation": str(int(orientation)),
                "font_id": str(int(font_id)),
            },
        )
        return result

    @mcp.tool()
    async def sch_place_junction(
        x: float,
        y: float,
    ) -> dict[str, Any]:
        """Place a MANUAL junction at coordinates on the active schematic.

        A T NEEDS NONE: Altium draws a junction itself where a wire ends
        on another. Use this only where two wires CROSS and must connect;
        a plain crossing is not a connection.

        Args:
            x: X coordinate in mils
            y: Y coordinate in mils

        Returns:
            Dictionary confirming placement with coordinates
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_junction",
            {"x": str(x), "y": str(y)},
        )
        return result

    @mcp.tool()
    async def sch_optimize_wires() -> dict[str, Any]:
        """Tidy the wires on the active sheet with Altium's own wire
        optimiser: wires that continue one another are joined and
        overlapping pieces trimmed. Connectivity is unchanged.

        Returns:
            ``sheet``, ``wires_before`` / ``wires_after`` and
            ``vertices_before`` / ``vertices_after``.
        """
        return await get_bridge().send_command_async("generic.optimize_wires", {})

    @mcp.tool()
    async def sch_place_image(
        image_path: str,
        x: float,
        y: float,
        width: float = 500,
        height: float = 500,
    ) -> dict[str, Any]:
        """Place an image/logo on the active schematic.

        Args:
            image_path: Full path to the image file (BMP, JPG, PNG, etc.)
            x: X coordinate in mils (bottom-left corner)
            y: Y coordinate in mils (bottom-left corner)
            width: Image width in mils (default 500)
            height: Image height in mils (default 500)

        Returns:
            Dictionary confirming placement with path and dimensions
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_image",
            {
                "image_path": image_path,
                "x": str(x),
                "y": str(y),
                "width": str(width),
                "height": str(height),
            },
        )
        return result

    @mcp.tool()
    async def sch_place_wires(
        wires: list[dict[str, float]],
    ) -> dict[str, Any]:
        """Place MANY wire segments on the active schematic in ONE call.

        NOT THE WAY TO WIRE A SHEET: sch_draw_template draws a whole
        block from a template, with the pin ends worked out and the
        wiring checked. Use this for a few segments on an existing sheet.

        Args:
            wires: List of wire dicts, each with x1, y1, x2, y2 in mils.
                Fractions are kept, so a pin end on a metric grid
                (30905.45) is met exactly.

        Returns:
            Dict with placed, failed, total counts.
        """
        op_strs: list[str] = []
        for w in wires:
            op_strs.append(
                f"x1={format_length(w.get('x1', 0))};y1={format_length(w.get('y1', 0))};"
                f"x2={format_length(w.get('x2', 0))};y2={format_length(w.get('y2', 0))}"
            )
        if not op_strs:
            return {"error": "No wires provided", "placed": 0}

        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.place_wires",
            {"wires": "~~".join(op_strs)},
        )
