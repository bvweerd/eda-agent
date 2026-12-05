# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Footprints: creating them and their pads, vias, copper, text and layers.

Part of the library tools; see the package docstring.
"""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import Any

from ...bridge import get_bridge
from ...bridge.payload import payload_safe
from ...config import get_config
from ...units import format_length, length_in
from ...via_structures import via_structure_number
from ..bulk import bulk_items_by
from . import (
    _GEOMETRY_TIMEOUT,
    _MAX_PASSES,
    _PAD_CALL_FIELDS,
    _PRIMITIVE_KINDS,
    _STRAY_MILS,
    _apply_edits,
    _custom_pads_payload,
    _encode_layer_ops,
    _file_stamps,
    _fills_payload,
    _grouped_designators,
    _keepout_restrictions,
    _link_footprint,
    _links_together,
    _open_document,
    _pad_geometry_problem,
    _pads_payload,
    _payload_safe,
    _primitive_kinds,
    _read_library_geometry,
    _regions_payload,
    _reload_library,
    _same_plan,
    _save_library,
    _step_solid_count,
    _tracks_payload,
    _units_refusal,
    _unread_footprint,
    _vias_payload,
    _with_units,
)


def register(mcp):
    """Register these 46 library tools."""

    @mcp.tool()
    async def lib_set_current_footprint(
        footprint_name: str,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Make a named footprint the current one in a PCB library.

        The PcbLib twin of ``lib_set_current_component``: the footprint the
        editor shows, and the one ``obj_modify`` with scope "active_doc"
        and the authoring tools given no footprint name act on. Nothing is
        written to the library.

        Args:
            footprint_name: The footprint, as ``lib_get_footprints`` names it.
            library_path: The .PcbLib; empty takes the one in front.

        Returns:
            ``success``, ``name``, ``was`` (the footprint current before)
            and ``library``.
        """
        params = {"name": footprint_name}
        if library_path.strip():
            params["library_path"] = library_path.strip()
        return await get_bridge().send_command_async("library.set_current_footprint", params)

    # =========================================================================
    # Footprint Creation
    # =========================================================================

    @mcp.tool()
    async def lib_create_footprint(
        name: str,
        description: str = "",
    ) -> dict[str, Any]:
        """Create a new PCB footprint in the active library.

        A name the library already has (ignoring case) is refused with
        NAME_EXISTS.

        Args:
            name: Footprint name
            description: Footprint description

        Returns:
            Dictionary with created footprint information
        """
        if not name.strip():
            return {"success": False, "error": "name is required"}
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.create_footprint",
            {"name": name, "description": description},
        )
        return result

    @mcp.tool()
    async def lib_add_footprint_vias(
        vias: list[dict[str, Any]],
        size: float = 40,
        hole_size: float = 20,
        footprint_name: str = "",
        units: str = "mil",
        library_path: str = "",
    ) -> dict[str, Any]:
        """Add many through-stack vias to a footprint in ONE call.

        One call for a whole via grid; a list of one adds a single via.
        Positions are relative to the footprint origin; the via spans top
        to bottom.

        Args:
            vias: list of ``{"x": .., "y": ..}``, each with an optional
                ``size`` and ``hole_size`` overriding the defaults below,
                and optionally its solder mask, set as it is made:
                ``tenting_top`` / ``tenting_bottom`` /
                ``mask_from_hole_edge`` / ``mask_separate`` (bool),
                ``mask_expansion`` / ``mask_bottom_expansion`` (length;
                the bottom follows the top unless given). Any of them
                makes the mask manual. ``structure_type``: the IPC-4761
                type, as in lib_set_via_properties, written before the
                mask.
            size: Via diameter for vias that give none (default 40 mil).
            hole_size: Drill for vias that give none (default 20 mil).
            footprint_name: footprint to write into; empty uses the
                current one.
            units: "mil" (default) or "mm", for every length here.
            library_path: Full path to the .PcbLib. When given, the call
                refuses unless that library is the focused one.

        Returns:
            Dict with added, failed, bad_size (hole not inside the
            diameter), bad_number, masked (vias whose mask fields all
            read back), typed (vias that took their structure_type),
            property_failures, total; a via refused here
            before sending is listed in ``refused`` with the reason.
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        payload, problems = _vias_payload(vias, size, hole_size)
        if not payload:
            return {
                "error": "No valid vias",
                "added": 0,
                "total": len(vias or []),
                "refused": problems,
            }
        params: dict[str, Any] = {"vias": payload}
        if footprint_name:
            params["footprint_name"] = footprint_name
        if library_path:
            params["library_path"] = library_path
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.add_footprint_vias", _with_units(params, units), timeout=60.0
        )
        if isinstance(result, dict) and problems:
            result["refused"] = problems
        return result

    @mcp.tool()
    async def lib_set_via_properties(
        x: float,
        y: float,
        library_path: str = "",
        footprint_name: str = "",
        units: str = "mil",
        hole_size: float | None = None,
        size: float | None = None,
        dia_mid: float | None = None,
        dia_bottom: float | None = None,
        stack_mode: str | None = None,
        tenting_top: bool | None = None,
        tenting_bottom: bool | None = None,
        mask_expansion: float | None = None,
        mask_bottom_expansion: float | None = None,
        mask_separate: bool | None = None,
        mask_manual: bool | None = None,
        mask_from_hole_edge: bool | None = None,
        structure_type: int | str | None = None,
    ) -> dict[str, Any]:
        """Modify one via inside a footprint of an open PCB library.

        The via is found by its position relative to the footprint origin
        (within 1 mil, whatever ``units``). No via there is an error, and so
        is more than one: nothing is changed. Only the fields given are
        written, and each is read back: one that did not take sets
        ``all_writes_ran`` false. A middle or bottom diameter raises the via
        to a local-stack via in the same call. The mask expansions are set
        through the pad cache.

        Tenting holds only on a manual mask expansion, so a rule-driven
        via is switched to a manual expansion at its current value first
        (``mask_made_manual``).

        Args:
            x, y: The via centre, relative to the footprint origin.
            library_path: Full path to the open .PcbLib; it must be the
                focused library, or the call refuses. Empty: the focused
                library.
            footprint_name: footprint to change; empty uses the current one.
            units: "mil" (default) or "mm".
            hole_size: Drill diameter.
            size: Top-layer diameter.
            dia_mid: Middle-layer diameter (makes a local-stack via).
            dia_bottom: Bottom-layer diameter (makes a local-stack via).
            stack_mode: "simple" (one diameter on every layer) or
                "top-middle-bottom", written before the sizes.
            tenting_top, tenting_bottom: Solder mask tenting on each side.
            mask_expansion: Solder mask expansion (manual), both sides
                unless ``mask_bottom_expansion`` is also given.
            mask_bottom_expansion: Bottom solder mask expansion (manual).
            mask_separate: Separate (True) or linked (False) mask expansions.
            mask_manual: True keeps the mask as written; False hands it
                back to the design rule (not with a mask value).
            mask_from_hole_edge: Measure the mask from the drill edge.
            structure_type: The IPC-4761 type (Altium's "Via Features"):
                its place in Altium's list, 0 (none) to 12, or its name,
                none, type1a, type1b ... type5, type6a, type6b, type7.
                Written before tenting and the mask, which are kept.

        Returns:
            Dictionary with ``all_writes_ran``, the via's drill and size,
            its tenting and mask expansions read back, ``mask_source``
            (manual or rule), ``mask_from_hole_edge``, ``stack_mode``,
            ``mid_unverified`` (a middle diameter that reads back 0 on
            this build, so the write could not be checked),
            ``mask_made_manual`` and ``structure_type`` / ``structure`` /
            ``structure_label``. A field this build cannot read comes back
            null.
        """
        if stack_mode is not None and stack_mode not in ("simple", "top-middle-bottom"):
            return {"success": False, "error": "stack_mode must be simple or top-middle-bottom"}
        if stack_mode == "simple" and (dia_mid is not None or dia_bottom is not None):
            return {
                "success": False,
                "error": "a simple via has one size; dia_mid and dia_bottom need top-middle-bottom",
            }
        if mask_manual is False and (
            mask_expansion is not None or mask_bottom_expansion is not None
        ):
            return {
                "success": False,
                "error": "mask_manual=False hands the mask to the rule; "
                "a mask value with it would be ignored",
            }
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        params: dict[str, Any] = {
            "x": format_length(x),
            "y": format_length(y),
        }
        if structure_type is not None:
            try:
                params["structure_type"] = str(via_structure_number(structure_type))
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
        if library_path:
            params["library_path"] = library_path
        if footprint_name:
            params["footprint_name"] = footprint_name
        if stack_mode is not None:
            params["stack_mode"] = stack_mode
        for key, value in (
            ("hole_size", hole_size),
            ("size", size),
            ("dia_mid", dia_mid),
            ("dia_bottom", dia_bottom),
        ):
            if value is not None:
                params[key] = format_length(value)
        for key, value in (
            ("tenting_top", tenting_top),
            ("tenting_bottom", tenting_bottom),
            ("mask_separate", mask_separate),
            ("mask_manual", mask_manual),
            ("mask_from_hole_edge", mask_from_hole_edge),
        ):
            if value is not None:
                params[key] = "true" if value else "false"
        for key, value in (
            ("mask_expansion", mask_expansion),
            ("mask_bottom_expansion", mask_bottom_expansion),
        ):
            if value is not None:
                params[key] = format_length(value)
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.set_via_properties", _with_units(params, units)
        )

    @mcp.tool()
    async def lib_set_footprint_mask(
        footprint_name: str = "",
        library_path: str = "",
        kind: str = "both",
        layer: str = "",
        selected: bool = False,
        solder_mode: str | None = None,
        solder_expansion: float | None = None,
        paste_mode: str | None = None,
        paste_expansion: float | None = None,
    ) -> dict[str, Any]:
        """Set the solder and paste mask of the fills and regions in a
        footprint of an open PCB library (Altium's Solder / Paste Mask
        Expansion on a fill or region).

        Every matching fill or region takes the fields given. Values are
        checked before anything is written. Modes go in before values, and
        a value switches its mask to manual (a value only counts there), so
        a value beside a ``none`` or ``rule`` mode for the same mask is
        refused. Every write is read back.

        Args:
            footprint_name: The footprint; empty uses the one on screen.
                A named one is made current.
            library_path: Full path to the open .PcbLib; it must be the
                focused library. Empty: the focused library.
            kind: "fill", "region" or "both".
            layer: Only objects on this layer (e.g. "TopLayer").
            selected: Only the objects selected in the editor.
            solder_mode, paste_mode: "none", "rule" or "manual".
            solder_expansion, paste_expansion: Expansion, negative allowed.

        Returns:
            ``matched``, ``changed``, ``all_writes_ran``, ``objects``
            [{kind, layer, x1, y1, x2, y2 (box from the footprint origin),
            solder_mode, solder_expansion, paste_mode, paste_expansion}] as
            read after the writes, and ``failed``: those objects with
            ``not_written``. ``lib_get_footprint_primitives(mask=True)``
            reads the same fields.
        """
        modes = {"none": "0", "rule": "1", "manual": "2"}
        params: dict[str, Any] = {}
        for key, value in (("solder_mode", solder_mode), ("paste_mode", paste_mode)):
            if value is None:
                continue
            word = str(value).strip().lower()
            if word not in modes:
                return {
                    "success": False,
                    "error": f"{key} is none, rule or manual; nothing was changed",
                }
            params[key] = modes[word]
        for key, value in (
            ("solder_expansion_mils", solder_expansion),
            ("paste_expansion_mils", paste_expansion),
        ):
            if value is not None:
                params[key] = format_length(value)
        if not params:
            return {
                "success": False,
                "error": "give solder_mode, solder_expansion, paste_mode or "
                "paste_expansion; nothing was changed",
            }
        kind_word = (kind or "both").strip().lower()
        if kind_word not in ("fill", "region", "both"):
            return {"success": False, "error": "kind is fill, region or both; nothing was changed"}
        params["kind"] = kind_word
        if footprint_name:
            params["footprint_name"] = footprint_name
        if library_path:
            params["library_path"] = library_path
        if layer:
            params["layer"] = layer
        if selected:
            params["selected"] = "true"
        bridge = get_bridge()
        return await bridge.send_command_async("library.set_footprint_mask", params)

    @mcp.tool()
    async def lib_count_layer_objects(library_path: str = "") -> dict[str, Any]:
        """Count what is on each layer across every footprint of a PCB library.

        Read only. Answers "is this layer empty in every footprint?" before a
        layer is disabled or a layer scheme is tidied, and names the
        footprints that use each layer, so a layer that is not empty says
        where to look. Covers tracks, arcs, text, regions, fills, 3D bodies,
        pads, vias, polygons, dimensions and coordinate markers. Mechanical
        layers past 16 are named by number (``Mechanical17``...).

        Args:
            library_path: Full path to the open .PcbLib; it must be the
                focused library, or the call refuses. Empty: the focused
                library.

        Returns:
            Dictionary with ``layers`` (``{layer, count, footprints}`` for
            each layer that holds anything), ``footprints`` and ``objects``
        """
        bridge = get_bridge()
        params = {"library_path": library_path} if library_path else {}
        return await bridge.send_command_async("library.count_layer_objects", params, timeout=60.0)

    @mcp.tool()
    async def lib_get_library_origin(library_path: str) -> dict[str, Any]:
        """Report where a PCB library's origin marker sits.

        Read from the library's backing board, in that board's absolute
        mils. Footprint writers place from the footprint's own reference
        point instead: for the origin in that frame read
        ``editor_origin_*`` from ``lib_get_footprint_primitives`` (the
        current footprint only). The library must already be open and
        focused in Altium.

        Args:
            library_path: Full path to the open .PcbLib. It must be the
                focused library, or the call refuses.

        Returns:
            Dictionary with origin_x_mil, origin_y_mil and library_path
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.get_library_origin", {"library_path": library_path}
        )

    @mcp.tool()
    async def lib_add_footprint_pads(
        pads: list[dict[str, Any]],
        footprint_name: str = "",
        units: str = "mil",
    ) -> dict[str, Any]:
        """Add pads to the current footprint in ONE call (a list of one adds
        a single pad). Coordinates are not snapped.

        Args:
            pads: List of pad dicts, each with:
                - designator (required), e.g. "1", "A1"
                - x, y: pad centre
                - x_size, y_size (default 60 mil)
                - hole_size (default 0 = SMD; drilled pads are MultiLayer)
                - shape: round, rectangular (default), octagonal or
                  roundrect; oval is round with unequal sizes. Another
                  word refuses the whole call, no pad added.
                  "custom": a pad whose copper is ``outline`` (SMD, or
                  thru-hole with hole_size, the hole inside the copper),
                  points as in lib_add_footprint_regions ([x, y] or
                  [x, y, sweep] for an arc edge); x, y is the pad's
                  anchor, inside the copper (default: a point well
                  inside it, also for a U or L whose box middle is not).
                  An outline of plain corners is rounded with
                  corner_radius_length (every convex corner) and
                  inside_radius (every concave one), both lengths.
                  Read back per pad in ``custom_pads``, with
                  ``arc_edges``, the arc edges its shape kept
                - corner_radius: roundrect corner in % (default 25), or
                  corner_radius_length as a length
                - rotation: degrees
                - layer: SMD side, "TopLayer" (default) or "BottomLayer"
                - optional: hole_length (slot), hole_rotation (the
                  slot's turn from the pad's X axis; left out, the slot
                  runs along the pad's longer side),
                  plated (false = NPTH, which may have no designator),
                  unnumbered (true: copper with no designator, a fiducial),
                  paste_expansion, mask_expansion (minus the larger side
                  closes the paste); refused writes show in
                  ``property_failures``
            footprint_name: Footprint to write into; empty uses the
                current one, a name makes it current or refuses.
            units: "mil" (default) or "mm" for every pad, kept exact.

        Returns:
            Dict with added, failed, total counts.
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        grouped = _grouped_designators(pads)
        if grouped:
            return {
                "ok": False,
                "reason": "one pad per designator; split these: " + ", ".join(grouped),
                "added": 0,
                "total": len(pads),
            }
        custom = [
            p
            for p in pads
            if isinstance(p, dict) and str(p.get("shape") or "").strip().lower() == "custom"
        ]
        plain = [p for p in pads if p not in custom]
        custom_result: dict[str, Any] = {}
        if custom:
            custom_payload, problems = _custom_pads_payload(custom)
            if problems:
                return {"ok": False, "reason": "; ".join(problems), "added": 0, "total": len(pads)}
            params_c: dict[str, Any] = {"pads": custom_payload}
            if footprint_name:
                params_c["footprint_name"] = footprint_name
            custom_result = await get_bridge().send_command_async(
                "library.add_footprint_custom_pads", _with_units(params_c, units)
            )
            if not plain:
                return custom_result
        payload, skipped_invalid = _pads_payload(plain, units)

        if not payload:
            return {
                "error": "No valid pads (every entry was missing a designator)",
                "added": 0,
                "total": len(pads),
                "skipped_invalid": skipped_invalid,
            }

        bridge = get_bridge()
        params: dict[str, Any] = {"pads": payload}
        if footprint_name:
            params["footprint_name"] = footprint_name
        result = await bridge.send_command_async(
            "library.add_footprint_pads", _with_units(params, units)
        )
        if isinstance(result, dict) and skipped_invalid:
            result["skipped_invalid"] = skipped_invalid
        if custom_result and isinstance(result, dict):
            result["custom_pads"] = custom_result
        return result

    @mcp.tool()
    async def lib_add_footprint_tracks(
        tracks: list[dict[str, Any]],
        footprint_name: str = "",
        units: str = "mil",
    ) -> dict[str, Any]:
        """Add MANY tracks to the current footprint in ONE call.

        One call, one undo step and one save for a whole outline; a list
        of one adds a single track.

        Args:
            tracks: ``{x1, y1, x2, y2, width (default 10), layer
                (default "TopOverlay")}`` each; any layer name, e.g.
                "Mechanical13" for an assembly outline. ``keepout`` and
                ``keepout_for`` as in lib_add_footprint_regions.

        ``footprint_name`` picks the footprint; empty uses the current
        one, and a name that cannot be made current is refused.
        ``units`` is "mil" (default) or "mm", kept exact.

        Returns:
            Dict with added, failed, total counts, and keepouts,
            keepout_failures, bad_keepouts as for regions.
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        refused: list[str] = []
        payload, skipped_invalid = _tracks_payload(tracks, units, refused)
        op_strs = [op for op in payload.split("~~") if op]

        if not op_strs:
            return {
                "error": "No valid tracks (each needs x1,y1,x2,y2)",
                "added": 0,
                "total": len(tracks),
                "skipped_invalid": skipped_invalid,
                **({"refused": refused} if refused else {}),
            }

        bridge = get_bridge()
        params: dict[str, Any] = {"tracks": "~~".join(op_strs)}
        if footprint_name:
            params["footprint_name"] = footprint_name
        result = await bridge.send_command_async(
            "library.add_footprint_tracks", _with_units(params, units)
        )
        if isinstance(result, dict) and skipped_invalid:
            result["skipped_invalid"] = skipped_invalid
        if isinstance(result, dict) and refused:
            result["refused"] = refused
        return result

    @mcp.tool()
    async def lib_add_footprint_regions(
        regions: list[dict[str, Any]],
        footprint_name: str = "",
        units: str = "mil",
    ) -> dict[str, Any]:
        """Add solid polygon regions to a PcbLib footprint in ONE call.

        For example, paste windows over an exposed pad (on TopPaste, with
        the pad's own paste closed by a negative paste_expansion in
        lib_add_footprint_pads), or a filled shape on any layer.

        Args:
            regions: list of ``{"layer": ..., "points": [[x, y], ...]}``,
                three or more points each, relative to the footprint
                origin. The layer is REQUIRED: there is no default,
                because a solid shape defaulted onto copper is a short.
                A point ``[x, y, sweep]`` makes the edge to the next point
                a true arc of ``sweep`` degrees, counterclockwise when
                positive (a slot's round end is 180 or -180); other edges
                are straight. ``"keepout": true`` makes the region a
                keepout on its own layer, and ``"keepout_for"`` lists
                what it keeps out ("copper", "track", "via", "smd_pad",
                "th_pad"; all five when left out). ``["copper"]`` on a
                signal layer keeps pours off that layer alone while
                tracks may cross; KeepOutLayer acts on every layer, and
                a region there is always made a keepout.
            footprint_name: footprint to write into; empty uses the
                current one, and a name that cannot be made current is
                refused.
            units: "mil" (default) or "mm", for every point, kept exact.

        Returns:
            Dict with added, failed, bad_points, unknown_layers, total,
            and arc_edges: the arc edges the created regions read back
            as holding; keepouts (made keepouts whose flags read back as
            asked), keepout_failures and bad_keepouts. A region refused
            here before sending is listed
            in ``refused`` with the reason.
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        payload, problems = _regions_payload(regions)
        if not payload:
            return {
                "error": "No valid regions",
                "added": 0,
                "total": len(regions or []),
                "refused": problems,
            }
        bridge = get_bridge()
        params: dict[str, Any] = {"regions": payload}
        if footprint_name:
            params["footprint_name"] = footprint_name
        result = await bridge.send_command_async(
            "library.add_footprint_regions", _with_units(params, units)
        )
        if isinstance(result, dict) and problems:
            result["refused"] = problems
        return result

    @mcp.tool()
    async def lib_add_footprint_fills(
        fills: list[dict[str, Any]],
        footprint_name: str = "",
        units: str = "mil",
    ) -> dict[str, Any]:
        """Add rectangular fills to a PcbLib footprint in ONE call.

        A fill stays an Altium fill, not a four-point region, so it reads
        back and edits as one. Use it for a grid of paste windows over an
        exposed pad, or a solid block on a mechanical or overlay layer.
        For any other outline use lib_add_footprint_regions.

        Args:
            fills: list of ``{"layer": ..., "x1": .., "y1": .., "x2": ..,
                "y2": ..}``, opposite corners relative to the footprint
                origin, with an optional ``"rotation"`` in degrees about
                the fill's centre. The layer is REQUIRED: there is no
                default, because a solid shape defaulted onto copper is a
                short. A fill with no area is refused. ``keepout`` and
                ``keepout_for`` as in lib_add_footprint_regions.
            footprint_name: footprint to write into. Empty uses the
                editor's current footprint; a name makes that footprint
                current first and refuses if it cannot.
            units: "mil" (default) or "mm", for every corner, kept exact.

        Returns:
            Dict with added, failed, bad_extent, unknown_layers, total,
            keepouts, keepout_failures, bad_keepouts. A
            fill refused here before sending is listed in ``refused`` with
            the reason.
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        payload, problems = _fills_payload(fills)
        if not payload:
            return {
                "error": "No valid fills",
                "added": 0,
                "total": len(fills or []),
                "refused": problems,
            }
        bridge = get_bridge()
        params: dict[str, Any] = {"fills": payload}
        if footprint_name:
            params["footprint_name"] = footprint_name
        result = await bridge.send_command_async(
            "library.add_footprint_fills", _with_units(params, units)
        )
        if isinstance(result, dict) and problems:
            result["refused"] = problems
        return result

    @mcp.tool()
    async def lib_add_footprint_arc(
        x_center: float,
        y_center: float,
        radius: float,
        start_angle: float = 0,
        end_angle: float = 360,
        width: float | None = None,
        layer: str = "TopOverlay",
        footprint_name: str = "",
        units: str = "mil",
        keepout: bool = False,
        keepout_for: list[str] | None = None,
    ) -> dict[str, Any]:
        """Add an arc to the current footprint.

        Args:
            x_center: Center X in mils
            y_center: Center Y in mils
            radius: Arc radius in mils
            start_angle: Start angle in degrees
            end_angle: End angle in degrees
            width: Line width in mils
            layer: Layer name. Default "TopOverlay" (silkscreen). Any
                Altium layer accepted, e.g. "Mechanical1".."Mechanical16"
                for pin-1 / assembly markers.
            footprint_name: footprint to write into. Empty uses the
                editor's current footprint; a name makes that footprint
                current first and refuses if it cannot.
            units: "mil" (default) or "mm", for every length and
                coordinate here, kept exact rather than rounded to
                whole mils.
            keepout, keepout_for: make the arc a keepout, as in
                lib_add_footprint_regions.

        Returns:
            Dictionary confirming arc addition; for a keepout also
            keepout_verified, keepout and keepout_for as read back.
        """
        bridge = get_bridge()
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        keep = _keepout_restrictions({"keepout": keepout, "keepout_for": keepout_for})
        if isinstance(keep, str):
            return {"success": False, "error": keep, "error_code": "BAD_KEEPOUT"}
        params: dict[str, Any] = {
            "x_center": format_length(x_center),
            "y_center": format_length(y_center),
            "radius": format_length(radius),
            "start_angle": start_angle,
            "end_angle": end_angle,
            "width": format_length(length_in(units, 10) if width is None else width),
            "layer": layer,
        }
        if keep:
            params["keepout"] = "1"
            params["keepout_for"] = ",".join(keep)
        if footprint_name:
            params["footprint_name"] = footprint_name
        result = await bridge.send_command_async(
            "library.add_footprint_arc", _with_units(params, units)
        )
        return result

    @mcp.tool()
    async def lib_add_footprint_text(
        text: str,
        x: float = 0,
        y: float = 0,
        size: float | None = None,
        width: float | None = None,
        rotation: int = 0,
        layer: str = "TopOverlay",
        use_ttfont: bool = False,
        mirror: bool = False,
        library_path: str | None = None,
        component_name: str | None = None,
        units: str = "mil",
    ) -> dict[str, Any]:
        """Add a text primitive to a PcbLib footprint.

        Args:
            text: The string to place. Required.
            x, y: Position relative to the footprint's origin.
            size: Text height (default 50 mil).
            width: Stroke width (default 8 mil); scale with ``size``.
            rotation: Degrees.
            layer: Layer name (``TopOverlay``, ``BottomOverlay``,
                ``Mechanical1`` ...).
            use_ttfont: TrueType instead of the stroke font.
            mirror: Mirror the text; set it for a BOTTOM layer.
            library_path: .PcbLib to focus first; default the active one.
            component_name: Footprint to switch to first; default the
                current one.
            units: "mil" (default) or "mm", kept exact.

        Returns:
            ``success``, ``footprint``, ``text``, ``layer``, ``x``, ``y``.
        """
        if not text:
            return {"ok": False, "reason": "text is required: pass the string to place"}
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        bridge = get_bridge()
        params: dict[str, Any] = _with_units(
            {
                "text": text,
                "x": format_length(x),
                "y": format_length(y),
                "size": format_length(length_in(units, 50) if size is None else size),
                "width": format_length(length_in(units, 8) if width is None else width),
                "rotation": rotation,
                "layer": layer,
            },
            units,
        )
        if use_ttfont:
            params["use_ttfont"] = "true"
        if mirror:
            params["mirror"] = "true"
        if library_path:
            params["library_path"] = library_path
        if component_name:
            params["component_name"] = component_name
        result = await bridge.send_command_async(
            "library.add_footprint_text",
            params,
        )
        return result

    @mcp.tool()
    async def lib_get_footprints(
        library_path: str | None = None,
    ) -> dict[str, Any]:
        """Enumerate every footprint in a PcbLib.

        The PcbLib counterpart of ``lib_get_components``.

        Args:
            library_path: Optional .PcbLib path to focus first.
                Defaults to the focused document.

        Returns:
            Dict with ``library_path``, ``count``, ``footprints``
            (a list of ``{name, description}``) and ``current``: the
            name of the footprint the editor has current in that
            library, or "" when none is. Writers called without a
            footprint name, the library origin read and processes such
            as ``PCB:SetComponentReference`` act on that footprint.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if library_path:
            params["library_path"] = library_path
        result = await bridge.send_command_async(
            "library.get_footprints",
            params,
        )
        return result

    @mcp.tool()
    async def lib_audit_footprint_policies(
        library_path: str | None = None,
        policy: dict | None = None,
    ) -> dict[str, Any]:
        """Sweep a PcbLib and flag footprints that break the library's own
        conventions: inconsistent layer usage, pad rules, pin-1 markings,
        courtyard, silkscreen, 3D models, designator style.

        Each convention is the library's most common one, so any house
        style works; ``policy`` pins one instead, e.g.
        ``{"silk_layer": "Top Overlay", "courtyard": true}``. Each finding
        gives footprint, dimension, expected and actual. Designators must
        sit on the average pad centre, within
        ``policy={"designator_center_tol": <mils>}``. One library pass.

        Args:
            library_path: Optional .PcbLib to focus first; defaults to the
                focused library.
            policy: Optional explicit conventions to enforce; omitted
                dimensions are inferred from the library.

        Returns ``{library_path, footprint_count, conventions, findings,
        summary}``, and ``basic_3d_models`` when footprints have only
        extruded, cylinder or sphere bodies and the Config tab does not
        allow basic 3D models: tell the user and ask before replacing any.
        """
        from ...design.footprint_policy import audit_footprint_library, plan_footprint_fixes
        from ...preferences import basic_3d_models_report, is_basic_3d_model

        bridge = get_bridge()
        footprints, resolved_path = await _read_library_geometry(bridge, library_path)
        report = audit_footprint_library(footprints, policy=policy)
        report["fixes"] = plan_footprint_fixes(report)
        report["library_path"] = resolved_path
        report.update(
            basic_3d_models_report(
                [
                    str(fp.get("name") or "")
                    for fp in footprints
                    if "step_bodies" in fp
                    and is_basic_3d_model(
                        int(fp.get("bodies") or 0), int(fp.get("step_bodies") or 0)
                    )
                ]
            )
        )
        return report

    @mcp.tool()
    async def lib_convert_designators_to_stroke(
        library_path: str | None = None,
    ) -> dict[str, Any]:
        """Convert every TrueType ``.Designator`` in a PcbLib to a stroke font.

        A TrueType designator's position reverts on reload, so it cannot be
        centred. This clears ``UseTTFonts``, ``Bold`` and ``Italic``, reads
        back, saves and reloads; ``lib_fix_designators`` can then centre
        them.

        Returns ``{library_path, designators, converted, names, saved}``.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if library_path:
            params["library_path"] = library_path
        res = await bridge.send_command_async(
            "library.convert_designators_to_stroke", params, timeout=_GEOMETRY_TIMEOUT
        )
        res = res if isinstance(res, dict) else {}
        saved = False
        if res.get("converted"):
            resolved = res.get("library_path") or library_path
            try:
                saved, why = await _save_library(bridge, resolved)
                if not saved:
                    res.setdefault("errors", []).append(f"save failed: {why}")
            except Exception as e:  # noqa: BLE001 - the error goes into the result
                res.setdefault("errors", []).append(f"save failed: {e}")
            if not await _reload_library(bridge, resolved):
                res.setdefault("errors", []).append(
                    "reload failed: reads may show the library as it was"
                )
        res["saved"] = saved
        return res

    @mcp.tool()
    async def lib_probe_designator(
        footprint_name: str,
        library_path: str | None = None,
    ) -> dict[str, Any]:
        """Diagnostic: dump one footprint's raw designator geometry.

        Read-only. Returns the footprint origin and bounding rectangle, the pad
        extents, and the ``.Designator`` anchor, bounding rectangle, size and
        width, in Altium's internal units.

        Returns ``{footprint, fp_x, fp_y, fp_rect, pad_count, pad_rect,
        desig_anchor, desig_rect, desig_size, desig_width, desig_text}``.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"footprint_name": footprint_name}
        if library_path:
            params["library_path"] = library_path
        return await bridge.send_command_async(
            "library.probe_designator", params, timeout=_GEOMETRY_TIMEOUT
        )

    @mcp.tool()
    async def lib_fix_designators(
        library_path: str | None = None,
        dry_run: bool = True,
        fix_layer: bool = True,
        fix_center: bool = True,
        fix_height: bool = False,
        add_missing: bool = False,
        policy: dict | None = None,
    ) -> dict[str, Any]:
        """Bring every footprint's ``.Designator`` onto the library's OWN
        convention: the layer, height and centring the majority already use.

        The conventions are inferred from this library (see
        ``lib_audit_footprint_policies``); ``policy`` overrides them.
        "Centred" means on the average pad centre. A dry run by default.
        Applying repeats apply, save, reload until nothing is left; a few
        designators may not persist and come back in ``unrepairable``
        with ``converged: false``. ``applied`` counts only writes
        confirmed by read-back.

        Args:
            library_path: .PcbLib to fix; defaults to the focused library.
            dry_run: report the plan without writing (default True).
            fix_layer: move designators that are not on the convention
                layer onto it.
            fix_center: re-centre designators beyond the library's tolerance.
            fix_height: also normalise text height to the library norm.
            add_missing: create a ``.Designator`` on footprints that lack one.
            policy: explicit conventions, e.g.
                ``{"designator_center_tol": 50, "designator_height": 20}``.

        Returns ``{library_path, dry_run, conventions, planned, applied,
        created, passes, converged, failed, skipped, actions}``.
        """
        from ...design.footprint_policy import plan_designator_repairs

        bridge = get_bridge()
        footprints, resolved_path = await _read_library_geometry(bridge, library_path)
        if not footprints:
            return {"success": False, "error": "no footprints (open the PcbLib)"}

        plan = plan_designator_repairs(
            footprints,
            fix_layer=fix_layer,
            fix_center=fix_center,
            fix_height=fix_height,
            add_missing=add_missing,
            policy=policy,
        )
        actions = plan["actions"]

        result: dict[str, Any] = {
            "library_path": resolved_path,
            "dry_run": dry_run,
            "conventions": plan["conventions"],
            "planned": len(actions),
            "skipped": plan["skipped"],
            "actions": actions,
        }
        if dry_run or not actions:
            result["applied"] = 0
            result["failed"] = []
            return result

        # Baseline BEFORE any write: the loop rebinds `footprints` each pass,
        # and blaming a write for duplicates that were already there makes the
        # guard cry wolf and stop being believed.
        from ...design.footprint_policy import _designator_count

        before_dupes = {fp.get("name") for fp in footprints if _designator_count(fp) > 1}

        # Apply, save, RELOAD, re-plan -- until nothing is left to do.
        #
        # One pass is never enough. Altium caches each text's BoundingRectangle
        # at load and does not refresh it when XLocation or Size changes, so
        # after a write every rectangle in memory is stale. Centring is computed
        # from that rectangle, so a second pass in the same session would move
        # designators by a wrong delta. Reloading the document drops the caches;
        # the next read gets true geometry. Resizing a text also changes its
        # box, so height fixes and centring genuinely need separate passes.
        failed: list[dict] = []
        applied, created, saved, passes = 0, 0, False, 0
        touched: set = set()

        while actions and passes < _MAX_PASSES:
            passes += 1
            touched.update(a["footprint"] for a in actions)
            a, c = await _apply_edits(bridge, actions, resolved_path, failed)
            applied += a
            created += c
            if not a:
                break

            try:
                saved, why = await _save_library(bridge, resolved_path)
            except Exception as e:  # noqa: BLE001 - the error goes into the result
                saved, why = False, str(e)
            if not saved:
                failed.append({"footprint": "*", "error": f"save failed: {why}"})
                break

            if not await _reload_library(bridge, resolved_path):
                failed.append(
                    {
                        "footprint": "*",
                        "error": "library reload failed; stopping after one pass "
                        "(further passes would read a stale bounding-box "
                        "cache and misplace designators)",
                    }
                )
                break

            footprints, _ = await _read_library_geometry(bridge, resolved_path)
            next_actions = plan_designator_repairs(
                footprints,
                fix_layer=fix_layer,
                fix_center=fix_center,
                fix_height=fix_height,
                add_missing=add_missing,
                policy=policy,
            )["actions"]

            # A pass that changes nothing will never change anything. Repeating
            # it burns passes and, worse, reports a growing `applied` count for
            # edits that are not landing.
            if _same_plan(actions, next_actions):
                stuck = [a["footprint"] for a in next_actions]
                failed.append(
                    {
                        "footprint": "*",
                        "error": f"{len(stuck)} designators would not move; "
                        f"stopping (no progress): {', '.join(stuck[:10])}",
                    }
                )
                actions = next_actions
                break
            actions = next_actions

        result["passes"] = passes
        result["converged"] = not actions
        if actions:
            result["remaining"] = len(actions)
            result["unrepairable"] = [a["footprint"] for a in actions][:25]

        # Read the library BACK and confirm no footprint gained a second
        # .Designator. A create that lands on the wrong component is invisible
        # to the writer, so the only honest check is to re-measure.
        if applied:
            from ...design.footprint_policy import _designator_offsets

            after, _ = await _read_library_geometry(bridge, resolved_path)
            dupes = [
                fp.get("name")
                for fp in after
                if _designator_count(fp) > 1 and fp.get("name") not in before_dupes
            ]
            result["verified_no_duplicates"] = not dupes
            result["preexisting_duplicates"] = sorted(before_dupes)
            if dupes:
                result["duplicates_created"] = dupes[:25]
                failed.append(
                    {
                        "footprint": "*",
                        "error": f"{len(dupes)} footprints now have duplicate "
                        f".Designator strings: RESTORE FROM BACKUP",
                    }
                )

            # A designator left at the board origin instead of on its part sits
            # tens of thousands of mils away. Nothing legitimate does that.
            stray = [
                fp.get("name")
                for fp, off, _, _ in _designator_offsets(after)
                if fp.get("name") in touched and off > _STRAY_MILS
            ]
            result["verified_no_stray_designators"] = not stray
            if stray:
                result["strays_created"] = stray[:25]
                failed.append(
                    {
                        "footprint": "*",
                        "error": f"{len(stray)} designators landed >{_STRAY_MILS} "
                        f"mils from their pads: RESTORE FROM BACKUP",
                    }
                )

        result["applied"] = applied
        result["created"] = created
        result["failed"] = failed
        result["saved"] = saved
        return result

    @mcp.tool()
    @bulk_items_by(_links_together)
    async def lib_link_footprint(
        component_name: str,
        footprint_name: str,
        footprint_library: str = "",
        replace: bool = True,
    ) -> dict[str, Any]:
        """Link a footprint to a schematic component in the open SchLib
        (brought forward itself).

        With replace=True (default) existing footprint models are removed
        first; False adds another.

        The symbol's pin numbers are compared with the footprint's pad
        names first (its .PcbLib must be open): a pin with no pad or a
        named plated pad with no pin refuses the link. Unnamed pads and
        unplated holes are left out.

        Args:
            component_name: Name of the schematic component, made current
                first. Empty uses the current component.
            footprint_name: Name of the footprint to link
            footprint_library: Not applied: the footprint is bound by
                name, so install its library and keep names unambiguous.
            replace: remove existing footprint models before adding (default True)

        Returns:
            {success, footprint, replaced, footprints, pin_pad_parity}:
            ``footprints`` is read back from the component. Altium's Models pane is
            not redrawn after a scripted link and can show the previous
            part; this list is the link as stored.
        """
        return await _link_footprint(component_name, footprint_name, replace)

    @mcp.tool()
    async def lib_set_mech_layers(
        layers: list[dict[str, Any]],
        library_path: str | None = None,
        tidy_pairs: bool = False,
        timeout: float = 180.0,
    ) -> dict[str, Any]:
        """Name, enable and set the kind of a library's mechanical layers.

        Takes the library by PATH (unlike the pcb_* layer tools, which act
        on whatever is focused) and refuses unless that library is the one
        focused. Every change is read back and failures are reported per
        layer. A Top/Bottom kind ("Courtyard Top") belongs to a layer PAIR,
        so give the partner kind to another layer in the same call. Use
        ``lib_run_across`` to apply one scheme to many libraries.

        Args:
            layers: [{layer (e.g. "Mechanical13"), name?, enabled?,
                kind?}].
            library_path: Library to edit (default: the focused one; only
                safe for a single library).
            tidy_pairs: Also remove layer pairs whose two layers are not a
                matching Top/Bottom kind pair (default off: it removes
                pairs).
            timeout: Seconds.

        Returns:
            ``library``, ``layers`` [{layer, changed, problem}],
            ``changed``, ``failed``, ``kinds_displaced``,
            ``pairs_removed``, ``pairs_tidied``, ``pairs_scanned_to``, and
            ``timing`` (ops_ms, tidy_ms, refresh_ms, holder_probes).
        """
        encoded = _encode_layer_ops(layers)
        if isinstance(encoded, dict):
            return encoded

        params: dict[str, Any] = {"layers": encoded}
        if library_path:
            params["library_path"] = library_path
        if tidy_pairs:
            params["tidy_pairs"] = "true"

        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.set_mech_layers",
            params,
            timeout=timeout,
        )
        return result or {}

    @mcp.tool()
    async def lib_copy_footprint(
        source_name: str,
        new_name: str = "",
        source_library: str = "",
        dest_library: str = "",
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Copy one footprint (all pads/primitives) into a PcbLib, optionally renaming.

        A same-library copy needs a different new_name; an existing
        new_name in dest is refused unless overwrite. A library that is
        not open is opened as a document, so the copy can be saved; the
        copy is read back before success.

        Args:
            source_name: the footprint to copy.
            new_name: name for the copy (default source_name).
            source_library: source .PcbLib path (default the focused lib).
            dest_library: destination .PcbLib path (default source).
            overwrite: replace a same-named footprint already in dest.

        Returns:
            {"success": true, "source": "...", "new_name": "...",
             "same_library": bool}.
        """
        params: dict[str, Any] = {"source_name": source_name}
        if new_name:
            params["new_name"] = new_name
        if source_library:
            params["source_library"] = source_library
        if dest_library:
            params["dest_library"] = dest_library
        if overwrite:
            params["overwrite"] = "true"
        bridge = get_bridge()
        return await bridge.send_command_async("library.copy_footprint", params)

    @mcp.tool()
    async def lib_rotate_footprint(
        library_path: str,
        footprint: str,
        angle: int,
        dry_run: bool = False,
        save: bool = True,
        show: bool = False,
    ) -> dict[str, Any]:
        """Turn a footprint in a .PcbLib about its own origin by 90, 180 or
        270 degrees, counter-clockwise (-90 is 270), every primitive with it:
        pads (position and pad rotation), tracks, arcs, fills, regions, vias,
        texts (.Designator / .Comment included) and 3D bodies, whose model
        turns with the body as it does under Altium's own Rotate Selection
        (the model's own rotation fields are never written). The library is
        opened by path; it need not be focused, and the user's selection is
        not touched.

        Every pad is read back: its centre must land where the turn puts it
        and its rotation must move by the angle. Any that did not are
        listed in ``pad_mismatches`` and counted in ``mismatches``; the
        library is then NOT saved, so it can be inspected (or the footprint
        turned back by the opposite angle). Polygons and dimensions in a
        footprint are counted in ``not_turned``. Look at one turned
        footprint in 3D before a batch (``show``), since the model's
        orientation cannot be read back.

        Args:
            library_path: the .PcbLib.
            footprint: footprint name (case-insensitive).
            angle: 90, 180, 270 or -90.
            dry_run: count what would be turned, change nothing.
            save: save the library afterwards when nothing mismatched.
            show: make the footprint the library's current one afterwards,
                to look at it (its 3D model shows only there). Changes what
                the library editor has on screen.

        Returns:
            ``kinds`` (count per primitive kind), ``turned``,
            ``not_turned``, ``mismatches``, ``pad_mismatches``,
            ``bodies_with_models`` and ``saved``.
        """
        if angle not in (90, 180, 270, -90):
            return {
                "success": False,
                "error": "angle must be 90, 180, 270 or -90 (counter-clockwise)",
            }
        bridge = get_bridge()
        if not dry_run:
            # A library Altium has not opened as a document is loaded off
            # screen by the turn, where nothing can save it: the edit would
            # be lost. Open it first, the way the template tools open a sheet.
            opened = await _open_document(bridge, library_path)
            if opened:
                return {"success": False, "saved": False, "error": opened}
        result = await bridge.send_command_async(
            "library.rotate_footprint",
            {
                "library_path": library_path,
                "footprint": footprint,
                "angle": str(angle),
                "dry_run": "true" if dry_run else "false",
                "show": "true" if show else "false",
            },
            timeout=60.0,
        )
        if not isinstance(result, dict) or dry_run:
            return result
        out = dict(result)
        out["saved"] = False
        if not save:
            out["next_step"] = "Not saved (save=False). app_save_document on the library writes it."
        elif out.get("mismatches"):
            out["next_step"] = (
                "Not saved: something did not turn as expected. Inspect it, "
                "or turn the footprint back with the opposite angle."
            )
        else:
            out["saved"], reason = await _save_library(bridge, library_path)
            if not out["saved"]:
                out["save_problem"] = reason
        return out

    @mcp.tool()
    async def lib_move_footprints(
        source_pcblib: str,
        dest_pcblib: str,
        names: list[str] | None = None,
        name_regex: str = "",
        delete_from_source: bool = True,
        overwrite: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Move matching footprints between PcbLibs (the PcbLib analog of move).

        Copies each footprint whole, then removes it from the source
        unless delete_from_source is False; with lib_move_components it
        splits a library. Give names or name_regex. A footprint already in
        dest is skipped unless overwrite=True.

        Args:
            source_pcblib: source .PcbLib path.
            dest_pcblib: destination .PcbLib path.
            names: explicit list of footprint names to move.
            name_regex: regex matched against source footprint names when names
                is not given.
            delete_from_source: remove moved footprints from source (default True).
            overwrite: replace a same-named footprint already in dest.
            dry_run: report the selection and move nothing. Use it with
                name_regex: the pattern matches anywhere in a name, so a
                short one selects far more, and the default deletes them
                from the source.

        Returns:
            {"success": true, "moved": N, "skipped": N, "failed": N}, or
            in dry-run {"dry_run", "resolved", "count", ...} with nothing
            sent to the bridge.
        """
        resolved: list[str] = list(names or [])
        if not resolved and name_regex:
            import re

            listing = await get_bridge().send_command_async(
                "library.get_footprints", {"library_path": source_pcblib}
            )
            fps = (listing or {}).get("footprints") or []
            pat = re.compile(name_regex)
            for f in fps:
                nm = f.get("name") or ""
                if nm and pat.search(nm):
                    resolved.append(nm)
        if not resolved:
            return {
                "error": "no footprints to move: provide names[] or a "
                "name_regex that matches at least one source footprint"
            }
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "source_pcblib": source_pcblib,
                "dest_pcblib": dest_pcblib,
                "resolved": resolved,
                "count": len(resolved),
                "delete_from_source": delete_from_source,
                "overwrite": overwrite,
                "note": "nothing was moved; re-run with dry_run=False",
            }
        # Same wire format and same default-delete as
        # lib_move_components; same refusal.
        bad = [n for n in resolved if "~~" in n]
        if bad:
            return {
                "ok": False,
                "reason": f"footprint names {bad} contain '~~', which is the "
                "wire-format separator; fragments could match other "
                "footprints, so the call is refused",
            }
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.move_footprints",
            {
                "source_library": source_pcblib,
                "dest_library": dest_pcblib,
                "names": "~~".join(resolved),
                "delete_from_source": "true" if delete_from_source else "false",
                "overwrite": "true" if overwrite else "false",
            },
        )

    @mcp.tool()
    async def lib_delete_footprint_primitives(
        footprint_name: str,
        object_type: str = "",
        layer: str = "",
        library_path: str = "",
        include_pads: bool = False,
        confirm: bool = False,
        identifier: str = "",
        pad_name: str = "",
    ) -> dict[str, Any]:
        """Delete primitives inside ONE footprint of a PCB library.

        The library-scoped delete: ``obj_delete`` and ``pcb_delete_object``
        act on a BOARD, and aimed at a library can delete from another
        open PcbDoc. The library, footprint
        and type or layer must all match. Pads are kept unless
        ``include_pads``. A footprint on screen is edited with another
        made current, then shown again (``was_current``).

        Args:
            footprint_name: The footprint to edit. Required.
            object_type: e.g. "track", "arc", "text", "region", "fill".
                Give this or ``layer``.
            layer: One layer, e.g. "TopOverlay" or a stack name such as
                "Top Assembly"; an unknown name is refused.
            library_path: The .PcbLib; default the focused document.
            include_pads: Allow pads to be removed.
            confirm: Required True; check first with
                ``lib_get_footprint_primitives`` or
                ``lib_count_layer_objects``. In a library of one
                footprint a temporary ``EDA_AGENT_HOLD`` footprint is
                made current for the delete and removed again.
            identifier: 3D bodies whose Identifier starts with this (one
                prefix takes every suffix a tool wrote); implies
                object_type "body". Bodies built by a tool can be taken
                away without the footprint's own STEP model, which sits
                on the same layer.
            pad_name: The pads with this designator (every one of them;
                ``layer`` narrows to one side); implies object_type "pad"
                and include_pads.

        Returns:
            ``library``, ``footprint``, ``matched``, ``removed``,
            ``leftover`` (matching primitives still there after the
            delete, counted again), ``hint`` (why, when something matched
            and stayed or nothing matched), ``examined``, ``layers``,
            ``pads_included``, ``was_current``.
        """
        if not footprint_name.strip():
            return {"ok": False, "reason": "footprint_name is required"}
        if not (object_type.strip() or layer.strip() or identifier.strip() or pad_name.strip()):
            return {
                "ok": False,
                "reason": (
                    "give object_type, layer, identifier or pad_name. Emptying a "
                    "whole footprint is not something to reach by leaving them off"
                ),
            }
        if identifier.strip() and object_type.strip() not in ("", "body"):
            return {"ok": False, "reason": "identifier picks 3D bodies; object_type is body"}
        if pad_name.strip() and (object_type.strip() not in ("", "pad") or identifier.strip()):
            return {"ok": False, "reason": "pad_name picks pads; object_type is pad"}

        params: dict[str, Any] = {"footprint_name": footprint_name}
        if object_type.strip():
            params["object_type"] = object_type.strip()
        if layer.strip():
            params["layer"] = layer.strip()
        if library_path.strip():
            params["library_path"] = library_path.strip()
        if include_pads:
            params["include_pads"] = "true"
        if confirm:
            params["confirm"] = "true"
        if identifier.strip():
            params["identifier"] = identifier.strip()
        if pad_name.strip():
            params["pad_name"] = pad_name.strip()

        bridge = get_bridge()
        return await bridge.send_command_async("library.delete_footprint_primitives", params)

    @mcp.tool()
    async def lib_save_footprint_library(
        footprint_name: str,
        out_path: str,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Write one footprint of a PCB library to a new .PcbLib of its own.

        Args:
            footprint_name: The footprint.
            out_path: Full path of the .PcbLib to write; never the source.
                On Altium 25 and later an existing file is written over; on
                older versions it must be a new file.
            library_path: The source library. Defaults to the focused one.

        Returns:
            ``written`` (a new file is at out_path) and ``reported``
            (whether the new destination was saved).
        """
        if not footprint_name.strip():
            return {"ok": False, "reason": "footprint_name is required"}
        if not out_path or not os.path.isabs(out_path):
            return {"ok": False, "reason": "out_path must be a full path"}
        if Path(out_path).suffix.lower() != ".pcblib":
            return {"ok": False, "reason": "out_path is a .PcbLib"}
        path = library_path.strip()
        if path:
            if not Path(path).is_file():
                return {"ok": False, "reason": f"{path} is not a file"}
            if Path(path).resolve() == Path(out_path).resolve():
                return {"ok": False, "reason": "out_path is the source library"}
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        before = _file_stamps(Path(out_path).parent).get(str(Path(out_path)))
        params: dict[str, Any] = {"footprint_name": footprint_name.strip(), "out_path": out_path}
        if path:
            params["library_path"] = path
        reply = await get_bridge().send_command_async(
            "library.save_footprint_library", params, timeout=120.0
        )
        if isinstance(reply, dict) and "reported" in reply:
            after = _file_stamps(Path(out_path).parent).get(str(Path(out_path)))
            reply["written"] = after is not None and after != before
        return reply

    @mcp.tool()
    async def lib_redraw_assembly(
        layer: str,
        footprint_names: list[str] | None = None,
        outline_from: str = "auto",
        courtyard_layer: str = "",
        width: float | None = None,
        designator: bool = True,
        text_height: float = 0,
        replace: bool = True,
        confirm: bool = False,
        units: str = "mil",
    ) -> dict[str, Any]:
        """Draw the assembly layer of the focused PCB library again from
        each footprint's own geometry: a rectangle round the part and a
        ``.Designator`` in its middle.

        With ``replace`` (the default) the tracks, arcs, texts, fills and
        regions on ``layer`` are cleared first; bodies and pads are never
        touched. Does NOT save. A layer the library has not enabled is
        accepted with ``layer_enabled`` false and a ``warning``.

        Args:
            layer: The mechanical layer for the drawing.
            footprint_names: Only these footprints. Empty means all.
            outline_from: ``body``, ``pads``, ``courtyard`` (drawn on
                ``courtyard_layer``) or ``auto`` (that order of
                preference). A footprint with none is in ``skipped``.
            courtyard_layer: The courtyard's layer; not ``layer`` when
                replacing.
            width: Line width (default 4 mil).
            designator: Place a centred ``.Designator``, upright in a
                tall box.
            text_height: 0 sizes it to the box (0.2 to 1 mm).
            replace: Clear the layer first; False draws beside it.
            confirm: Required with ``replace``.
            units: "mil" (default) or "mm" for ``width`` and
                ``text_height``.

        Returns:
            ``layer``, ``layer_enabled``, ``redrawn``, ``cleared``,
            ``skipped``, ``not_found``, ``items`` (``{name,
            outline_from, cleared, width_mm, height_mm}``).
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        if not layer.strip():
            return {"ok": False, "reason": "layer is required"}
        source = (outline_from or "auto").strip().lower()
        if source not in ("auto", "body", "pads", "courtyard"):
            return {
                "ok": False,
                "reason": (
                    f"outline_from must be auto, body, pads or courtyard; got {outline_from!r}"
                ),
            }
        if source == "courtyard" and not courtyard_layer.strip():
            return {"ok": False, "reason": "outline_from courtyard needs courtyard_layer"}
        if text_height < 0 or (width is not None and width <= 0):
            return {"ok": False, "reason": "width must be above 0 and text_height 0 or more"}
        params: dict[str, Any] = {
            "layer": layer.strip(),
            "outline_from": source,
            "width": format_length(length_in(units, 4) if width is None else width),
            "designator": "true" if designator else "false",
            "replace": "true" if replace else "false",
        }
        names = [n.strip() for n in (footprint_names or []) if n.strip()]
        if names:
            params["footprint_names"] = "\t".join(names)
        if courtyard_layer.strip():
            params["courtyard_layer"] = courtyard_layer.strip()
        if text_height:
            params["text_height"] = format_length(text_height)
        if confirm:
            params["confirm"] = "true"
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.redraw_assembly", _with_units(params, units), timeout=120.0
        )

    @mcp.tool()
    async def lib_delete_footprint(
        footprint_name: str,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Delete one footprint from a PCB library (.PcbLib).

        Marks the library changed; does NOT write to disk: save with
        `app_save_all`. An unknown name is FOOTPRINT_NOT_FOUND.

        Args:
            footprint_name: the footprint's name in the library.
            library_path: optional absolute .PcbLib path to target; defaults
                to the currently focused library document.

        Returns:
            {"success": true, "library_path": "...", "deleted": "..."}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.delete_footprint",
            {"footprint_name": footprint_name, "library_path": library_path},
        )

    @mcp.tool()
    async def lib_rename_footprint(
        footprint_name: str,
        new_name: str,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Rename a footprint in a PCB library (.PcbLib).

        Renames the footprint whose name is footprint_name to new_name.
        Errors if footprint_name is not found or new_name already exists in
        the library.

        MARKS the .PcbLib dirty; it does not write. Call `app_save_all` to
        flush, and check what it reports actually reached disk.

        Args:
            footprint_name: the current footprint name.
            new_name: the new footprint name.
            library_path: optional .PcbLib path; defaults to the focused lib.

        Returns:
            {"success": true, "footprint": "...", "new_name": "..."}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.rename_footprint",
            {
                "footprint_name": footprint_name,
                "new_name": new_name,
                "library_path": library_path,
            },
        )

    @mcp.tool()
    async def lib_set_footprint_description(
        footprint_name: str,
        description: str,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Set the Description of a footprint in a PCB library (.PcbLib).

        The footprint twin of lib_set_component_description. The text is
        read back; ``success`` is false when Altium holds something else.
        Marks the library modified; app_save_document writes it.

        Args:
            footprint_name: The footprint.
            description: The new text; "" clears it.
            library_path: Optional .PcbLib path; defaults to the focused one.

        Returns:
            ``success``, ``footprint``, ``was`` and ``description`` (as read
            back).
        """
        return await get_bridge().send_command_async(
            "library.set_footprint_description",
            {
                "footprint_name": footprint_name,
                "description": description,
                "library_path": library_path,
            },
        )

    @mcp.tool()
    async def lib_probe_footprint(
        footprint_name: str,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Read-only dump of a PcbLib footprint's name-bearing fields.

        Finds where an old name persists after a rename: every text
        primitive with its object_id, plus name, description, height and
        primitive count.

        Args:
            footprint_name: the footprint name.
            library_path: optional .PcbLib path; defaults to the focused lib.

        Returns:
            {"success": true, "footprint": "...", "description": "...",
             "height_mils": N, "primitive_count": N,
             "texts": [{"object_id": N, "text": "..."}]}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.probe_footprint",
            {"footprint_name": footprint_name, "library_path": library_path},
        )

    @mcp.tool()
    async def lib_get_pad_geometry(
        footprint_name: str,
        library_path: str = "",
        compact: bool = False,
    ) -> dict[str, Any]:
        """Pad geometry of one PcbLib footprint as floats in mm, relative
        to the footprint origin (no integer-mil rounding, for datasheet
        tolerance checks).

        Args:
            footprint_name: the footprint name in the library.
            library_path: optional .PcbLib path; defaults to the
                focused library.
            compact: pads as ``[name, x_mm, y_mm]`` rows only (a
                thousand-ball BGA in a short reply).

        Returns:
            {name, description, library_path, pad_count, pads: [{
             name, id, x_mm, y_mm, copper_x_mm, copper_y_mm, w_mm, h_mm,
             shape, corner_pct, rotation, hole_rotation, hole_mm,
             hole_w_mm, hole_type, slot_aligned (slots only), plated,
             smd, layer, selected, mode, paste_expansion_mm,
             paste_expansion_source, paste_expansion_state,
             mask_expansion_mm, mask_bottom_expansion_mm, mask_separate,
             mask_expansion_source, mask_expansion_state}]}.
            selected is whether the pad is selected in the editor (what
            lib_set_pad_properties selected=True acts on); mode is the
            stack mode, 0 simple, 1 top-middle-bottom, 2 full stack.
            id names the pad for lib_set_pad_properties (stable while the
            library is open). x/y is the pad origin, copper_x/y the copper centre (differs
            on a custom pad). hole_rotation is relative to the pad.
            mask_expansion_mm is the top side when mask_separate, else
            both; mask_bottom_expansion_mm is the stored bottom value.
            *_source is 'manual' (pad override) or 'rule' (value 0; the
            rule holds it); *_state is the cache's manual/valid/invalid.
        """
        bridge = get_bridge()
        reply = await bridge.send_command_async(
            "library.get_pad_geometry",
            {"footprint_name": footprint_name, "library_path": library_path},
        )
        if compact and isinstance(reply, dict) and isinstance(reply.get("pads"), list):
            rows = [
                [p.get("name"), p.get("x_mm"), p.get("y_mm")]
                for p in reply["pads"]
                if isinstance(p, dict)
            ]
            reply = {k: v for k, v in reply.items() if k != "pads"}
            reply.update(columns=["name", "x_mm", "y_mm"], pads=rows)
        return reply

    async def _pad_rows_by_id(items: list, shared: dict):
        """Items that name their pads by ``id`` go to the id writer as
        one call: every row checked first, one walk, all or nothing.
        Items by ``pad_name`` / ``selected`` return None and run one
        by one as before."""
        if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
            return None
        by_id = [bool(str({**shared, **i}.get("id") or "").strip()) for i in items]
        if not any(by_id):
            return None
        if not all(by_id):
            return {
                "success": False,
                "error": "give every item an id, or none: pads named "
                "by id are written together, all or nothing",
            }
        calls = [{k: v for k, v in {**shared, **i}.items() if v is not None} for i in items]
        for key in ("footprint_name", "library_path", "units"):
            if len({str(c.get(key, "")) for c in calls}) > 1:
                return {
                    "success": False,
                    "error": f"items by id write one footprint in one "
                    f"call; {key} differs between items",
                }
        first = calls[0]
        if not first.get("footprint_name"):
            return {"success": False, "error": "footprint_name is required"}
        rows = []
        for c in calls:
            if c.get("pad_name") or c.get("selected"):
                return {
                    "success": False,
                    "error": "an item names its pad by id, or by pad_name / selected, not both",
                }
            rows.append(
                {
                    k: v
                    for k, v in c.items()
                    if k not in ("footprint_name", "library_path", "units", "pad_name", "selected")
                    and not (k == "new_name" and v == "")
                }
            )
        return await lib_set_pad_geometry(
            footprint_name=first["footprint_name"],
            rows=rows,
            library_path=first.get("library_path", ""),
            units=first.get("units", "mil"),
        )

    @mcp.tool()
    @bulk_items_by(_pad_rows_by_id)
    async def lib_set_pad_properties(
        footprint_name: str,
        pad_name: str = "",
        selected: bool = False,
        id: str = "",
        x_mm: float | None = None,
        y_mm: float | None = None,
        library_path: str = "",
        units: str = "mil",
        x_size: float | None = None,
        y_size: float | None = None,
        bottom_x_size: float | None = None,
        bottom_y_size: float | None = None,
        shape: str | None = None,
        corner_radius_pct: float | None = None,
        stack_mode: str | None = None,
        rotation: float | None = None,
        hole_type: str | None = None,
        hole_size: float | None = None,
        hole_width: float | None = None,
        hole_rotation: float | None = None,
        plated: bool | None = None,
        paste_expansion: float | None = None,
        paste_manual: bool | None = None,
        mask_expansion: float | None = None,
        mask_bottom_expansion: float | None = None,
        mask_separate: bool | None = None,
        mask_manual: bool | None = None,
        mask_from_hole_edge: bool | None = None,
        paste_top_enabled: bool | None = None,
        x: float | None = None,
        y: float | None = None,
        new_name: str = "",
        clear_name: bool | None = None,
    ) -> dict[str, Any]:
        """Change existing pads in a PcbLib footprint, only the fields
        given, each read back. Pick pads by ``pad_name`` (every pad of
        that name), ``selected=True`` (the editor's selection) or ``id``
        (from ``lib_get_pad_geometry``).

        Many pads, different values: ``items``, one dict per pad. Items
        that all carry ``id`` are ONE walk, every item checked first and
        one bad item refusing the call, so a renumbering (3 -> 5,
        5 -> 7) needs no temporary names (about 6 s for 200 pads). Many
        pads, ONE value: select them with ONE broad set in
        ``lib_select_footprint_primitives``, then ``selected=True``.

        A written expansion is made manual (Altium ignores it otherwise);
        ``mask_manual`` / ``paste_manual`` False hands it back to the
        rule. On a per-layer stack ``x_size`` / ``y_size`` are the top
        size (``note``). Undo takes back one pad at a time.

        Args:
            footprint_name: The footprint holding the pad.
            pad_name: The designator; names need not be unique, so
                ``selected`` or ``id`` say which.
            selected: The pads selected in the editor.
            id: The pad's id (stable while the library is open).
            x_mm, y_mm: With ``id``, the position the read gave; a pad
                moved since refuses the call.
            library_path: .PcbLib path; default the focused library.
            units: "mil" (default) or "mm", for every length.
            x_size, y_size: Copper size (top size on a stacked pad).
            bottom_x_size, bottom_y_size: Bottom size; makes the pad
                top-middle-bottom.
            shape: "round", "rectangular", "octagonal" or "roundrect".
            corner_radius_pct: Roundrect corner, 0 to 100 % of half the
                shorter side; 25 when roundrect and not given.
            stack_mode: "simple" or "top-middle-bottom", written first.
            rotation: Degrees.
            hole_type: "round", "square" or "slot", written before the
                hole sizes.
            hole_size: Diameter, 0 for surface mount.
            hole_width: Slot length; makes a slot.
            hole_rotation: Slot rotation relative to the pad.
            plated: Whether the hole is plated.
            paste_expansion, mask_expansion: Expansions (mask: both
                sides unless ``mask_bottom_expansion`` is given).
            mask_bottom_expansion: Bottom mask; unlinks the sides.
            paste_manual, mask_manual: True keeps the value written,
                False hands it to the rule.
            mask_separate: Unlink (True) or link the mask sides.
            mask_from_hole_edge: Measure the mask from the drill edge.
            paste_top_enabled: The top paste opening on or off; holds
                only on a manual paste expansion (made manual first).
                Not before Altium Designer 25.
            x, y: Move the pad from the footprint origin; one pad only.
            new_name: Renumber the pad.
            clear_name: True leaves the pad without a name: a pad the part
                does not use (an unused ball of a standard BGA), which
                lib_link_footprint leaves out of its pin and pad check.

        Returns:
            ``pads_changed``, ``pads_with_a_failed_write``, ``note`` and
            ``pads`` as read back (sizes, shape, corner, stack, rotation,
            hole, plating, expansions and their state, flags,
            ``all_writes_ran``); by id also ``rows`` and ``repeats``.
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        if id.strip():
            given = locals()
            return await _pad_rows_by_id([{k: given[k] for k in _PAD_CALL_FIELDS}], {})
        if not pad_name and not selected:
            return {
                "success": False,
                "error": "give pad_name, selected=True for the pads selected in the editor, or id",
            }
        if x_mm is not None or y_mm is not None:
            return {
                "success": False,
                "error": "x_mm / y_mm guard a pad named by id; to move a pad give x / y",
            }
        if hole_type is not None and hole_type not in ("round", "square", "slot"):
            return {"success": False, "error": "hole_type must be round, square or slot"}
        if hole_type in ("round", "square") and hole_width is not None:
            return {
                "success": False,
                "error": "hole_width makes a slot; leave it out for a round or square hole",
            }
        if stack_mode is not None and stack_mode not in ("simple", "top-middle-bottom"):
            return {"success": False, "error": "stack_mode must be simple or top-middle-bottom"}
        if corner_radius_pct is not None and not 0 <= corner_radius_pct <= 100:
            return {"success": False, "error": "corner_radius_pct is 0 to 100"}
        if mask_manual is False and (
            mask_expansion is not None or mask_bottom_expansion is not None
        ):
            return {
                "success": False,
                "error": "mask_manual=False hands the mask to the rule; "
                "a mask value with it would be ignored",
            }
        if paste_manual is False and paste_expansion is not None:
            return {
                "success": False,
                "error": "paste_manual=False hands the paste to the rule; "
                "a paste value with it would be ignored",
            }
        if clear_name and new_name.strip():
            return {
                "success": False,
                "error": "clear_name leaves the pad without a name, new_name "
                "gives it one: give one of them",
            }
        params: dict[str, Any] = {
            "footprint_name": footprint_name,
            "pad_name": pad_name,
            "library_path": library_path,
        }
        if selected:
            params["selected"] = "true"
        base = len(params)
        if hole_type is not None:
            params["hole_type"] = hole_type
        for key, value in (
            ("x_size", x_size),
            ("y_size", y_size),
            ("bottom_x_size", bottom_x_size),
            ("bottom_y_size", bottom_y_size),
            ("hole_size", hole_size),
            ("hole_width", hole_width),
            ("paste_expansion", paste_expansion),
            ("mask_expansion", mask_expansion),
            ("mask_bottom_expansion", mask_bottom_expansion),
            ("x", x),
            ("y", y),
        ):
            if value is not None:
                params[key] = format_length(value)
        if new_name.strip():
            params["new_name"] = new_name.strip()
        if clear_name:
            params["clear_name"] = "true"
        for key, value in (("rotation", rotation), ("hole_rotation", hole_rotation)):
            if value is not None:
                params[key] = float(value)
        if shape is not None:
            params["shape"] = shape
        if corner_radius_pct is not None:
            params["corner_radius_pct"] = float(corner_radius_pct)
        if stack_mode is not None:
            params["stack_mode"] = stack_mode
        if plated is not None:
            params["plated"] = bool(plated)
        for key, value in (
            ("mask_separate", mask_separate),
            ("mask_manual", mask_manual),
            ("paste_manual", paste_manual),
            ("mask_from_hole_edge", mask_from_hole_edge),
        ):
            if value is not None:
                params[key] = "true" if value else "false"
        if paste_top_enabled is not None:
            # The top paste opening itself, not its expansion (issue #80).
            params["paste_top_enabled"] = "true" if paste_top_enabled else "false"
        if len(params) == base:
            return {"success": False, "error": "give at least one property to change"}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.set_pad_properties", _with_units(params, units)
        )

    async def lib_set_pad_geometry(
        footprint_name: str,
        rows: list[dict[str, Any]],
        library_path: str = "",
        units: str = "mil",
    ) -> dict[str, Any]:
        """Change many pads of one PcbLib footprint in ONE call.

        Each row names its pad by ``id`` (from ``lib_get_pad_geometry``)
        and carries the fields to write, under the names
        ``lib_set_pad_properties`` uses: x_size, y_size, bottom_x_size,
        bottom_y_size, shape, corner_radius_pct, stack_mode, rotation,
        hole_type, hole_size, hole_width, hole_rotation, plated,
        paste_expansion, paste_manual, mask_expansion,
        mask_bottom_expansion, mask_separate, mask_manual,
        mask_from_hole_edge, paste_top_enabled, x, y (a move, from the
        footprint origin), new_name and clear_name (True: no name). ``x_mm`` / ``y_mm`` as the read
        gave them (``x_mils`` / ``y_mils`` in a mil session) guard a row: a
        pad that has moved refuses the call.
        Every row is checked before anything is written. Pads are
        matched by id, never by name, so renumbering (3 -> 5, 5 -> 7)
        needs no temporary names. About 6 s for 200 pads. The same
        writer runs for ``lib_set_pad_properties`` given ``items`` that
        carry ``id``. In a library Undo takes back one pad at a time.

        Args:
            footprint_name: The footprint holding the pads.
            rows: One dict per pad: ``id`` (required), optional
                ``x_mm`` / ``y_mm`` guard, then the fields to change.
            library_path: Optional .PcbLib path; defaults to the
                focused library.
            units: "mil" (default) or "mm", for every length in rows.

        Returns:
            ``rows``, ``pads_changed``, ``pads_with_a_failed_write``,
            ``repeats`` (pads the walk handed out twice, expected 0),
            ``note``, and ``pads`` as read back, each with its ``id``.
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        if not rows:
            return {"success": False, "error": "rows is empty"}
        lengths = {
            "x_size",
            "y_size",
            "bottom_x_size",
            "bottom_y_size",
            "hole_size",
            "hole_width",
            "paste_expansion",
            "mask_expansion",
            "mask_bottom_expansion",
            "x",
            "y",
        }
        numbers = {"rotation", "hole_rotation", "corner_radius_pct", "x_mm", "y_mm"}
        flags = {
            "plated",
            "paste_manual",
            "mask_separate",
            "mask_manual",
            "mask_from_hole_edge",
            "paste_top_enabled",
            "clear_name",
        }
        words = {"id", "shape", "stack_mode", "hole_type", "new_name"}
        known = lengths | numbers | flags | words
        ops = []
        for i, row in enumerate(rows):
            unknown = sorted(set(row) - known)
            if unknown:
                return {"success": False, "error": f"row {i}: unknown field(s) {unknown}"}
            if not str(row.get("id") or "").strip():
                return {"success": False, "error": f"row {i}: id is required"}
            fields = []
            for key, value in row.items():
                if value is None:
                    continue
                if key in lengths or key in numbers:
                    text = format_length(value)
                elif key in flags:
                    text = "true" if value else "false"
                else:
                    text = _payload_safe(str(value).strip())
                fields.append(f"{key}={text}")
            ops.append(";".join(fields))
        params = {
            "footprint_name": footprint_name,
            "rows": "~~".join(ops),
            "library_path": library_path,
        }
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.set_pad_geometry", _with_units(params, units)
        )

    @mcp.tool()
    async def lib_get_footprint_primitives(
        footprint_name: str,
        library_path: str = "",
        kinds: str = "",
        mask: bool = False,
    ) -> dict[str, Any]:
        """Every non-pad primitive of one PcbLib footprint, with where it is.

        Tracks, arcs, regions, fills, texts and vias, each with its layer
        (the name the library's stack gives it, plus ``layer_id``), in mm
        from the footprint's origin: the frame the ``lib_add_footprint_*``
        writers take. Pads are in ``lib_get_pad_geometry``. Read-only.

        Args:
            footprint_name: The footprint name in the library.
            library_path: Optional .PcbLib path; defaults to the focused
                library.
            kinds: Optional ``|`` list of what to read, from track, arc,
                region, fill, text, via and body (``"via|body"``); empty
                reads all. Each kind is its own filtered walk. A comma
                and a plural are read as meant; any other word is refused.
            mask: Add each fill's and region's solder_mode, paste_mode
                (none, rule or manual), paste_enabled (the paste tick)
                and solder / paste expansion.

        Every primitive carries ``selected``. Each via also carries its
        mask (top, bottom, separate, ``mask_expansion_source`` manual or
        rule, ``mask_from_hole_edge``), tenting, the four testpoint flags
        (read only), ``stack_mode`` and its top / mid / bottom diameters;
        each body its outline box (x1, y1, x2, y2).

        Returns:
            {name, library_path, height_mm, editor_origin_x_mm /
            editor_origin_y_mm (the editor's origin marker in this
            footprint's frame; null unless the footprint is the current
            one, as only that one's marker can be read), current (whether
            it is), kinds, bodies (a count),
            body_layers (the layer of each body), body_models [{layer,
            identifier, has_model, model_file (the file the model was
            embedded from), model_type (Altium's T3DModelType; 1 for a
            STEP model), step_solids (solids in that file when it is
            still there, else null: a STEP model is ONE body whatever its
            detail, so read this, not ``bodies``), rotation,
            overall_height_mm, standoff_mm}], tracks
            [{layer, layer_id, x1, y1, x2, y2, width}], arcs [{layer,
            layer_id, xc, yc, r, start, end, width}], regions and fills
            [{layer, layer_id, x1, y1, x2, y2, area and arc_edges
            (regions)}], texts
            [{text, layer, layer_id, x, y, size, rotation, x1, y1, x2,
            y2}], vias [{x, y, diameter, hole}]}. Tracks, arcs, regions
            and fills also carry keepout, and keepout_for where the
            restrictions act (a keepout, or KeepOutLayer). A text's box
            is Altium's cached one and can lag an edit made this session.
        """
        params: dict[str, Any] = {"footprint_name": footprint_name, "library_path": library_path}
        if kinds and str(kinds).strip():
            wanted, unknown = _primitive_kinds(kinds)
            if unknown or not wanted:
                return {
                    "ok": False,
                    "reason": (
                        f"kinds {kinds!r} names "
                        + (", ".join(repr(w) for w in unknown) or "nothing")
                        + ", which this read does not know; it reads "
                        + ", ".join(_PRIMITIVE_KINDS)
                        + " (a | list, or empty "
                        "for all). Nothing was read: an unknown kind would have "
                        "come back as an empty list"
                    ),
                }
            params["kinds"] = wanted
        if mask:
            params["mask"] = "true"
        bridge = get_bridge()
        result = await bridge.send_command_async("library.get_footprint_primitives", params)
        # ONE BODY IS NOT ONE BLOCK. A STEP model is a single body however
        # detailed it is; a take read "bodies": 1 on every footprint as
        # "single plain blocks" and rebuilt eleven models that already had
        # their terminations and leads. The file says how many solids.
        for model in result.get("body_models") or [] if isinstance(result, dict) else []:
            if isinstance(model, dict) and model.get("model_file"):
                model["step_solids"] = await asyncio.to_thread(
                    _step_solid_count, str(model["model_file"])
                )
        return result

    @mcp.tool()
    async def lib_select_footprint_primitives(
        footprint_name: str,
        objects: list[dict[str, Any]],
        clear: bool = True,
    ) -> dict[str, Any]:
        """Select primitives of one PcbLib footprint in the editor, for an
        editor command that acts on the selection (obj_run_process with
        PCB:CustomPadShape to merge a pad and a region into a custom pad,
        or ``lib_set_pad_properties(selected=True)``). obj_select acts on a
        board, not a footprint. To delete, ``lib_delete_footprint_primitives``
        is far quicker than a selection and PCB:Clear.

        Several sets select together in one call; with ``clear=False`` a
        later call adds to the selection. Every object is checked against
        every set, so use ONE broad set (object_type + layer) for many
        objects: a set per pad name costs more than writing each pad. Pad names are not unique (an
        SMD "12" and a thru-hole "12" can share a footprint), so narrow by
        layer or box and check the reply before running the command.

        Args:
            footprint_name: The footprint, made current if it is not.
            objects: One or more filter sets; an object matching ANY set is
                selected. Each set has any of ``object_type`` ("pad",
                "region", "track", ...), ``layer`` ("TopLayer",
                "MultiLayer", ...), ``name`` (a pad's designator or a
                region's Name), ``box`` ([x1, y1, x2, y2] from the
                footprint origin, the box lib_get_footprint_primitives
                gives a region, fill or text; matched within 0.001 mm)
                and ``identifier`` (3D bodies whose Identifier starts with
                it, as lib_get_footprint_primitives reports in
                ``body_models``).
            clear: Deselect everything else first (default True).

        Returns:
            {selected (how many matched), layers (theirs), selected_total
            (everything the editor now holds selected)}
        """
        sets: list[str] = []
        for i, spec in enumerate(objects or []):
            if not isinstance(spec, dict):
                return {"ok": False, "reason": f"set {i} is not an object"}
            fields: list[str] = []
            for key in ("object_type", "layer", "name", "identifier"):
                value = str(spec.get(key) or "").strip()
                if value:
                    fields.append(f"{key}={payload_safe(value)}")
            box = spec.get("box")
            if box is not None:
                try:
                    x1, y1, x2, y2 = (float(v) for v in box)
                except (TypeError, ValueError):
                    return {"ok": False, "reason": f"set {i}: box is [x1, y1, x2, y2]"}
                fields.append("box=" + ",".join(format_length(v) for v in (x1, y1, x2, y2)))
            if not fields:
                return {
                    "ok": False,
                    "reason": f"set {i} has no filter; it would select the whole footprint",
                }
            sets.append(";".join(fields))
        if not sets:
            return {"ok": False, "reason": "objects needs at least one set"}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.select_footprint_primitives",
            {
                "footprint_name": footprint_name,
                "objects": "~~".join(sets),
                "clear": "true" if clear else "false",
            },
        )

    async def _live_footprint(
        footprint_name: str, library_path: str, courtyard_layer: str, assembly_layer: str
    ):
        """(model, notes) for one footprint, read from the library live:
        pads, every other primitive, and the library's layer kinds."""
        from ...bridge.exceptions import AltiumCommandError
        from ...design.landpattern.live import model_from_live

        bridge = get_bridge()
        args = {"footprint_name": footprint_name, "library_path": library_path}
        pads = await bridge.send_command_async("library.get_pad_geometry", args)
        prims = await bridge.send_command_async("library.get_footprint_primitives", args)
        notes: list[str] = []
        mech = None
        want = str((prims or {}).get("library_path") or library_path)
        try:
            reply = await bridge.send_command_async(
                "library.get_mech_layers", {"library_path": want}
            )
            got = str((reply or {}).get("library_path") or "")
            if got and want and got.lower() != want.lower():
                notes.append(
                    f"layer kinds were read from {got}, not {want}; "
                    f"layers are matched by the names given only"
                )
            else:
                mech = (reply or {}).get("layers") or []
        except AltiumCommandError as e:
            notes.append(
                f"layer kinds not read ({e.code or e}); courtyard "
                f"and assembly come from the names given only"
            )
        model = model_from_live(
            pads, prims, mech, courtyard_layer=courtyard_layer, assembly_layer=assembly_layer
        )
        if not model.pads and not model.graphics:
            notes.append(f"{footprint_name} is empty: no pads and no primitives")
        elif not any(g.layer == "courtyard" for g in model.graphics):
            notes.append(
                "no courtyard found: no mechanical layer has the "
                "Courtyard kind and courtyard_layer was not given"
            )
        return model, notes

    @mcp.tool()
    async def lib_render_footprint(
        footprint_name: str,
        library_path: str = "",
        path: str = "",
        png: bool = True,
        courtyard_layer: str = "",
        assembly_layer: str = "",
    ) -> dict[str, Any]:
        """Draw a footprint as it is in its library, to look at.

        Read live (pads, every primitive, the library's layer kinds) and
        drawn as copper with pad numbers and holes, paste, silkscreen, assembly
        dashed blue, courtyard magenta, anything else dashed grey. Which
        layer is the courtyard comes from Altium's layer KIND; a library
        whose layers have no kind set needs ``courtyard_layer`` /
        ``assembly_layer`` (e.g. "Mechanical15").

        Args:
            footprint_name: the footprint in the library.
            library_path: the .PcbLib; empty = the focused library.
            path: SVG to write; default <workspace>/renders/<name>_live.svg.
            png: also write a PNG beside it when a headless browser is
                installed.
            courtyard_layer / assembly_layer: layer names to use when the
                layer kinds do not say.

        Returns:
            {ok, svg_path, png_path, pads, roles (per role: count and
            extent in mm), height_mm, silk_over_copper (silkscreen lines
            that touch a pad, by pad), notes}.
        """
        from ...design.landpattern.live import role_summary, silk_over_copper
        from ...design.landpattern.svg import render_svg

        model, notes = await _live_footprint(
            footprint_name, library_path, courtyard_layer, assembly_layer
        )
        on_copper = silk_over_copper(model)
        if on_copper:
            notes.insert(
                0,
                f"silkscreen over copper on pad(s) "
                f"{', '.join(sorted({h['pad'] for h in on_copper}))}",
            )
        svg = render_svg(model, notes=[f"{len(model.pads)} pads, read live", *notes[:2]])
        if path:
            target = Path(path).with_suffix(".svg")
        else:
            safe = re.sub(r"[^A-Za-z0-9._-]+", "_", model.name).strip("._") or "footprint"
            target = get_config().workspace_dir / "renders" / f"{safe}_live.svg"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(svg, encoding="utf-8")
        except OSError as exc:
            return {"ok": False, "reason": f"could not write {target}: {exc}"}
        out: dict[str, Any] = {
            "ok": True,
            "svg_path": str(target),
            "png_path": None,
            "name": model.name,
            "pads": len(model.pads),
            "roles": role_summary(model),
            "height_mm": model.body.z1,
            "silk_over_copper": on_copper,
            "notes": notes,
            "legend": {
                "copper": "pads",
                "dark": "paste",
                "black": "silkscreen",
                "blue dashed": "assembly",
                "magenta": "courtyard",
                "grey dashed": "other layers",
            },
        }
        if png:
            from ...render import rasterize_svg, size_svg_for_raster

            sized, w_px, h_px = size_svg_for_raster(svg, target_width=1400)
            raster = target.with_suffix(".raster.svg")
            try:
                raster.write_text(sized, encoding="utf-8")
                rr = await asyncio.to_thread(
                    rasterize_svg, str(raster), str(target.with_suffix(".png")), w_px, h_px
                )
            finally:
                try:
                    raster.unlink()
                except OSError:
                    pass
            if rr.get("ok"):
                out["png_path"] = rr["png_path"]
            else:
                out["rasterize_note"] = rr.get("reason")
        return out

    @mcp.tool()
    async def lib_compare_footprints(
        footprint_a: str,
        footprint_b: str,
        library_a: str = "",
        library_b: str = "",
        tolerance_mm: float = 0.001,
        courtyard_layer: str = "",
        assembly_layer: str = "",
    ) -> dict[str, Any]:
        """What differs between two footprints, pad by pad and layer by layer.

        Both read live, from one library or two (a vendor's footprint
        against yours, an old revision against the new). Pads are matched
        by number: position, size, shape, corner radius, rotation, hole,
        plating, paste and mask expansion are compared. Silkscreen,
        assembly, courtyard and the other layers are compared by count and
        extent. ``same`` is true only when nothing differs over the
        tolerance.

        Args:
            footprint_a / footprint_b: footprint names.
            library_a / library_b: their .PcbLib files; empty = focused
                library (library_b defaults to library_a).
            tolerance_mm: smallest difference reported.
            courtyard_layer / assembly_layer: layer names to use when the
                layer kinds do not say.
        """
        from ...design.landpattern.live import compare_live

        model_a, notes_a = await _live_footprint(
            footprint_a, library_a, courtyard_layer, assembly_layer
        )
        model_b, notes_b = await _live_footprint(
            footprint_b, library_b or library_a, courtyard_layer, assembly_layer
        )
        out = compare_live(model_a, model_b, tol=max(0.0, tolerance_mm))
        out.update(
            {
                "a": {"footprint": footprint_a, "library": model_a.source.get("library_path")},
                "b": {"footprint": footprint_b, "library": model_b.source.get("library_path")},
                "notes": sorted(set(notes_a + notes_b)),
            }
        )
        return out

    @mcp.tool()
    async def lib_audit_footprint_vs_datasheet(
        footprint_name: str,
        spec_json: Any,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Audit a footprint against the manufacturer's land pattern.

        Compares the live pads (count, position, size, shape, drill,
        numbering, thermal pad and its paste) with a spec transcribed
        from the manufacturer datasheet fetched in this conversation and
        cited in ``spec.source``. Origin and 90-degree rotation are
        aligned out; a mirrored pattern is reported, not compensated.

        The spec (JSON object or string):
          source: {datasheet_url, reference, part_number}   REQUIRED
          pads: [{name, x, y, w, h, shape?, hole?}]         explicit, mm
          dual_row: {count, pitch, span, pad_w, pad_h, shape?}
          quad: {count, pitch, span_x, span_y, pad_w, pad_h, shape?}
          thermal_pad: {name, x, y, w, h, shape?}
          thermal_paste: 'full' | 'windowed'
          position_tol / size_tol: mm, default 0.05

        dual_row numbers like SOIC and quad like QFN (pin 1 top-left,
        CCW); otherwise give ``pads``. pad_w runs ACROSS the row in
        dual_row but ALONG it in quad. span / span_x / span_y are pad
        CENTRE to pad CENTRE (C on a vendor land pattern), never the
        outer extent Z or the package's lead span.

        Whatever the spec says, pads of different names whose copper
        overlaps are an error and a gap under 0.1 mm a warning
        (check ``pad_clearance``): a footprint that faithfully matches a
        misread spec still shorts.

        Returns:
            {ok, rotation_applied_deg, findings: [{check, severity,
             message, pad?, expected?, actual?}]} plus the footprint
            geometry under 'footprint' for reference. ok is true only
            with zero error-severity findings.
        """
        import json as _json

        from eda_agent.design.footprint_audit import LandPatternSpec, audit_footprint_against_spec

        if isinstance(spec_json, str):
            try:
                spec_json = _json.loads(spec_json)
            except _json.JSONDecodeError as e:
                return {
                    "ok": False,
                    "reason": f"spec_json is not valid JSON ({e}); pass the "
                    "land-pattern spec object or its JSON text",
                }
        try:
            spec = LandPatternSpec.model_validate(spec_json)
        except Exception as e:  # noqa: BLE001 - pydantic ValidationError
            return {
                "ok": False,
                "reason": f"spec_json does not match the land-pattern spec schema: {e}",
            }

        from ...bridge.exceptions import AltiumCommandError

        bridge = get_bridge()
        try:
            footprint = await bridge.send_command_async(
                "library.get_pad_geometry",
                {"footprint_name": footprint_name, "library_path": library_path},
            )
        except AltiumCommandError as e:
            return _unread_footprint(footprint_name, str(e), e.code)
        problem = _pad_geometry_problem(footprint)
        if problem:
            # A footprint that could not be read is not one with the wrong
            # pad count. Auditing the refusal reported "pad_count: expected
            # 8, actual 0" for a name that simply was not in the library.
            out = _unread_footprint(footprint_name, problem, "")
            out["footprint"] = footprint
            return out
        report = audit_footprint_against_spec(spec, footprint)
        report["footprint"] = footprint
        report["spec_source"] = spec.source.model_dump()
        return report
