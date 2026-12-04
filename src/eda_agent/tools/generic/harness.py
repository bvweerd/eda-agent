# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Harnesses, blankets, directives and other net-scoping objects.

Part of the generic tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any

from ...bridge import get_bridge
from ...units import format_length
from . import directive_parameter_fields


def register(mcp):
    """Register these 15 generic tools."""

    @mcp.tool()
    async def sch_reload_document(file_path: str, save: bool = True) -> dict[str, Any]:
        """Save, close and reopen one schematic sheet, then recompile its
        project, so nets and ERC are compiled from the sheet as it is.

        A recompile alone can keep what the sheet no longer holds: a
        deleted net label still naming its net, a changed sub-part still
        compiled as the old one. A harness wiring diagram links its wires
        to pins and splices only when it loads, so it takes the same step.

        Args:
            file_path: The open .SchDoc or .WirDoc.
            save: Write it first; ``saved`` is measured on disk. False
                closes without writing, and a sheet Altium reads as
                modified is refused untouched; an edit Altium did not flag
                is lost.

        Returns:
            ``file_path``, ``saved``, ``closed``, ``reopened`` and
            ``recompile`` (its compile ticks); ``ok`` false with ``stage``
            and ``reason`` at the first step that did not take, the sheet
            left open when it fails before the close.
        """
        return await _reload_sheet(file_path, save)

    async def _reload_sheet(file_path: str, save: bool) -> dict[str, Any]:
        from ...bridge.reopen import save_close_reopen

        path = file_path.strip()
        if not path.lower().endswith((".schdoc", ".wirdoc")):
            return {"ok": False, "reason": "file_path is a .SchDoc or .WirDoc"}
        bridge = get_bridge()
        out = await save_close_reopen(bridge, path, save)
        if not out["ok"]:
            return out
        out["recompile"] = await bridge.send_command_async(
            "project.force_recompile", {}, timeout=120.0
        )
        return out

    @mcp.tool()
    async def sch_add_directive(
        x: float,
        y: float,
        param_name: str = "",
        param_value: str = "",
        parameters: dict[str, str] | None = None,
        style: int | None = None,
        orientation: int | None = None,
        parameter_list: list[dict[str, Any]] | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        """Place a directive ON a wire of the active schematic; its
        parameters (e.g. NetClass=PWR) go to that net. For an area, use
        sch_place_blanket.

        Args:
            x, y: Location in mils.
            param_name, param_value: One parameter.
            parameters: Several, e.g. {"NetClass": "PWR", "Width": "20"}.
            style: Altium's Style integer.
            orientation: Quarter turns, 0 to 3.
            parameter_list: Instead of parameters: [{"name", "value",
                "hidden"}, ...] in order; names may repeat, values may
                hold '=' and '|'. {"rule": {"RULEKIND": "Length", ...}}
                instead of a value makes a Rule parameter.
            name: The directive's own name (default: its first parameter's).

        Returns:
            The ``directive`` read back, each parameter with ``hidden``.
        """
        fields, error = directive_parameter_fields(parameter_list, name)
        if error:
            return {"ok": False, "reason": error}
        params = dict(parameters or {})
        if parameter_list is not None and (params or param_name):
            return {
                "ok": False,
                "reason": "give parameter_list or param_name / parameters, not both",
            }
        if not params and param_name:
            params = {param_name: param_value}
        if parameter_list is None and (
            not params or any(not k or any(c in f"{k}{v}" for c in "|=") for k, v in params.items())
        ):
            return {
                "ok": False,
                "reason": "give param_name, parameters or "
                "parameter_list; in param_name / parameters a name is "
                "non-empty and neither may contain '|' or '=' (use "
                "parameter_list for those, and for a Rule)",
            }
        if orientation is not None and orientation not in (0, 1, 2, 3):
            return {"ok": False, "reason": "orientation is 0, 1, 2 or 3"}
        args = {
            "x": str(x),
            "y": str(y),
            "param_name": param_name,
            "param_value": param_value,
            "parameters": "|".join(f"{k}={v}" for k, v in params.items()),
            **fields,
        }
        if style is not None:
            args["style"] = str(int(style))
        if orientation is not None:
            args["orientation"] = str(orientation)
        return await get_bridge().send_command_async("generic.place_directive", args)

    @mcp.tool()
    async def sch_get_directives() -> dict[str, Any]:
        """Enumerate parameter-set directives on the active schematic sheet.

        Each with its location and the parameters it carries, including
        the directives held inside blankets (sch_get_blankets lists the
        blankets themselves and the nets they cover).

        Returns:
            Dictionary with ``directives`` array, each entry has
            ``name``, ``x``, ``y``, ``owner`` ("sheet", or "blanket" for
            one held inside a blanket) and a ``parameters`` list of
            ``{name, value, hidden}`` objects, plus ``count`` and
            ``in_blankets``.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("generic.get_directives", {})
        return result

    @mcp.tool()
    async def sch_place_blanket(
        vertices: list[list[float]],
        parameters: dict[str, str] | None = None,
        directive_x: float | None = None,
        directive_y: float | None = None,
        line_style: int | None = None,
        collapsed: bool | None = None,
        color: int | None = None,
        area_color: int | None = None,
        parameter_list: list[dict[str, Any]] | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        """Place a blanket on the active schematic: a polygon whose directive
        applies to every net it encloses (a net class, a differential pair,
        No ERC over an area).

        Args:
            vertices: Outline as [[x, y], ...] in mils, at least 3 points.
            parameters: The directive's parameters, e.g. {"NetClass": "PWR"}.
                Omit for a bare blanket.
            parameter_list: Instead of parameters: [{"name", "value",
                "hidden"}, ...] in order; names may repeat, values may
                hold '=' and '|'. {"rule": {"RULEKIND": "Length", ...}}
                instead of a value makes a Rule parameter.
            name: The directive's own name (default: its first parameter's).
            directive_x, directive_y: Where the directive sits, in mils.
                Default: the first vertex, on the outline, which is where
                Altium reads a blanket's directive from.
            line_style: Outline style, as Altium's integer.
            collapsed: Draw the blanket collapsed.
            color, area_color: Border and fill, Altium's BGR integers;
                omitted, the user's blanket defaults. The fill is always
                see-through: the blanket is drawn above what it encloses
                (sch_set_draw_order sends it back), and Altium keeps no
                opaque blanket fill on save.

        Reshape: obj_modify eBlanket "Vertices=x1,y1,x2,y2,...".
        Coverage: sch_get_blankets after a compile.

        Returns:
            ``vertices``, ``color``, ``area_color``, ``transparent``,
            ``line_style`` and the ``directive`` read back.
        """
        if not vertices or len(vertices) < 3 or any(len(v) != 2 for v in vertices):
            return {
                "success": False,
                "error": {
                    "code": "INVALID_PARAMS",
                    "message": "vertices must be at least 3 [x, y] points in mils. "
                    "Nothing was placed.",
                },
            }
        fields, error = directive_parameter_fields(parameter_list, name)
        if not error and parameter_list is not None and parameters:
            error = "give parameter_list or parameters, not both"
        if not error and name is not None and not parameters and parameter_list is None:
            error = "name needs parameters or parameter_list"
        if error:
            return {
                "success": False,
                "error": {"code": "INVALID_PARAMS", "message": f"{error}. Nothing was placed."},
            }
        for pname, value in (parameters or {}).items():
            if not pname or any(c in f"{pname}{value}" for c in "|="):
                return {
                    "success": False,
                    "error": {
                        "code": "INVALID_PARAMS",
                        "message": f"parameter {pname!r}={value!r}: a name must be "
                        "non-empty, and neither may contain '|' or '=' "
                        "(use parameter_list for those, and for a Rule). "
                        "Nothing was placed.",
                    },
                }
        args: dict[str, Any] = {
            "vertices": ",".join(f"{float(x):g},{float(y):g}" for x, y in vertices),
            "parameters": "|".join(f"{k}={v}" for k, v in (parameters or {}).items()),
            **fields,
        }
        if directive_x is not None:
            args["directive_x"] = f"{float(directive_x):g}"
        if directive_y is not None:
            args["directive_y"] = f"{float(directive_y):g}"
        if line_style is not None:
            args["line_style"] = str(int(line_style))
        if collapsed is not None:
            args["collapsed"] = "true" if collapsed else "false"
        if color is not None:
            args["color"] = str(int(color))
        if area_color is not None:
            args["area_color"] = str(int(area_color))
        bridge = get_bridge()
        return await bridge.send_command_async("generic.place_blanket", args)

    @mcp.tool()
    async def sch_place_compile_mask(
        x1: float, y1: float, x2: float, y2: float, collapsed: bool | None = None
    ) -> dict[str, Any]:
        """Place a compile mask on the active schematic: what it encloses
        is left out of the compile, netlist and ERC.

        Args:
            x1, y1, x2, y2: Corners in mils.
            collapsed: Draw it collapsed.
        """
        args = {
            "x1": f"{float(x1):g}",
            "y1": f"{float(y1):g}",
            "x2": f"{float(x2):g}",
            "y2": f"{float(y2):g}",
        }
        if collapsed is not None:
            args["collapsed"] = "true" if collapsed else "false"
        return await get_bridge().send_command_async("generic.place_compile_mask", args)

    @mcp.tool()
    async def sch_place_harness_connectors(
        connectors: list[dict[str, Any]],
        document_path: str = "",
    ) -> dict[str, Any]:
        """Put library parts on a harness wiring diagram as harness connectors.

        A part placed with sch_place_components lands on a .WirDoc as a
        plain component that harness wires cannot attach to. This copies
        the part into a harness connector instead: its graphics and models
        as drawn in the library, each pin as a harness pin, its designator
        and comment where the library puts them. The reply gives each
        pin's end, the point a harness wire must start or finish on.

        Args:
            connectors: [{lib_reference, library_path (.SchLib), designator,
                x, y (mils), rotation (0, 90, 180 or 270)}].
            document_path: The open .WirDoc. Empty uses the document in
                front. Anything other than a wiring diagram is refused.

        Returns:
            ``placed``, ``failed``, ``total`` and ``connectors`` [{designator,
            lib_reference, placed, problem, pin_ends [{pin, name, x, y}]}].
        """
        ops: list[str] = []
        for c in connectors:
            ref = str(c.get("lib_reference", "")).strip()
            lib = str(c.get("library_path", "")).strip()
            rotation = int(c.get("rotation", 0) or 0)
            if not ref or not lib:
                return {
                    "ok": False,
                    "reason": "each connector needs lib_reference and library_path",
                }
            if rotation not in (0, 90, 180, 270):
                return {"ok": False, "reason": "rotation is 0, 90, 180 or 270"}
            if any(";" in v or "~~" in v for v in (ref, lib, str(c.get("designator", "")))):
                return {"ok": False, "reason": "names and paths cannot hold ';' or '~~'"}
            ops.append(
                f"lib_reference={ref};library_path={lib};"
                f"designator={str(c.get('designator', '')).strip()};"
                f"x={float(c.get('x', 0)):g};y={float(c.get('y', 0)):g};"
                f"rotation={rotation}"
            )
        if not ops:
            return {"ok": False, "reason": "connectors is empty"}
        params = {"connectors": "~~".join(ops)}
        if document_path.strip():
            params["path"] = document_path.strip()
        return await get_bridge().send_command_async("generic.place_harness_connectors", params)

    @mcp.tool()
    async def sch_place_harness_wires(
        document_path: str,
        wires: list[dict[str, Any]] | None = None,
        splices: list[dict[str, Any]] | None = None,
        connect: bool = True,
    ) -> dict[str, Any]:
        """Draw harness wires and splices on a harness wiring diagram.

        A wire runs through its points; start and finish it on a pin end
        (from sch_place_harness_connectors) or on a splice. Altium links a
        wire's ends to what they touch only when the diagram loads, so with
        ``connect`` the diagram is saved, closed and reopened afterwards
        and each wire's ends are read back.

        Args:
            document_path: The open .WirDoc.
            wires: [{points [[x, y], ...] (mils, two or more), name ("W1"),
                colour ("#RRGGBB"), colour_name (the wire colour code,
                e.g. "RD")}].
            splices: [{x, y, name ("SPL1")}].
            connect: Save and reopen the diagram, then read the ends back
                (default True). False leaves the ends unlinked until the
                diagram is next opened.

        Returns:
            ``placed``, ``failed``, ``total``, ``items`` [{kind, name,
            placed, problem}] and, with ``connect``, ``reload`` and
            ``connections`` [{wire, end1, end2}], an end reading
            "pin:J1-1" or "splice:SPL1", empty when it touches nothing.
        """
        path = document_path.strip()
        if not path.lower().endswith(".wirdoc"):
            return {"ok": False, "reason": "document_path is a .WirDoc"}
        wire_ops: list[str] = []
        for w in wires or []:
            points = w.get("points") or []
            try:
                flat = ",".join(f"{float(x):g},{float(y):g}" for x, y in points)
            except (TypeError, ValueError):
                return {"ok": False, "reason": "points are [x, y] pairs"}
            if len(points) < 2:
                return {"ok": False, "reason": "a wire needs two points or more"}
            fields = [f"points={flat}"]
            for key in ("name", "colour", "colour_name"):
                value = str(w.get(key, "")).strip()
                if ";" in value or "~~" in value:
                    return {"ok": False, "reason": f"{key} cannot hold ';' or '~~'"}
                if value:
                    fields.append(f"{key}={value}")
            wire_ops.append(";".join(fields))
        splice_ops: list[str] = []
        for s in splices or []:
            name = str(s.get("name", "")).strip()
            if ";" in name or "~~" in name:
                return {"ok": False, "reason": "name cannot hold ';' or '~~'"}
            splice_ops.append(f"x={float(s.get('x', 0)):g};y={float(s.get('y', 0)):g};name={name}")
        if not wire_ops and not splice_ops:
            return {"ok": False, "reason": "give wires or splices"}
        bridge = get_bridge()
        out = await bridge.send_command_async(
            "generic.place_harness_wires",
            {"path": path, "wires": "~~".join(wire_ops), "splices": "~~".join(splice_ops)},
        )
        if not connect or not isinstance(out, dict) or not out.get("placed"):
            return out
        out["reload"] = await _reload_sheet(path, True)
        if not out["reload"].get("ok"):
            return out
        harness = await bridge.send_command_async("generic.get_harness", {"path": path})
        out["connections"] = [
            {"wire": w.get("name", ""), "end1": w.get("end1", ""), "end2": w.get("end2", "")}
            for w in (harness or {}).get("wires", [])
        ]
        return out

    @mcp.tool()
    async def sch_get_harness(document_path: str = "", limit: int = 500) -> dict[str, Any]:
        """Read a harness wiring diagram (.WirDoc): every wire and what it joins.

        Lists the harness objects by kind and name (components, pins such
        as "P1-1", splices, cables, twists, shields, wire labels,
        no-connects) and each wire with its points, its colours, what its
        two ends meet and the splices, labels, shields, twists and cables
        it belongs to. Objects Altium names only by position (twists,
        shields) get one running number in document order: "shield1",
        "twist2".

        Args:
            document_path: The open .WirDoc. Empty reads the document in
                front.
            limit: The most wires to list (default 500).

        Returns:
            ``document``, ``wire_count``, ``wires_listed``, ``truncated``,
            ``objects`` [{kind, name}] and ``wires`` [{name, points (mils),
            colours (primary, secondary, tertiary, border names and the
            same as #RRGGBB), end1, end2 ("pin:P1-1", "splice:SPL1",
            "no_connect:Nc1", empty when unconnected), splices, labels,
            shields, twists, cables}].
        """
        if limit < 1:
            return {"ok": False, "reason": "limit is 1 or more"}
        params = {"limit": str(int(limit))}
        if document_path.strip():
            params["path"] = document_path.strip()
        return await get_bridge().send_command_async("generic.get_harness", params)

    @mcp.tool()
    async def sch_get_blankets() -> dict[str, Any]:
        """List the blankets on the active schematic sheet.

        Returns:
            ``blankets``: each with ``vertices`` ("x,y;x,y;..." in mils), its
            box (x1, y1, x2, y2), ``line_style``, ``collapsed`` and the
            ``directives`` inside it or on its edge (``owner`` "blanket" or
            "sheet").
            ``coverage``: per blanket, from the last compile, the ``nets``
            and ``sheet_symbols`` it covers. ``compiled`` false: the sheet
            is not in the focused project.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("generic.get_blankets", {})

    @mcp.tool()
    async def sch_get_constraint_groups() -> dict[str, Any]:
        """Enumerate IDocument.DM_ConstraintGroups on the active schematic.

        FPGA-style pin and timing constraints attached to the document.

        Returns:
            Dict with groups (list of {target_kind, target_id,
            constraint_count, constraints[{kind, data}, ...]}) and count.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("generic.get_constraint_groups", {})

    @mcp.tool()
    async def sch_place_harness_connector(
        x: float,
        y: float,
        width: float = 500,
        height: float = 800,
        harness_type: str = "",
        entries: list[str] | None = None,
        entry_side: str = "left",
        entry_pitch: float = 100,
    ) -> dict[str, Any]:
        """Place a harness connector on the active schematic sheet, with
        its entries.

        Draw the signal harness from it with sch_place_signal_harness.
        Move a placed one with obj_modify Location.X / Location.Y on
        eHarnessConnector: its entries go with it. eHarnessEntry and
        eSignalHarness are obj_query / obj_delete types.

        Args:
            x, y: Top-left corner in mils; the body hangs below it.
            width, height: Connector rectangle size in mils.
            harness_type: Named harness type (optional).
            entries: Entry names, top to bottom (e.g. ["USB+", "USB-"]).
            entry_side: "left", "right", "top" or "bottom".
            entry_pitch: mils from the top to the first entry and between
                entries; keep the height long enough for them.

        Returns:
            Dict with success, x, y, width, height, harness_type,
            ``entries`` as read back and ``entries_placed`` (those at the
            side and distance asked).
        """
        side = (entry_side or "left").strip().lower()
        if side not in ("left", "right", "top", "bottom"):
            return {
                "ok": False,
                "success": False,
                "reason": "entry_side is left, right, top or bottom",
            }
        names = [str(n).strip() for n in (entries or []) if str(n).strip()]
        if any(";" in n for n in names):
            return {"ok": False, "success": False, "reason": "an entry name cannot hold ';'"}
        if entry_pitch <= 0:
            return {"ok": False, "success": False, "reason": "entry_pitch must be above 0"}
        bridge = get_bridge()
        params: dict[str, Any] = {
            "x": str(x),
            "y": str(y),
            "width": str(width),
            "height": str(height),
        }
        if harness_type:
            params["harness_type"] = harness_type
        if names:
            params["entries"] = ";".join(names)
            params["entry_side"] = side
            params["entry_pitch"] = format_length(entry_pitch)
        return await bridge.send_command_async("generic.place_harness_connector", params)

    @mcp.tool()
    async def sch_place_signal_harness(
        vertices: list[list[float]],
    ) -> dict[str, Any]:
        """Draw a signal harness on the active sheet: the thick line that
        carries a harness from a harness connector or harness port to a
        sheet entry. Its ends must meet those objects' connection points.

        Args:
            vertices: [[x, y], ...] in mils, two points or more.

        Returns:
            ``success`` (every vertex read back), ``vertices``, ``asked``.
        """
        points = []
        for v in vertices or []:
            if not isinstance(v, (list, tuple)) or len(v) != 2:
                return {"ok": False, "success": False, "reason": "each vertex is [x, y] in mils"}
            points.append(f"{format_length(v[0])},{format_length(v[1])}")
        if len(points) < 2:
            return {
                "ok": False,
                "success": False,
                "reason": "a signal harness needs two points or more",
            }
        return await get_bridge().send_command_async(
            "generic.place_signal_harness", {"vertices": ",".join(points)}
        )

    @mcp.tool()
    async def sch_place_cross_sheet_connector(
        x: float,
        y: float,
        net: str = "",
        side: str = "",
    ) -> dict[str, Any]:
        """Place a cross-sheet connector (off-sheet port) on the active sheet.

        Connects to the same net name on another sheet.

        Args:
            x, y: Connector location in mils.
            net: Net name the connector binds to.
            side: "left" or "right" orientation (optional).

        Returns:
            Dict with success, x, y, net.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"x": str(x), "y": str(y)}
        if net:
            params["net"] = net
        if side:
            params["side"] = side
        return await bridge.send_command_async("generic.place_cross_sheet_connector", params)

    @mcp.tool()
    async def sch_set_net_tie(
        designator: str,
        mode: str = "nobom",
    ) -> dict[str, Any]:
        """Mark a placed schematic component as a net tie.

        Joins the nets on its pins while keeping them separate nets, so
        ERC and DRC accept the join. Sets the part's ComponentKind.

        Args:
            designator: Component to convert (e.g. "NT1").
            mode: "nobom" (default, hidden from BOM, kept through sync) or
                "bom" (appears in the BOM).

        Returns:
            {"designator", "component_kind"} or NOT_FOUND.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.set_net_tie",
            {"designator": designator, "mode": mode},
        )

    @mcp.tool()
    async def sch_place_probe(
        x: float,
        y: float,
        net_name: str = "",
        probe_method: str = "probed_nets_only",
        name: str = "",
    ) -> dict[str, Any]:
        """Place a simulation voltage probe on the active schematic.

        The probe measures the voltage of the net under it, so place it
        on a wire. It is the probe Altium's Place > Probes > Voltage
        makes: a simulation run reports and plots it, and
        sim_get_probes lists it with the node it resolved to.

        Args:
            x, y: Probe location in mils, on a wire.
            net_name: Echoed back; the net comes from the wire.
            probe_method: Echoed back.
            name: A name shown instead of the net's (ProbeCustomName).

        Returns:
            Dict with success, x, y, net_name, name, measures.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.place_probe",
            {
                "x": str(x),
                "y": str(y),
                "net_name": net_name,
                "probe_method": probe_method,
                "name": name,
            },
        )
