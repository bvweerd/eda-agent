# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Inspection

Part of the project tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any, Optional

from ...bridge import get_bridge
from ..bulk_hints import BulkHintTracker
from ..datasheet_hints import tag_response
from . import (
    _NO_NET_COLOR,
    OWN_TEXT,
    _rows,
    hierarchy_problems,
    name_entries,
    own_texts,
)


def register(mcp):
    """Register these 18 project tools."""

    @mcp.tool()
    async def proj_get_nets(
        component: str = "",
        net_name: str = "",
        project_path: Optional[str] = None,
        limit: int = 500,
        force_recompile: bool = False,
    ) -> dict[str, Any]:
        """Get net-to-pin connectivity from the compiled project netlist.

        For more than one component or net, do NOT loop: call once with
        no filters (raise ``limit``) and slice locally. Each call
        compiles the project, about 700 ms.

        Args:
            component: Filter by component designator. Empty = all.
            net_name: Filter by net name; * and ? match any run and
                one character (SD*), case ignored. Empty = all.
            project_path: Optional project path. If None, uses active.
            limit: Max pin records (default 500); 0 lists every pin.
            force_recompile: Save this project's edited sheets (nothing
                else) and recompile from scratch
                (5-10 s more), for a netlist that is surely fresh, e.g.
                after the user edited sheets. ``proj_get_compile_freshness``
                tells whether any doc is dirty.

        Returns:
            Dict with "pins", "count", "limit", "limit_hit" (true when
            the list stopped at ``limit`` with pins left over) and
            "skipped_nil" (entries Altium returned empty).
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"limit": str(limit)}
        if component:
            params["component"] = component
        pattern = net_name if any(c in net_name for c in "*?") else ""
        if pattern:
            # Matched here, on every pin Altium lists; only the matches
            # come back.
            params["limit"] = "0"
        elif net_name:
            params["net_name"] = net_name
        if project_path:
            params["project_path"] = project_path
        if force_recompile:
            # Project.pas ForceRecompileIfRequested reads
            # "force_recompile". Sent under the tool's own name this
            # matched nothing, so the flag was dead and a caller who
            # asked for fresh data got the cached compile instead.
            params["force_recompile"] = "true"
        result = await bridge.send_command_async("project.get_nets", params)
        if pattern and isinstance(result, dict) and isinstance(result.get("pins"), list):
            from fnmatch import fnmatchcase
            want = pattern.upper()
            pins = [p for p in result["pins"] if isinstance(p, dict)
                    and fnmatchcase(str(p.get("net") or p.get("net_name") or "").upper(), want)]
            hit = bool(limit) and len(pins) > limit
            result.update(pins=pins[:limit] if limit else pins,
                          count=min(len(pins), limit) if limit else len(pins),
                          limit=limit, limit_hit=hit, net_pattern=pattern)
        hint = BulkHintTracker.record_and_hint("proj_get_nets")
        if hint and isinstance(result, dict):
            result["_hint_bulk"] = hint
        return result

    @mcp.tool()
    async def proj_get_component_info(
        designator: str,
        project_path: Optional[str] = None,
        with_pin_nets: bool = True,
        with_parameters: bool = True,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        """Get full information about one placed component.

        Pin nets need a project compile (30-60 s on a large project);
        with_pin_nets=False answers in under a second.

        DATASHEET DISCIPLINE: parameters and comment are not
        authoritative; fetch the datasheet before stating pin functions
        or ratings.

        Args:
            designator: e.g. "U1".
            project_path: Project (default: the active one).
            with_pin_nets: Compile and give each pin's net (default True).
            with_parameters: Include parameters (default True).
            timeout: Poll timeout in seconds (raise to ~90 with pin nets
                on large projects).

        Returns:
            designator, comment, footprint, lib_ref, sheet, ``pins``
            [{pin, name, net?}], ``parameters`` when asked, and
            ``_datasheet_guidance``.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"designator": designator}
        if project_path:
            params["project_path"] = project_path
        if not with_pin_nets:
            params["with_pin_nets"] = "false"
        if not with_parameters:
            params["with_parameters"] = "false"
        result = await bridge.send_command_async(
            "project.get_component_info", params, timeout=timeout,
        )
        hint = BulkHintTracker.record_and_hint("proj_get_component_info")
        if hint and isinstance(result, dict):
            result["_hint_bulk"] = hint
        if isinstance(result, dict):
            mfr = str(
                result.get("parameters", {}).get("Manufacturer")
                or result.get("parameters", {}).get("manufacturer")
                or ""
            )
            part = str(
                result.get("parameters", {}).get("Manufacturer Part Number")
                or result.get("parameters", {}).get("ManufacturerPartNumber")
                or result.get("parameters", {}).get("PartNumber")
                or result.get("comment")
                or ""
            ).strip()
            parts = [{
                "manufacturer": mfr,
                "part_number": part,
                "designators": str(result.get("designator", "")),
            }] if part else []
            return tag_response(
                result,
                explicit_parts=parts,
                context="proj_get_component_info",
            )
        return result

    @mcp.tool()
    async def proj_get_component_info_many(
        designators: list[str],
        project_path: Optional[str] = None,
        with_pin_nets: bool = True,
        with_parameters: bool = True,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        """Full per-component info for MANY designators in ONE round-trip.

        One compile for the whole list (a list of one for a single part).
        ``with_pin_nets=False`` skips the compile for a sub-second read.

        Parameters and library metadata are not authoritative: read the
        manufacturer datasheet before reasoning about pin functions,
        ratings or behaviour (see `_datasheet_guidance`).

        Args:
            designators: List of component designators.
            project_path: Optional project path. If None, uses active.
            with_pin_nets: When True (default) compile once and emit
                the flattened net for each pin on every component.
                Set False to skip the compile.
            with_parameters: When True (default) include each
                component's parameter dict.
            timeout: Optional bridge poll-timeout override (seconds).
                Raise this when keeping `with_pin_nets=True` on large
                hierarchical projects.

        Returns:
            Dict with components[], matched, requested, not_found[],
            plus `_datasheet_guidance` + `_datasheet_parts`.
        """
        bridge = get_bridge()
        cleaned = [str(d).strip() for d in (designators or []) if str(d).strip()]
        if not cleaned:
            return {"error": "No designators provided", "matched": 0}
        params: dict[str, Any] = {"designators": "~~".join(cleaned)}
        if project_path:
            params["project_path"] = project_path
        if not with_pin_nets:
            params["with_pin_nets"] = "false"
        if not with_parameters:
            params["with_parameters"] = "false"
        result = await bridge.send_command_async(
            "project.get_component_info_batch", params, timeout=timeout,
        )
        if isinstance(result, dict):
            comps = result.get("components") or []
            explicit = []
            seen_keys: set[tuple[str, str]] = set()
            for c in comps:
                if not isinstance(c, dict):
                    continue
                desig = str(c.get("designator") or "").strip()
                params_dict = c.get("parameters") or {}
                mfr = ""
                pn = ""
                if isinstance(params_dict, dict):
                    mfr = str(
                        params_dict.get("Manufacturer")
                        or params_dict.get("manufacturer")
                        or ""
                    )
                    pn = str(
                        params_dict.get("Manufacturer Part Number")
                        or params_dict.get("ManufacturerPartNumber")
                        or params_dict.get("PartNumber")
                        or ""
                    ).strip()
                if not pn:
                    pn = str(c.get("comment") or "").strip()
                if not pn:
                    continue
                key = (pn.lower(), desig.lower())
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                explicit.append({
                    "manufacturer": mfr,
                    "part_number": pn,
                    "designators": desig,
                })
            return tag_response(
                result,
                explicit_parts=explicit,
                context="proj_get_component_info_many",
            )
        return result

    @mcp.tool()
    async def proj_cross_probe(
        designator: str,
        target: str = "schematic",
    ) -> dict[str, Any]:
        """Jump to and highlight a component in the schematic or PCB.

        Args:
            designator: Component designator to find (e.g., "U1", "R8")
            target: "schematic" or "pcb"

        Returns:
            Dictionary confirming the operation
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "project.cross_probe",
            {"designator": designator, "target": target},
        )
        return result

    @mcp.tool()
    async def proj_get_stats(
        project_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Get design statistics from the compiled project.

        Returns counts of sheets, components, pins, and nets.

        Args:
            project_path: Optional project path. If None, uses active project.

        Returns:
            Dictionary with sheets, components, pins, nets counts
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async("project.get_design_stats", params)
        return result

    @mcp.tool()
    async def proj_get_board_info() -> dict[str, Any]:
        """Get PCB board information, outline vertices, layer stack, origin.

        It answers about ANY open board when none is focused. Check
        ``board_path`` (the board that answered), or focus the board you
        mean first.

        Returns:
            Dictionary with origin_x, origin_y, board_path, outline
            (vertex array), and layers (active copper layer names)
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("project.get_board_info", {})
        return result

    @mcp.tool()
    async def proj_set_component_variation(
        variant: str,
        designator: str,
        kind: str,
        alternate_part: str = "",
        project_path: Optional[str] = None,
        alternate_library: str = "",
        alternate_lib_ref: str = "",
        alternate_footprint: str = "",
    ) -> dict[str, Any]:
        """Set one part's entry in a project variant: fitted, not fitted,
        an alternate part, or no entry at all.

        Adds the variation when the part has none in that variant, changes
        it when it has one, and with ``kind="remove"`` deletes it, varied
        parameter values included, so the part follows the base design
        again. Parameter values: ``proj_set_parameter_variation``. The part is found by its
        designator in the compiled project; the entry is read back.

        Args:
            variant: The variant's name or description.
            designator: The part, e.g. "R12".
            kind: "fitted", "not_fitted", "alternate" or "remove".
            alternate_part: For ``alternate``: the alternate part's name,
                which Altium keeps as the part's varied Comment.
            project_path: The .PrjPcb. Defaults to the focused project.
            alternate_library: For ``alternate``: the library the
                alternate comes from, e.g. "Miscellaneous Devices.IntLib".
                Without it Altium saves the entry but loads it back as
                fitted when the project is reopened.
            alternate_lib_ref: The alternate's symbol in that library;
                defaults to ``alternate_part``.
            alternate_footprint: The alternate's footprint when it differs
                from the base part's.

        Save the project (proj_save) to keep the change.

        Returns:
            ``before`` and ``after`` (the entry's kind, or "none"),
            ``alternate_part``, ``alternate_link``, ``unique_id`` and
            ``applied``.
        """
        kind = kind.strip().lower()
        if kind not in ("fitted", "not_fitted", "alternate", "remove"):
            return {"ok": False, "reason": (
                "kind is fitted, not_fitted, alternate or remove")}
        if not variant.strip() or not designator.strip():
            return {"ok": False, "reason": "variant and designator are required"}
        if kind == "alternate" and not alternate_part.strip():
            return {"ok": False, "reason": "kind alternate needs alternate_part"}
        params: dict[str, Any] = {"variant": variant.strip(),
                                  "designator": designator.strip(), "kind": kind}
        if alternate_part.strip():
            params["alternate_part"] = alternate_part.strip()
        for key, value in (("alternate_library", alternate_library),
                           ("alternate_lib_ref", alternate_lib_ref),
                           ("alternate_footprint", alternate_footprint)):
            if value.strip():
                if kind != "alternate":
                    return {"ok": False, "reason": f"{key} is for kind alternate"}
                params[key] = value.strip()
        if project_path:
            params["project_path"] = project_path
        return await get_bridge().send_command_async(
            "project.set_component_variation", params, timeout=120.0)

    @mcp.tool()
    async def proj_net_color(
        net: str,
        color: str = "",
        project_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Read, or set, the colour the project gives a net.

        Args:
            net: The net name.
            color: "#RRGGBB", "none" to clear the project's colour for
                the net, or empty to only read.
            project_path: The .PrjPcb. Defaults to the focused project.

        Returns:
            ``color_before`` and ``color`` as "#RRGGBB", or "none" when the
            project sets no colour (and Altium's own integers as
            ``color_before_bgr`` / ``color_bgr``).
        """
        if not net.strip():
            return {"ok": False, "reason": "net is required"}
        params: dict[str, Any] = {"net": net.strip()}
        if color.strip().lower() == "none":
            params["color"] = str(_NO_NET_COLOR)
        elif color.strip():
            hexpart = color.strip().lstrip("#")
            if len(hexpart) != 6 or any(c not in "0123456789abcdefABCDEF" for c in hexpart):
                return {"ok": False, "reason": "color is #RRGGBB"}
            r_, g_, b_ = (int(hexpart[i:i + 2], 16) for i in (0, 2, 4))
            params["color"] = str(r_ | (g_ << 8) | (b_ << 16))
        if project_path:
            params["project_path"] = project_path
        reply = await get_bridge().send_command_async("project.net_color", params)

        def _hex(bgr: Any) -> Any:
            if bgr == _NO_NET_COLOR:
                return "none"
            if not isinstance(bgr, int) or bgr < 0:
                return bgr
            return "#%02X%02X%02X" % (bgr & 0xFF, (bgr >> 8) & 0xFF, (bgr >> 16) & 0xFF)

        if isinstance(reply, dict):
            for key in ("color_before", "color"):
                if key in reply:
                    reply[key + "_bgr"] = reply[key]
                    reply[key] = _hex(reply[key])
        return reply

    @mcp.tool()
    async def proj_get_net_items(
        net: str = "",
        named_only: bool = False,
        limit: int = 500,
        project_path: Optional[str] = None,
        structure: bool = False,
    ) -> dict[str, Any]:
        """Show what gives each compiled net its name, and where.

        For each net: its net labels, power ports, ports, sheet entries,
        off-sheet connectors and ``directives`` (the ones the compiled net
        carries) with sheet and location, whether the
        compiler made the name up (``auto_generated``),
        ``local_scope`` (False when a power port gives the net a global
        name; a net joined across sheets by ports still reads True), its
        ``electrical`` type as Altium words it (Passive, Input, Output,
        I/O ...), ``erc_suppressed`` (a No ERC marker sits on it), and
        for a bus member ``bus_prefix`` and ``bus_index``. With one net,
        its pins too.

        Args:
            net: One net (any case). Empty lists every net.
            named_only: Skip nets that nothing names.
            limit: The most nets to list (default 500); ``truncated``
                says when more were left out.
            project_path: The .PrjPcb. Defaults to the focused project.
            structure: Add how each net is built, from the compiled
                model: ``sub_wires``, ``lines``, ``all_items``,
                ``removed_items``, ``scope``, ``signal_type``,
                ``calculated_name``, ``hidden_name``, ``bus_width``,
                ``net_number``, ``non_pin_items`` (labels, ports and other
                objects on it), ``harness_type`` and the count of
                ``output_pins``, ``io_pins``, ``power_pins`` and
                ``open_collector_pins`` it joins (two outputs on one net
                drive against each other). For buses: ``bus_section``
                (the bus itself, e.g. D[0..7]) with ``bus_kind``,
                ``bus_range_from`` / ``bus_range_to`` as written,
                ``bus_range_value_from`` / ``bus_range_value_to`` and
                ``bus_range_by_value``; ``bus_element`` (one member) with
                ``bus_section_parent`` naming its bus.

        Returns:
            ``nets_examined``, ``nets_listed``, ``truncated`` and
            ``nets``.
        """
        if limit < 1:
            return {"ok": False, "reason": "limit is 1 or more"}
        params: dict[str, Any] = {"limit": str(limit)}
        if net.strip():
            params["net"] = net.strip()
        if named_only:
            params["named_only"] = "true"
        if structure:
            params["structure"] = "true"
        if project_path:
            params["project_path"] = project_path
        from ...scope import to_wire
        bridge = get_bridge()
        out = await bridge.send_command_async(
            "project.get_net_items", params, timeout=120.0)
        nets = _rows(out, "nets")
        scope = to_wire(f"project:{project_path}" if project_path else "project")
        for key, (kind, field) in OWN_TEXT.items():
            if not any(isinstance(n, dict) and n.get(key) for n in nets):
                continue
            placed = await bridge.send_command_async("generic.query_objects", {
                "scope": scope, "object_type": kind, "filter": "",
                "properties": f"{field},Location.X,Location.Y"}, timeout=120.0)
            rows = placed.get("objects") if isinstance(placed, dict) else None
            if isinstance(rows, list):
                own_texts(nets, key, rows)
            else:
                out.setdefault("notes", []).append(
                    f"{key}: their own text could not be read, so text is the net's name")
        return out

    @mcp.tool()
    async def proj_get_channels(project_path: str = "") -> dict[str, Any]:
        """List the sheet instances of a multi-channel design, as compiled.

        Every compiled sheet instance with its ``instance`` name,
        hierarchical ``path``, ``room``, ``channel_prefix``,
        ``channel_index`` and ``instance_number``, and the project's
        ``room_naming_style``. A design without repeated channels lists
        each sheet once.

        Args:
            project_path: The .PrjPcb. Defaults to the focused project.
        """
        params = {"project_path": project_path} if project_path else {}
        return await get_bridge().send_command_async(
            "project.get_channels", params, timeout=120.0)

    @mcp.tool()
    async def proj_get_hierarchy(project_path: str = "") -> dict[str, Any]:
        """The compiled sheet hierarchy: each sheet's ``parents``,
        ``ports`` and ``sheet_symbols`` with their ``entries``, and the
        ``problems``: a missing child, an entry without a port or a port
        without an entry, opposite directions, an orphan sheet.

        Each port and entry gives ``net``, the net's name on its own sheet,
        and ``physical``: per copy of the sheet (one per channel), the
        ``instance`` and the ``net`` it joins across the project. They
        differ when a name from another sheet wins. ``x`` / ``y`` (mils)
        tell apart items of one name. An entry's ``name`` is its own name
        on the sheet, which is what it is matched to the child's ports by.

        Args:
            project_path: The .PrjPcb. Default: the focused project.
        """
        from ...scope import to_wire
        params = {"project_path": project_path} if project_path else {}
        bridge = get_bridge()
        out = await bridge.send_command_async(
            "project.get_hierarchy", params, timeout=180.0)
        sheets = _rows(out, "sheets")
        if sheets:
            for s in sheets:
                if isinstance(s, dict) and isinstance(s.get("parents"), list):
                    s["parents"] = list(dict.fromkeys(s["parents"]))
            placed = await bridge.send_command_async("generic.query_objects", {
                "scope": to_wire(f"project:{project_path}" if project_path else "project"),
                "object_type": "eSheetEntry", "filter": "",
                "properties": "Name,Location.X,Location.Y"}, timeout=180.0)
            rows = placed.get("objects") if isinstance(placed, dict) else None
            if isinstance(rows, list):
                name_entries(sheets, rows)
            else:
                out["note"] = ("the sheet entries' own names could not be read, so "
                               "entries carry the name of the net at them")
            body = out.get("result", out) if isinstance(out.get("result"), dict) else out
            out["problems"] = hierarchy_problems(sheets, str(body.get("top") or ""))
        return out

    @mcp.tool()
    async def proj_get_physical_designators(
        project_path: Optional[str] = None,
        designators: Optional[list[str]] = None,
        pins: bool = False,
    ) -> dict[str, Any]:
        """List each compiled component's designators on every sheet instance.

        A compile makes one physical document per sheet, and one per
        channel of a repeated sheet. Each entry in ``documents`` gives
        the ``instance``, ``instance_path``, ``channel_index``,
        ``channel_prefix`` and ``sheet`` file, and its ``components``:
        ``physical``, ``full_physical``, ``logical``, ``full_logical``,
        ``calculated`` and ``unique_id``. A part of a repeated sheet is
        listed once per channel; a multi-part part on each sheet holding
        one of its parts.

        Args:
            project_path: The .PrjPcb. Default: the focused project.
            designators: Only the components answering to one of these by
                any of their four designators, case ignored; a document
                with none is left out, and ``not_found`` names the ones
                nothing answered to. Default: every component.
            pins: Also list each component's pins on that copy: ``pin``,
                ``name``, ``full_name`` and the ``net`` the pin joins
                across the project. A multi-part part's pins answer a net
                only for the part on that sheet ("?" for the rest). Large
                on a big project: name the designators.

        Returns:
            ``project``, ``physical_documents`` (false: the project had
            none and its sheets were read instead), ``document_count``,
            ``component_count``, ``read_errors``, ``not_found`` and
            ``documents``.
        """
        cleaned = [str(d).strip() for d in (designators or []) if str(d).strip()]
        if any("~~" in d for d in cleaned):
            return {"ok": False, "reason": "a designator cannot contain '~~'"}
        params: dict[str, Any] = {}
        if project_path:
            params["project_path"] = project_path
        if cleaned:
            params["designators"] = "~~".join(cleaned)
        if pins:
            params["pins"] = "true"
        return await get_bridge().send_command_async(
            "project.get_physical_designators", params, timeout=180.0)

    @mcp.tool()
    async def proj_component_models(project_path: str = "", designator: str = "",
                                    limit: int = 300) -> dict[str, Any]:
        """Show where each part's models resolve, as Altium finds them.

        For each compiled part, each model (footprint, simulation, 3D...)
        with its name, type, whether it is the current one and whether it
        comes from an integrated library, and per datafile the library it
        names, the entity, the kind and ``found_at``: the full path Altium
        resolves it to, empty when it finds none. ``datafiles_not_found``
        counts the links that resolve nowhere.

        Args:
            project_path: The .PrjPcb. Defaults to the focused project.
            designator: One part. Empty lists every part.
            limit: The most parts to list (default 300).
        """
        if limit < 1:
            return {"ok": False, "reason": "limit is 1 or more"}
        params: dict[str, Any] = {"limit": str(limit)}
        if project_path:
            params["project_path"] = project_path
        if designator:
            params["designator"] = designator
        return await get_bridge().send_command_async(
            "project.component_models", params, timeout=180.0)

    @mcp.tool()
    async def proj_get_declared_design_objects(
        project_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """The net classes, component classes, differential pairs and rooms
        the project's schematics declare, from the compiled project.

        What an Update PCB would create on the board; compare with
        pcb_get_net_classes / pcb_get_differential_pairs.

        Returns:
            ``sheets_examined`` (an empty answer from 0 sheets means
            nothing was read), ``net_classes`` and
            ``component_classes`` (``name``, ``sheet``,
            ``members``), ``differential_pairs`` (``name``, ``positive``,
            ``negative``) and ``rooms`` (``name``, ``scope``).
        """
        params: dict[str, Any] = {}
        if project_path:
            params["project_path"] = project_path
        return await get_bridge().send_command_async(
            "project.get_declared_design_objects", params, timeout=120.0)

    # ------------------------------------------------------------------
    # Messages, search, connectivity, import, path, document parameters
    # ------------------------------------------------------------------

    @mcp.tool()
    async def proj_get_messages(
        project_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Get all messages from the Messages panel (compile errors, ERC violations, etc.).

        Compiles the project first.

        Args:
            project_path: Optional project path. If None, uses active project.

        Returns:
            Dictionary with "messages" array (each: message, severity, source) and "count"
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async("project.get_messages", params)
        return result

    @mcp.tool()
    async def proj_find_component(
        search_text: str,
        search_by: str = "designator",
        project_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Search for components across all project sheets.

        Case-insensitive partial match. For a technical question about a
        match, read its datasheet; symbol metadata is not ground truth.

        Args:
            search_text: Text to search for (e.g., "U1", "100nF", "LM317")
            search_by: Property to search, "designator", "value", or "comment" (default "designator")
            project_path: Optional project path. If None, uses active project.

        Returns:
            Dictionary with "results" array (each: designator, comment, footprint,
            lib_ref, sheet, location_x, location_y) and "count", plus
            `_datasheet_guidance` + `_datasheet_parts`.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "search_text": search_text,
            "search_by": search_by,
        }
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async("project.find_component", params)
        if isinstance(result, dict):
            # find_component response puts matches under "results"
            # with comment/value fields, reshape to the components form
            # extract_unique_parts understands.
            synthetic = {"components": result.get("results") or []}
            return tag_response(
                result,
                components=synthetic,
                context="proj_find_component",
            )
        return result

    @mcp.tool()
    async def proj_get_connectivity(
        designator: str,
        project_path: Optional[str] = None,
        force_recompile: bool = False,
        pins: Optional[list[str]] = None,
        connected_only: bool = False,
    ) -> dict[str, Any]:
        """Get pin-to-net connectivity for a specific component.

        Compiles the project; every pin with number, name and net. A
        multi-part component placed across sheets is read from all of
        them (``sheets``).

        Args:
            designator: Component designator (e.g., "U1", "R8")
            project_path: Optional project path. If None, uses active.
            force_recompile: Save this project's edited sheets,
                invalidate the cache and recompile before reading. Use
                when you need a guaranteed-fresh netlist.
            pins: Only these pins, by number or name; ``pins_left_out``
                counts the rest.
            connected_only: Leave out pins on no net ("" or "?").

        Pin names come from the symbol and can be wrong: check a pin's
        function against the manufacturer datasheet before relying on it
        (see `_datasheet_guidance`).

        Returns:
            Dict with designator, comment, sheet, sheets, pin_count,
            pins[], plus `_datasheet_guidance` + `_datasheet_parts`.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"designator": designator}
        if project_path:
            params["project_path"] = project_path
        if force_recompile:
            # Project.pas ForceRecompileIfRequested reads
            # "force_recompile". Sent under the tool's own name this
            # matched nothing, so the flag was dead and a caller who
            # asked for fresh data got the cached compile instead.
            params["force_recompile"] = "true"
        result = await bridge.send_command_async("project.get_connectivity", params)
        _trim_pins(result, pins, connected_only)
        hint = BulkHintTracker.record_and_hint("proj_get_connectivity")
        if hint and isinstance(result, dict):
            result["_hint_bulk"] = hint
        if isinstance(result, dict):
            comment = str(result.get("comment") or "").strip()
            explicit = [{
                "manufacturer": "",
                "part_number": comment,
                "designators": designator,
            }]
            return tag_response(
                result, explicit_parts=explicit, context="proj_get_connectivity"
            )
        return result

    def _trim_pins(entry: Any, pins: Optional[list[str]], connected_only: bool) -> None:
        """Keep the pins asked for (number or name, case ignored) and, with
        connected_only, only those on a net; the count left out is said."""
        if not isinstance(entry, dict) or not isinstance(entry.get("pins"), list):
            return
        if not pins and not connected_only:
            return
        want = {str(p).strip().lower() for p in (pins or []) if str(p).strip()}
        kept = []
        for p in entry["pins"]:
            if want and str(p.get("pin_number", "")).lower() not in want \
                    and str(p.get("pin_name", "")).lower() not in want:
                continue
            if connected_only and str(p.get("net") or "") in ("", "?"):
                continue
            kept.append(p)
        entry["pins_left_out"] = len(entry["pins"]) - len(kept)
        entry["pins"] = kept

    @mcp.tool()
    async def proj_get_connectivity_many(
        designators: list[str],
        project_path: Optional[str] = None,
        force_recompile: bool = False,
        pins: Optional[list[str]] = None,
        connected_only: bool = False,
    ) -> dict[str, Any]:
        """Pin-net connectivity for MANY components in ONE round-trip.

        One compile for the whole list (a list of one for a single part).
        Pin names come from the symbol and can be wrong: check pin
        functions in the datasheet. A multi-part component placed across
        sheets is read from all of them (``sheets``).

        Args:
            designators: List of component designators.
            project_path: Optional project path.
            force_recompile: Save this project's edited sheets,
                invalidate the cache and recompile before reading. Use
                when you need a guaranteed-fresh netlist.
            pins: Only these pins (number or name) of each component;
                ``pins_left_out`` counts the rest.
            connected_only: Leave out pins on no net ("" or "?").

        Returns:
            Dict with components[], matched, requested, not_found[],
            plus `_datasheet_guidance` + `_datasheet_parts`.
        """
        bridge = get_bridge()
        cleaned = [str(d).strip() for d in (designators or []) if str(d).strip()]
        if not cleaned:
            return {"error": "No designators provided", "matched": 0}
        params: dict[str, Any] = {"designators": "~~".join(cleaned)}
        if project_path:
            params["project_path"] = project_path
        if force_recompile:
            # Project.pas ForceRecompileIfRequested reads
            # "force_recompile". Sent under the tool's own name this
            # matched nothing, so the flag was dead and a caller who
            # asked for fresh data got the cached compile instead.
            params["force_recompile"] = "true"
        result = await bridge.send_command_async(
            "project.get_connectivity_batch", params
        )
        if isinstance(result, dict):
            comps = result.get("components") or []
            for c in comps:
                _trim_pins(c, pins, connected_only)
            explicit = []
            seen_keys: set[tuple[str, str]] = set()
            for c in comps:
                if not isinstance(c, dict):
                    continue
                desig = str(c.get("designator") or "").strip()
                pn = str(c.get("comment") or "").strip()
                key = (pn.lower(), desig.lower())
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                explicit.append({
                    "manufacturer": "",
                    "part_number": pn,
                    "designators": desig,
                })
            return tag_response(
                result,
                explicit_parts=explicit,
                context="proj_get_connectivity_many",
            )
        return result
