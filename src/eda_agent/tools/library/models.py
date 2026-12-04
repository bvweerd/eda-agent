# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Footprint 3D bodies and model links.

Part of the library tools; see the package docstring.
"""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
from typing import Any

from ... import footprint_export
from ...bridge import get_bridge
from ...config import get_config
from ...preferences import if_the_user_insists
from ...units import MILS_PER_MM
from . import (
    _bodies_payload,
    _focus_document,
    _footprint_lands,
    _only_open_pcblib,
    _remove_old_bodies,
    _units_refusal,
    _with_units,
)


def register(mcp):
    """Register these 13 library tools."""

    @mcp.tool()
    async def lib_create_3d_model(
        footprint_name: str,
        solids: list[dict[str, Any]],
        source: str,
        output_dir: str = "",
        replace_existing: bool = True,
        terminals: dict[str, Any] | None = None,
        drawing: dict[str, Any] | None = None,
        groups: dict[str, list[dict[str, Any]]] | None = None,
        review: bool = True,
    ) -> dict[str, Any]:
        """Build a STEP model from the datasheet drawing and link it to a
        footprint in the open .PcbLib (brought forward itself).

        For a part no package family covers: read each feature off the
        mechanical drawing as a primitive. lib_create_footprint_from_package
        models the standard families. Written with CadQuery (FreeCAD when
        EDA_AGENT_STEP_WRITER is "freecad", plain shapes only).

        Terminals come from the footprint: ``terminals`` puts one on every
        land. A flat terminal box covering lands of two names is refused.

        Args:
            footprint_name: the footprint to link the model to.
            solids: primitives in mm, footprint origin, Z up from the
                board; each has ``kind`` and ``role`` (a colour, or
                ``cut``). box ``x0 y0 z0 x1 y1 z1``; extrude ``outline``
                [[x, y]...] ``z0 z1``; both take ``corner_r``, ``edge_r``
                (top edges), ``taper`` (deg); cylinder ``r cx cy z0 z1``
                (``axis`` "x": ``cy cz x0 x1``); sphere ``cx cy cz r``
                (``clip_z0 clip_z1``); prism ``profile`` [[u, z]...] over
                ``y0 y1`` (``axis`` "x": ``x0 x1``); text ``text size cx
                cy z1`` (``angle bold``), dot ``cx cy r z1``: marks cut
                flush into the top face at z1, inside its edges; instance
                ``group rot dx dy dz``. A cut is taken from what it
                overlaps, or from the ``cut_from`` names (``name``).
                Roles: body metal ceramic ceramic_ivory ball white lens
                gold pin1 nickel seal_ring silicon backside_coat
                substrate pcb_green tin lcp_white; marks ink, laser.
            source: the drawing (document, revision, page or figure).
                Required: a model is not built from guesses.
            output_dir: folder for the .step; empty: ``3D`` beside the
                library.
            replace_existing: remove the footprint's 3D bodies first.
            terminals: ``{"kind": "plate", "height"}`` shaped as each land
                (``chamfered`` {land: {size, corners}}), or ``{"kind":
                "ball", "height": A1, "diameter"}``, seated from the
                board to the package underside.
            groups: name -> solids that instance solids place.
            review: write a PNG from above and below.
            drawing: the outline drawing's totals in mm, a number or
                [min, max]: ``body_x``, ``body_y``, ``height`` (max only:
                [0, max]), ``span_x`` / ``span_y`` where printed. The
                model is refused when its extents differ.

        Returns:
            ``ok``, ``path``, ``writer``, ``height_mm``, ``drawing_dims``,
            ``linked``, ``replaced_bodies``, ``terminals``, ``review``, or
            ``ok: false`` with ``problems`` or ``reason``.
        """
        from ...design import models3d

        plan, problems = (
            models3d.plan_from_solids(solids, source, groups)
            if solids or not terminals
            else (None, [])
        )
        if plan is None and (problems or not terminals):
            return {"ok": False, "problems": problems or ["no solids given"]}
        bridge = get_bridge()
        lib = await _only_open_pcblib(bridge)
        await _focus_document(bridge, lib)
        lands = await _footprint_lands(bridge, footprint_name, lib)
        placed = 0
        if terminals:
            extra, problems = models3d.terminal_solids(
                lands,
                str(terminals.get("kind", "")),
                float(terminals.get("height") or 0),
                float(terminals.get("diameter") or 0),
                terminals.get("chamfered"),
            )
            if problems:
                return {"ok": False, "problems": problems}
            if plan is None:
                plan, problems = models3d.plan_from_solids([s.to_dict() for s in extra], source)
                if plan is None:
                    return {"ok": False, "problems": problems}
            else:
                plan.solids.extend(extra)
                plan.height = round(max(plan.height, *(models3d._top(x) for x in extra)), 6)
            placed = len(extra)
        strips = models3d.strip_terminals(plan.solids, lands)
        if strips:
            return {"ok": False, "problems": strips}
        from ...preferences import check_on, check_skipped

        dims: dict[str, Any] | None = None
        if check_on("model_body"):
            from ...design.model_drawing import check_model_dims

            dims = check_model_dims(plan.solids, drawing or {})
            if not dims["ok"]:
                return {
                    "ok": False,
                    "check": "model_body",
                    "if_the_user_insists": if_the_user_insists("model_body"),
                    "drawing_dims": dims["rows"],
                    "reason": dims["reason"],
                }
        folder = Path(output_dir) if output_dir else None
        if folder is None:
            active = await bridge.send_command_async("application.get_active_document", {}) or {}
            doc = str(active.get("file_path") or "") if isinstance(active, dict) else ""
            folder = (
                Path(doc).parent / "3D"
                if doc.lower().endswith(".pcblib")
                else get_config().workspace_dir / "models"
            )
        safe = (
            "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in footprint_name) or "model"
        )
        wrote = await asyncio.to_thread(
            models3d.write_step,
            plan,
            folder / f"{safe}.step",
            name=footprint_name or safe,
            review=folder / f"{safe}_review.png" if review else None,
        )
        if not wrote["ok"]:
            return {"ok": False, "reason": wrote.get("reason"), "tried": wrote.get("tried")}
        replaced = await _remove_old_bodies(bridge, footprint_name) if replace_existing else None
        linked = await bridge.send_command_async(
            "library.link_3d_model",
            {
                "component_name": footprint_name,
                "model_path": wrote["path"],
                "offset_x": 0,
                "offset_y": 0,
                "offset_z": 0,
                "rotation_x": 0,
                "rotation_y": 0,
                "rotation_z": 0,
            },
        )
        ok = isinstance(linked, dict) and linked.get("success") is not False
        return {
            "ok": ok,
            "path": wrote["path"],
            "writer": wrote["writer"],
            "height_mm": plan.height,
            "solids": len(plan.solids),
            "source": source,
            "linked": linked,
            "replaced_bodies": replaced,
            "terminals": placed,
            **({"review": wrote["review"]} if wrote.get("review") else {}),
            **(
                {"drawing_dims": dims["rows"]}
                if dims is not None
                else {"unchecked": check_skipped("model_body")}
            ),
        }

    @mcp.tool()
    async def lib_add_footprint_bodies(
        bodies: list[dict[str, Any]],
        footprint_name: str = "",
        units: str = "mil",
    ) -> dict[str, Any]:
        """Add extruded 3D bodies to a PcbLib footprint in ONE call.

        THE FALLBACK BODY. A part's 3D body should be its STEP model:
        the vendor's, linked with lib_link_3d_model, or one generated from
        the package description (lib_create_footprint_from_package does
        that first). Use this for a part with neither, or for a clearance
        or keep-in volume: an outline lifted from standoff_height to
        overall_height.

        Args:
            bodies: list of ``{"points": [[x, y], ...], "overall_height":
                ..}``, the outline relative to the footprint origin, with
                optional ``standoff_height`` (default 0), ``layer``
                (default TopLayer, the side the body projects from; a
                mechanical layer such as Mechanical13 is common),
                ``identifier`` (a name to find the body again by),
                ``color`` (Altium TColor integer) and ``opacity`` (0-1).
            footprint_name: footprint to write into; empty uses the
                current one.
            units: "mil" (default) or "mm", for outline and heights.

        Returns:
            Dict with added, failed, bad_points, bad_height,
            unknown_layers, total and ``bodies``, each read back
            (outline, heights, identifier, layer) with which optional
            properties were applied. Unless the Config tab allows basic
            3D models, ``basic_3d_models`` says to ask the user before
            these stand in for the part's model.
        """
        from ...preferences import basic_3d_models_allowed

        refusal = _units_refusal(units)
        if refusal:
            return refusal
        payload, problems = _bodies_payload(bodies)
        if not payload:
            return {
                "error": "No valid bodies",
                "added": 0,
                "total": len(bodies or []),
                "refused": problems,
            }
        params: dict[str, Any] = {"bodies": payload}
        if footprint_name:
            params["footprint_name"] = footprint_name
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.add_footprint_bodies", _with_units(params, units)
        )
        if isinstance(result, dict) and problems:
            result["refused"] = problems
        if isinstance(result, dict) and not basic_3d_models_allowed():
            result["basic_3d_models"] = (
                "An extruded body is a basic 3D model, which the Config tab "
                "does not allow as a part's model. A clearance or keep-in "
                "volume is fine. If these bodies stand in for the part, tell "
                "the user and ask whether to build its STEP model from the "
                "datasheet drawing with lib_create_3d_model instead."
            )
        return result

    # =========================================================================
    # Component Linking
    # =========================================================================

    @mcp.tool()
    async def lib_update_footprint_heights_from_3d(
        mode: str = "raise",
    ) -> dict[str, Any]:
        """Set every footprint's height in the active PcbLib from its
        tallest 3D body, for the height-clearance DRC (a height of 0
        makes that rule pass silently).

        Args:
            mode: ``raise`` (default) only increases a height, so a
                hand-set one survives. ``match`` also lowers it to the
                model; use it when heights are too tall. For one
                footprint, or one with no model, use
                ``lib_set_footprint_height``.

        A footprint with no 3D body is never set to 0; it is listed in
        ``without_model``. The library is not saved; review ``items``
        and save in Altium.

        Returns:
            Dict with ``mode``, ``inspected``, ``updated``, ``lowered``,
            ``without_model``, ``without_model_names``, and ``items``
            (``{name, old_height_mm, new_height_mm}`` per footprint).
        """
        mode = (mode or "raise").strip().lower()
        if mode not in ("raise", "match"):
            return {
                "ok": False,
                "reason": (
                    f"mode must be 'raise' (only increase, the default) or "
                    f"'match' (also lower to the model). Got {mode!r}."
                ),
            }
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.update_footprint_heights_from_3d",
            {"mode": mode},
            timeout=60.0,
        )

    @mcp.tool()
    async def lib_set_footprint_height(
        height_mm: float,
        footprint_name: str = "",
    ) -> dict[str, Any]:
        """Set one footprint's Height directly, up or down.

        For a part with no 3D model, or a wrong one. The height drives the
        height-clearance DRC: too tall flags parts that are fine, and ZERO
        DISABLES the check for that footprint (the reply says so).

        Args:
            height_mm: the height in MILLIMETRES, not mils. Must be
                non-negative.
            footprint_name: which footprint. Empty uses the library's
                current component.

        Returns:
            ``{name, old_height_mm, new_height_mm, changed, saved,
            save_note, note}``. ``saved`` is always false: the library
            is modified in memory and left for you to review and save.
        """
        try:
            height = float(height_mm)
        except (TypeError, ValueError):
            return {"ok": False, "reason": f"height_mm must be a number, got {height_mm!r}"}
        if height < 0 or height != height:  # NaN fails both comparisons
            return {
                "ok": False,
                "reason": (
                    f"height_mm must be a non-negative number of millimetres, got {height_mm!r}"
                ),
            }

        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.set_footprint_height",
            {"height_mm": height, "footprint_name": footprint_name},
        )

    @mcp.tool()
    async def lib_link_3d_model(
        component_name: str,
        model_path: str,
        offset_x: float = 0,
        offset_y: float = 0,
        offset_z: float = 0,
        rotation_x: float = 0,
        rotation_y: float = 0,
        rotation_z: float = 0,
        replace_existing: bool = True,
    ) -> dict[str, Any]:
        """Link a 3D STEP model to a footprint in the ACTIVE .PcbLib, as a
        component body (drives the 3D view and height DRC).

        The footprint's existing 3D bodies are removed first
        (``replace_existing``, reported as ``replaced_bodies``).

        Args:
            component_name: Footprint name (empty: the current footprint).
            model_path: Existing .step/.stp file.
            offset_x: X offset in mils from the footprint's origin (the
                body is moved onto that origin first).
            offset_y: Y offset in mils.
            offset_z: Standoff height in mils (lifts the body).
            rotation_x, rotation_y, rotation_z: degrees, set on the
                model before it is bound to the body. It cannot be read back, so
                ``applied.rotation`` says it was written, not checked.
            replace_existing: remove the footprint's 3D bodies before
                linking (default True); False adds this one beside them,
                for a part built from several models.

        Returns:
            ``success``, ``footprint``, ``model``,
            ``footprint_origin_mils``, ``moved_to_footprint_origin``
            (false: the body may sit away from the footprint) and
            ``applied`` {standoff_height, rotation, offset_xy}; false
            means not written, including a zero left at its default.
        """
        bridge = get_bridge()
        replaced = await _remove_old_bodies(bridge, component_name) if replace_existing else None
        result = await bridge.send_command_async(
            "library.link_3d_model",
            {
                "component_name": component_name,
                "model_path": model_path,
                "offset_x": offset_x,
                "offset_y": offset_y,
                "offset_z": offset_z,
                "rotation_x": rotation_x,
                "rotation_y": rotation_y,
                "rotation_z": rotation_z,
            },
        )
        if isinstance(result, dict) and replaced is not None:
            result["replaced_bodies"] = replaced
        return result

    @mcp.tool()
    async def lib_auto_link_3d_models(
        model_dir: str,
        library_path: str | None = None,
    ) -> dict[str, Any]:
        """Batch-link STEP models to footprints by matching file names.

        Enumerates every footprint in the PcbLib, scans `model_dir` for
        .step/.stp files, and links each footprint whose name matches a model
        file's stem (case-insensitive). No offset or rotation is set.

        Args:
            model_dir: Folder containing .step/.stp model files.
            library_path: Optional .PcbLib to focus first; uses the focused
                document otherwise.

        Returns:
            {"linked": [{footprint, model}], "unmatched_footprints": [...],
             "unused_models": [...]}.
        """
        from pathlib import Path

        d = Path(model_dir)
        if not d.is_dir():
            return {"success": False, "error": f"not a directory: {model_dir}"}

        models: dict[str, str] = {}
        for f in d.iterdir():
            if f.is_file() and f.suffix.lower() in (".step", ".stp"):
                models[f.stem.lower()] = str(f)

        bridge = get_bridge()
        params: dict[str, Any] = {}
        if library_path:
            params["library_path"] = library_path
        fp_data = await bridge.send_command_async("library.get_footprints", params)
        footprints = fp_data.get("footprints", []) if isinstance(fp_data, dict) else []

        linked: list[dict[str, str]] = []
        unmatched: list[str] = []
        used: set[str] = set()
        for fp in footprints:
            fname = str(fp.get("name", "")).strip()
            key = fname.lower()
            if key in models:
                await bridge.send_command_async(
                    "library.link_3d_model",
                    {
                        "component_name": fname,
                        "model_path": models[key],
                        "offset_x": 0,
                        "offset_y": 0,
                        "offset_z": 0,
                        "rotation_x": 0,
                        "rotation_y": 0,
                        "rotation_z": 0,
                    },
                )
                linked.append({"footprint": fname, "model": models[key]})
                used.add(key)
            else:
                unmatched.append(fname)

        return {
            "success": True,
            "linked": linked,
            "unmatched_footprints": unmatched,
            "unused_models": [models[k] for k in models if k not in used],
        }

    @mcp.tool()
    async def lib_move_bodies_to_layer(
        layer: str,
        footprint_names: list[str] | None = None,
        keep_layers: list[str] | None = None,
    ) -> dict[str, Any]:
        """Put the 3D bodies of the focused PCB library on one mechanical
        layer.

        For libraries merged from sources that used different layers.
        Bodies already on the layer are counted and left; nothing is added
        or removed.

        Args:
            layer: The mechanical layer, by number ("Mechanical13") or by
                the name the library's stack gives it. Anything else is
                refused, as Altium's body dialog only offers mechanical
                layers.
            footprint_names: Only these footprints. Empty means every
                footprint in the library; names no footprint has come
                back in ``not_found``.
            keep_layers: Layers whose bodies stay where they are, by the
                same names as ``layer``. A body already on one of them is
                counted as already on the layer. Every other body moves.
                An unknown name refuses the whole call, and nothing moves.
                Empty: every body moves.

        Does NOT save the library. A mechanical layer the library has not
        enabled is accepted, with ``layer_enabled`` false and a
        ``warning``, since Altium does not draw what is on it.

        Returns:
            Dict with ``layer``, ``layer_enabled``, ``footprints``,
            ``bodies``, ``moved``,
            ``already_on_layer``, ``footprints_without_bodies``,
            ``not_found``, and ``items`` (``{name, moved, from}`` for
            each footprint that changed).
        """
        if not layer.strip():
            return {"ok": False, "reason": "layer is required"}
        params: dict[str, Any] = {"layer": layer.strip()}
        names = [n.strip() for n in (footprint_names or []) if n.strip()]
        if names:
            params["footprint_names"] = "\t".join(names)
        keep = [k.strip() for k in (keep_layers or []) if k.strip()]
        if keep:
            params["keep_layers"] = ",".join(keep)
        bridge = get_bridge()
        return await bridge.send_command_async("library.move_bodies_to_layer", params, timeout=60.0)

    @mcp.tool()
    async def lib_export_3d_model(
        footprint_name: str,
        out_path: str,
        library_path: str = "",
        body_index: int = 1,
    ) -> dict[str, Any]:
        """Write the STEP model of a footprint's 3D body to a file, through Altium.

        Altium re-encodes the model, so this gives the GEOMETRY, not the
        vendor's file: lib_extract_embedded_models gives the original
        bytes. Use this one for an unsaved library or a linked model.

        Args:
            footprint_name: The footprint whose model to write.
            out_path: Full path of the .step file to write.
            library_path: The .PcbLib. Defaults to the focused library.
            body_index: Which STEP body, 1-based, when a footprint has
                several.

        Returns:
            ``written`` (a new file is at out_path), ``model`` (the model
            file name Altium holds), ``footprint`` and ``out_path``.
        """
        if not footprint_name.strip():
            return {"ok": False, "reason": "footprint_name is required"}
        if not out_path or not Path(out_path).is_absolute():
            return {"ok": False, "reason": "out_path must be a full path"}
        if body_index < 1:
            return {"ok": False, "reason": "body_index starts at 1"}
        params: dict[str, Any] = {
            "footprint_name": footprint_name.strip(),
            "out_path": out_path,
            "body_index": str(body_index),
        }
        path = library_path.strip()
        if path:
            if not Path(path).is_file():
                return {
                    "ok": False,
                    "reason": (
                        f"{path} is not a file. Altium would open a new, empty "
                        "library under that name."
                    ),
                }
            params["library_path"] = path
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        bridge = get_bridge()
        return await bridge.send_command_async("library.export_model_step", params, timeout=120.0)

    @mcp.tool()
    async def lib_set_3d_body(
        footprint_name: str,
        library_path: str = "",
        standoff_height: float | None = None,
        overall_height: float | None = None,
        opacity: float | None = None,
        layer: str = "",
        body_index: int | None = None,
        units: str = "mil",
        center_x: float | None = None,
        center_y: float | None = None,
    ) -> dict[str, Any]:
        """Read or change the 3D bodies already in a PcbLib footprint.

        Edits bodies in place: height, opacity, layer, centre and standoff
        (the Properties panel's Standoff Height). Call with only
        ``footprint_name`` to read every body.

        ON A STEP BODY THE STANDOFF IS THE MODEL'S Z OFFSET. Writing it
        also writes the model's rotations, read from Altium's export of
        the footprint as it is now, unsaved edits included. A STEP body
        the export does not hold is ``skipped``.

        Args:
            footprint_name: The footprint whose bodies to edit. Required.
            library_path: The .PcbLib. Defaults to the focused document;
                the edit is refused if that library cannot be focused,
                and a path that is not a file is refused before Altium
                sees it, since Altium opens a new, empty library there.
            standoff_height: Height of the body's base above the board.
            overall_height: Height of the body's top above the board.
            opacity: 0 (clear) to 1 (solid), not a percentage.
            layer: Move the body to this mechanical layer, by number
                ("Mechanical5") or the name the library's stack gives it.
            body_index: 1-based, in the order ``before`` lists them.
                Empty edits every body of the footprint.
            units: "mil" (default) or "mm" for the two heights and the
                centre.
            center_x, center_y: Move the body so the centre of its box is
                here, relative to the footprint origin (one body: give
                ``body_index``). An axis left out stays. ``after`` reads
                the centre back as ``center_x_mils`` / ``center_y_mils``;
                ``moved_as_asked`` compares it.

        Does NOT save the library.

        Returns:
            Dict with ``library``, ``footprint``, ``bodies``, ``changed``,
            and ``before`` / ``after``: one ``{index, layer, step,
            standoff_height_mils, overall_height_mils, opacity}`` per body
            touched with ``center_x_mils`` / ``center_y_mils``, read
            back from Altium (for a STEP body
            ``standoff_height_mils`` is the unused body field).
            ``exported_bodies`` is each body as Altium exports it, with
            ``model_z_offset_mils`` and ``rotation_deg``.
            ``model_z_offset_written`` lists the STEP bodies whose Z
            offset was written; read again to see it in
            ``exported_bodies``. ``skipped``: bodies left alone, why.
        """
        if not footprint_name.strip():
            return {"ok": False, "reason": "footprint_name is required"}
        unit = units.strip().lower()
        if unit not in ("mil", "mm"):
            return {"ok": False, "reason": f"units is 'mil' or 'mm', got {units!r}"}
        scale = MILS_PER_MM if unit == "mm" else 1.0
        params: dict[str, Any] = {"footprint_name": footprint_name.strip()}
        for name, value in (
            ("standoff_height", standoff_height),
            ("overall_height", overall_height),
        ):
            if value is None:
                continue
            if value != value:  # NaN
                return {"ok": False, "reason": f"{name} must be a number"}
            params[name] = str(round(value * scale, 4))
        if opacity is not None:
            if not 0 <= opacity <= 1:
                return {
                    "ok": False,
                    "reason": "opacity is 0 (clear) to 1 (solid), not a percentage",
                }
            params["opacity"] = str(opacity)
        if body_index is not None:
            if body_index < 1:
                return {"ok": False, "reason": "body_index starts at 1"}
            params["body_index"] = str(body_index)
        if layer.strip():
            params["layer"] = layer.strip()
        for name, value in (("center_x", center_x), ("center_y", center_y)):
            if value is None:
                continue
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                return {"ok": False, "reason": f"{name} must be a number"}
            if body_index is None:
                return {
                    "ok": False,
                    "reason": "center_x and center_y move one body: give body_index",
                }
            params[name] = str(round(value * scale, 4))
        path = library_path.strip()
        if path:
            if not Path(path).is_file():
                return {
                    "ok": False,
                    "reason": f"{path} is not a file. Altium would open a "
                    "new, empty library under that name.",
                }
            params["library_path"] = path
        bridge = get_bridge()

        async def exported_bodies(lib: str) -> list[dict[str, Any]] | None:
            if not lib:
                return None
            try:
                return footprint_export.body_models(
                    await footprint_export.read_export(bridge, lib, params["footprint_name"])
                )
            except footprint_export.ExportFailed:
                return None

        if "standoff_height" in params:
            if not path:
                # The rotations come from Altium's export: find which is in front.
                read = await bridge.send_command_async(
                    "library.set_3d_body",
                    {"footprint_name": params["footprint_name"]},
                    timeout=60.0,
                )
                path = read.get("library", "") if isinstance(read, dict) else ""
            bodies = await exported_bodies(path)
            if bodies is not None:
                params["saved_count"] = str(len(bodies))
                params["saved_models"] = "|".join(
                    f"{b['model_file']}|{b['model_type']}|{b['rotation_deg'][0]}"
                    f"|{b['rotation_deg'][1]}|{b['rotation_deg'][2]}"
                    for b in bodies
                )
        reply = await bridge.send_command_async("library.set_3d_body", params, timeout=60.0)
        if isinstance(reply, dict) and ("center_x" in params or "center_y" in params):
            after = reply.get("after") or [{}]
            body = after[0] if isinstance(after[0], dict) else {}
            reply["moved_as_asked"] = all(
                key not in params
                or abs(float(body.get(key + "_mils", 1e18)) - float(params[key])) < 0.01
                for key in ("center_x", "center_y")
            )
        if isinstance(reply, dict):
            now = await exported_bodies(path or reply.get("library", ""))
            if now is not None:
                reply["exported_bodies"] = [dict(b, index=i) for i, b in enumerate(now, 1)]
        return reply

    @mcp.tool()
    async def lib_set_model_name(
        component_name: str,
        new_model_name: str,
        model_name: str = "",
        library_path: str = "",
    ) -> dict[str, Any]:
        """Set a model's model_name (footprint reference) on a SchLib symbol.

        Rewrites the ModelName of one of the component's implementations.
        If model_name is given, the model whose current ModelName matches is
        targeted; otherwise the current (or first) model is used.

        Args:
            component_name: the component's LibReference.
            new_model_name: the new model_name to write.
            model_name: optional current model_name to target a specific one.
            library_path: optional .SchLib path; defaults to the focused lib.

        Returns:
            {"success": true, "component": "...", "new_model_name": "..."}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.set_model_name",
            {
                "component_name": component_name,
                "new_model_name": new_model_name,
                "model_name": model_name,
                "library_path": library_path,
            },
        )

    @mcp.tool()
    async def lib_set_model_source(
        component_name: str,
        source_library: str,
        model_name: str = "",
        use_component_library: bool | None = None,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Write the datafile-link Location (source library) on a footprint model.

        With an empty Location a footprint resolves by name in the editor
        but is missing from a compiled library, with no compile error.
        Targets footprint models named model_name, or all of them. Copy
        the exact source_library from a model that embeds correctly
        (``lib_get_component_details`` shows each model's location); it
        is written as given.

        Args:
            component_name: the component's LibReference.
            source_library: the source-library reference written into Location.
            model_name: optional footprint model name to target one model.
            use_component_library: optional; sets the embed-vs-search flag.
            library_path: optional .SchLib path; defaults to the focused lib.

        Returns:
            {"success": true, "component": "...", "source_library": "...",
             "models_updated": N}.
        """
        params: dict[str, Any] = {
            "component_name": component_name,
            "source_library": source_library,
            "model_name": model_name,
            "library_path": library_path,
        }
        if use_component_library is not None:
            params["use_component_library"] = "true" if use_component_library else "false"
        bridge = get_bridge()
        return await bridge.send_command_async("library.set_model_source", params)

    @mcp.tool()
    async def lib_remove_model(
        component_name: str,
        model_name: str,
        keep_one: bool = False,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Remove models (implementations) from a SchLib component by name.

        Removes every implementation whose ModelName equals model_name. With
        keep_one=True it keeps the first match and removes the rest, which
        deletes duplicate model links while preserving one. Errors if the
        component is not found; returns removed=0 if no model matches.

        Args:
            component_name: the component's LibReference.
            model_name: the ModelName of the model(s) to remove.
            keep_one: keep the first match and remove the rest (dedup).
            library_path: optional .SchLib path; defaults to the focused lib.

        Returns:
            {"success": true, "model_name": "...", "removed": N,
             "kept_one": bool}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.remove_model",
            {
                "component_name": component_name,
                "model_name": model_name,
                "keep_one": "true" if keep_one else "false",
                "library_path": library_path,
            },
        )

    @mcp.tool()
    async def lib_extract_embedded_models(
        library_path: str,
        footprint_name: str = "",
        model_names: list | None = None,
        out_dir: str = "",
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Get back the ORIGINAL 3D model files (STEP) embedded in a .PcbLib.

        Byte for byte, as Altium exports them: each footprint is exported
        by Altium (its own JSON export, unsaved edits included) and the
        model files it carries are written out. The library is not saved.

        With ``footprint_name``, that footprint's models; with
        ``model_names``, only those; otherwise every footprint's.

        Args:
            library_path: The .PcbLib.
            footprint_name: Extract only this footprint's models.
            model_names: Model file names, e.g. ["NE555DR.stp"].
            out_dir: Folder to write to (default: the workspace's
                models/<library name>).
            overwrite: Replace files already there.

        Returns:
            ``written`` [{name, footprint, path, bytes, sha256, checksum,
            step_header, rotation_deg}], ``refused`` [{name, reason}],
            ``not_found`` (asked for, used by no footprint exported).
        """
        path = Path(library_path)
        if not path.is_file():
            return {"ok": False, "reason": f"no such library file: {library_path}"}
        bridge = get_bridge()
        if footprint_name:
            footprints = [footprint_name]
        else:
            listed = (
                await bridge.send_command_async(
                    "library.get_footprints", {"library_path": str(path)}
                )
                or {}
            )
            footprints = [
                f.get("name", "") for f in listed.get("footprints") or [] if f.get("name")
            ]
            if not footprints:
                return {
                    "ok": False,
                    "reason": "Altium listed no footprints in the library",
                    "altium": listed,
                }
        target = (
            Path(out_dir) if out_dir else (Path(bridge.config.workspace_dir) / "models" / path.stem)
        )
        return await footprint_export.extract_models(
            bridge,
            str(path),
            target,
            footprints=footprints,
            names=list(model_names or []) or None,
            overwrite=overwrite,
        )
