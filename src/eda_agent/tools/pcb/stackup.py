# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""PCB layer stack, layers, drill pairs and impedance.

Part of the pcb tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any

from ...bridge import get_bridge
from ...design import fab_library
from ...layout.stack_model import (
    drill_pair_stacks,
    impedance_by_stack,
    impedance_mode_edits,
    impedance_solve_report,
    read_stack_model,
)
from . import _layer_names, _stack_model, stack_manager_out_of_step, sync_stack_manager


def register(mcp):
    """Register these 33 pcb tools."""

    @mcp.tool()
    async def pcb_get_drill_pairs() -> dict[str, Any]:
        """List the board's drill layer pairs.

        Returns:
            ``count`` and ``pairs``: ``index``, ``low_layer``,
            ``high_layer``, ``description``, ``backdrill``,
            ``plot_drill_drawing``, ``plot_drill_guide``.
        """
        return await get_bridge().send_command_async("pcb.get_drill_pairs", {})

    @mcp.tool()
    async def pcb_set_drill_pair(
        index: int,
        backdrill: bool | None = None,
        plot_drill_drawing: bool | None = None,
        plot_drill_guide: bool | None = None,
    ) -> dict[str, Any]:
        """Mark a drill pair as a backdrill, and choose whether its drill
        drawing and drill guide are plotted.

        Args:
            index: The pair, from pcb_get_drill_pairs.
            backdrill, plot_drill_drawing, plot_drill_guide: True or
                False; omit to leave as it is.

        Returns:
            ``pair``, read back after the write.
        """
        params: dict[str, Any] = {"index": str(index)}
        for key, value in (
            ("backdrill", backdrill),
            ("plot_drill_drawing", plot_drill_drawing),
            ("plot_drill_guide", plot_drill_guide),
        ):
            if value is not None:
                params[key] = "true" if value else "false"
        if len(params) == 1:
            return {"ok": False, "reason": "give at least one setting"}
        return await get_bridge().send_command_async("pcb.set_drill_pair", params)

    @mcp.tool()
    async def pcb_add_drill_pair(low_layer: str, high_layer: str) -> dict[str, Any]:
        """Add a drill layer pair between two copper layers, for blind and
        buried vias.

        Args:
            low_layer, high_layer: Layer names as the board shows them
                ("Top Layer", "Mid-Layer 1", ...).

        Returns:
            ``count_before``, ``count_after`` and ``pairs`` (as
            pcb_get_drill_pairs lists them).
        """
        if not low_layer.strip() or not high_layer.strip():
            return {"ok": False, "reason": "low_layer and high_layer are required"}
        if low_layer.strip().lower() == high_layer.strip().lower():
            return {"ok": False, "reason": "low_layer and high_layer are the same"}
        return await get_bridge().send_command_async(
            "pcb.add_drill_pair", {"low_layer": low_layer.strip(), "high_layer": high_layer.strip()}
        )

    @mcp.tool()
    async def pcb_layer_stacks(
        action: str = "list",
        stack: str = "",
        name: str = "",
        flex: bool | None = None,
        layer: str = "",
        region: str = "",
    ) -> dict[str, Any]:
        """List or change the board's layer stacks for rigid-flex: each
        region uses one stack, and a flex region a stack with fewer
        copper layers.

        Args:
            action: list, create (name, flex), rename (stack, name),
                remove (stack), set_flex (stack, flex), enable_layer /
                disable_layer (stack, layer: a copper layer of the board),
                or assign (stack, region: give a board region this stack).
            stack: The stack to act on, by name.
            name: The new stack's name, or the new name.
            flex: Whether the stack is flex.
            layer: A copper layer name, e.g. "Top Layer".
            region: A board region's name.

        Returns:
            The rigid-flex setup afterwards (see pcb_get_board_regions).
        """
        action = action.strip().lower()
        needs = {
            "list": (),
            "create": (),
            "rename": ("stack", "name"),
            "remove": ("stack",),
            "set_flex": ("stack", "flex"),
            "enable_layer": ("stack", "layer"),
            "disable_layer": ("stack", "layer"),
            "assign": ("stack", "region"),
        }
        if action not in needs:
            return {"ok": False, "reason": "action is one of " + ", ".join(needs)}
        given = {
            "stack": stack.strip(),
            "name": name.strip(),
            "flex": "" if flex is None else ("true" if flex else "false"),
            "layer": layer.strip(),
            "region": region.strip(),
        }
        missing = [k for k in needs[action] if not given[k]]
        if missing:
            return {"ok": False, "reason": f"{action} needs " + ", ".join(missing)}
        params: dict[str, Any] = {"action": action}
        params.update({k: v for k, v in given.items() if v})
        return await get_bridge().send_command_async("pcb.layer_stacks", params)

    @mcp.tool()
    async def pcb_gloss(nets: list[str], mode: str = "gloss") -> dict[str, Any]:
        """Run Altium's Gloss (smooth and shorten the routing) or Retrace
        (re-run it at the current width and clearance rules) on the
        routing of the given nets, and report each net's track count and
        routed length before and after.

        Only these nets' tracks and arcs are touched: they are selected,
        the command runs on the selection, and the selection is cleared.
        Gloss can reshape copper routed by hand: check the result.

        Args:
            nets: Net names.
            mode: "gloss" or "retrace".

        Returns:
            ``mode``, ``selected`` and ``nets`` (``tracks_before`` /
            ``tracks_after``, ``length_before_mils`` /
            ``length_after_mils``).
        """
        items = [n.strip() for n in (nets or []) if n and n.strip()]
        if not items:
            return {"ok": False, "reason": "nets is required"}
        if any("\t" in n for n in items):
            return {"ok": False, "reason": "a net name cannot hold a tab"}
        mode = mode.strip().lower()
        if mode not in ("gloss", "retrace"):
            return {"ok": False, "reason": "mode is gloss or retrace"}
        return await get_bridge().send_command_async(
            "pcb.gloss", {"nets": "\t".join(items), "mode": mode}, timeout=300.0
        )

    @mcp.tool()
    async def pcb_physical_stack(style: int | None = None) -> dict[str, Any]:
        """Read the board's whole physical layer stack top down, as Altium's
        Layer Stack Manager shows it: copper, dielectric, solder mask,
        overlay and paste layers, each with its Z top, Z bottom and
        thickness in mils; a dielectric or mask layer also with its type
        (Altium's number), material, constant, loss tangent and stiffener
        flag. Also the stack style and the finished board thickness.

        Args:
            style: Set the stack style (Altium's number; read it first).

        Returns:
            ``style``, ``stacks_count``, ``total_thickness_mils`` and
            ``layers``. The layers are the master stack's; a rigid-flex
            board has one stack per kind of board region (``stacks_count``
            more than 1), each listed by pcb_layer_stack_manager.
        """
        params: dict[str, Any] = {}
        if style is not None:
            if style < 0:
                return {"ok": False, "reason": "style is 0 or more"}
            params["style"] = str(style)
        return await get_bridge().send_command_async("pcb.physical_stack", params)

    @mcp.tool()
    async def pcb_layer_stack_manager(
        include_model: str = "", compare: bool = True
    ) -> dict[str, Any]:
        """Read the Layer Stack Manager's own data for the open board.

        Nothing is written.

        pcb_physical_stack reads the board's layer objects (Z, thickness,
        material, constant). This reads the Layer Stack Manager's own data,
        which holds more: each layer's type (copper, core, prepreg,
        dielectric, solder_mask, overlay or other), material, thickness, dielectric
        constant, copper weight, and every named material / process
        property that has a value, such as glass construction, resin
        content, Tg, frequency, copper weight and process, or pullback;
        the drill pairs; the stack (symmetric, flex), via spans, drill
        spans and impedance profiles. The manager's provider is dropped
        first, so the read follows the board as it is now.

        Args:
            include_model: "" for none; "xml" adds the manager's model as
                its StackupDocument XML, "records" the same as |KEY=VALUE|
                records.
            compare: Also read pcb_physical_stack and report where the
                manager disagrees with the board's own stack
                (``out_of_step``). The manager keeps its own copy of the
                stack; once it has one, a script write to the board's
                stack (pcb_set_dielectric, pcb_modify_layer, a rebuild)
                does not reach it, and the manager goes on showing, and on
                its next apply writing back, the old values.
                pcb_sync_stack_manager brings it back in step.

        A rigid-flex board has one stack per kind of board region. The
        top-level layers and spans are the first stack's; with more than one
        stack, ``stacks`` gives every stack with its own layers and spans, and
        ``branches`` which stack each section of the board uses.

        Returns:
            ``layers`` (name, guid, type_id, type, material,
            thickness_mils, dielectric_constant, weight, enabled,
            properties), ``property_names``, ``drill_pairs`` (the board's
            own pairs: name, start_layer / stop_layer ids and their names,
            micro_via, back_drill, stacks), ``stacks`` (name, id, flex,
            region, layers, via_spans, drill_spans), ``branches``
            (name, sections: name, parent, stacks), ``stack`` (name, id,
            symmetric, flex),
            ``stacks_count``, ``stackup_type``, ``roughness_model``,
            ``via_spans`` (name, type, start_layer, stop_layer; before
            Altium 25 ``layers_read`` false instead of the two layers),
            ``drill_spans``, ``impedance_profiles`` (name, impedance_ohm)
            and, when asked, ``model``; with compare, ``out_of_step``
            (layer, field, board, stack_manager) and ``in_step``.
        """
        model = (include_model or "").strip().lower()
        if model not in ("", "xml", "records"):
            return {"ok": False, "reason": 'include_model is "", "xml" or "records"'}
        # The model holds every stack whole. A board with one stack needs
        # none of it, so it is read only when asked for or when the reply
        # counts more than one stack.
        bridge = get_bridge()
        params: dict[str, Any] = {"include_model": model} if model else {}
        result = await bridge.send_command_async("pcb.layer_stack_manager", params)
        multi = isinstance(result, dict) and int(result.get("stacks_count") or 1) > 1
        if multi and "layers" in result:
            stacks = None
            if model == "xml":
                try:
                    stacks = read_stack_model(result.get("model") or "")
                except (ValueError, SyntaxError):
                    stacks = None
            else:
                stacks, _ = await _stack_model(bridge)
            if stacks is not None:
                result["stacks"] = stacks["stacks"]
                result["branches"] = stacks["branches"]
                drill_pair_stacks(result.get("drill_pairs") or [], stacks["stacks"])
        if compare and isinstance(result, dict) and "layers" in result:
            physical = await bridge.send_command_async("pcb.physical_stack", {})
            diff = stack_manager_out_of_step(result, physical)
            result["out_of_step"] = diff
            result["in_step"] = not diff
        return result

    @mcp.tool()
    async def pcb_sync_stack_manager(dry_run: bool = True) -> dict[str, Any]:
        """Bring the Layer Stack Manager's own copy of the stack back in step
        with the board.

        Once a board carries the manager's copy, script writes to its stack
        (pcb_set_dielectric, pcb_modify_layer, a rebuild) do not reach it:
        the manager shows the old values and writes them back on its next
        apply, pcb_move_layer included. This writes the board's thickness,
        dielectric constant, material and core / prepreg type into the
        manager's model, loads it and applies it to the board, all through
        Altium; the board's own values do not change. A layer only one side
        has is refused: the manager's layers are added or removed in the
        Layer Stack Manager itself.

        Args:
            dry_run: Only list what would change (the default).

        The load gives every layer and impedance profile in the manager a
        new id; width and differential pair rules linked to a profile are
        linked to it again (``profile_rules``).

        Returns:
            ``in_step`` before, ``changes`` (layer, field, value) and, once
            run, ``in_step_after``, ``out_of_step_after``, ``symmetric`` and
            ``symmetric_after`` (Altium keeps a stack symmetric only when it
            is), ``rules_relinked`` and ``profile_rules`` (rule, profile,
            state: kept, relinked, failed or profile_gone). Refused:
            ``layers_differ``.
        """
        return await sync_stack_manager(get_bridge(), dry_run)

    @mcp.tool()
    async def pcb_compute_impedance(
        apply: bool = True,
        force: bool = False,
        modes: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Run Altium's impedance solver on the board's impedance profiles.

        The Layer Stack Manager's own field solver (its Impedance tab), run
        with no dialog. Widths and impedances set on a profile through
        pcb_impedance_profile_layer are not recalculated until it runs.

        What it solves on a line is that line's calculation mode, set in
        the Layer Stack Manager (``solves`` in the reply):
        "width": finds the trace width for the profile's target (a layer
        newly enabled on a profile starts this way); a pair keeps its gap.
        "gap": finds a pair's gap, the width kept.
        "impedance": works out the impedance of the width as it is (most
        existing lines); a width of 0 is skipped.
        ``modes`` changes that first: one entry per line, profile, layer,
        solve ("width", "gap" for a pair, "impedance") and, on a rigid-flex
        board, stack. The line must exist (the layer enabled on the
        profile); anything unclear is refused before anything is written.
        The change is loaded through the manager's model, which gives
        every id in the stack a new one; width and pair rules linked to a
        profile are linked to it again (``profile_rules``).

        With apply the results are written into the board, as the
        manager's own apply does; profile links in design rules are kept.
        The apply writes the manager's whole copy of the stack, so like
        pcb_move_layer it is refused while that copy disagrees with the
        board's stack (``out_of_step``; pcb_sync_stack_manager brings them
        in step), unless force.

        Args:
            apply: Write the solved values into the board (default).
                False only reports what the solver finds (no modes).
            force: Apply even when the Layer Stack Manager disagrees with
                the board's stack (its values are then written back).
            modes: Lines whose mode to change first, as above.

        Returns:
            ``applied``, ``solve_ms``, ``apply_ms`` and ``lines``, one per
            profile and layer: profile, stack, layer, solves, width_mils,
            gap_mils (pairs), ohms, target_ohms, error_percent,
            within_tolerance and ``changed`` (each value the solve changed,
            as [before, after]); ``lines_changed`` and
            ``outside_tolerance`` count them. With modes: ``modes_set``
            (profile, stack, layer, solve, was), ``rules_relinked`` and
            ``profile_rules``. Refused: ``out_of_step``, ``problems``.
        """
        modes = list(modes or [])
        if modes and not apply:
            return {
                "ok": False,
                "reason": (
                    "modes are written into the board's stack, and the "
                    "solve with them; they need apply"
                ),
            }
        bridge = get_bridge()
        manager: Any = None
        if modes:
            manager = await bridge.send_command_async(
                "pcb.layer_stack_manager", {"include_model": "records"}
            )
            if not isinstance(manager, dict) or not manager.get("model"):
                return {
                    "ok": False,
                    "reason": "the Layer Stack Manager's model could not be read",
                    "reply": manager,
                }
        if apply and not force:
            if manager is None:
                manager = await bridge.send_command_async("pcb.layer_stack_manager", {})
            physical = await bridge.send_command_async("pcb.physical_stack", {})
            diff = stack_manager_out_of_step(manager, physical)
            if diff:
                return {
                    "ok": False,
                    "reason": (
                        "the Layer Stack Manager disagrees with the board's "
                        "stack; an apply would write its values back over "
                        "the board's. pcb_sync_stack_manager brings it in "
                        "step (force=True applies anyway, apply=False only "
                        "solves)"
                    ),
                    "out_of_step": diff,
                }
        modes_set: list[dict[str, Any]] = []
        loaded: Any = None
        if modes:
            model, modes_set, problems = impedance_mode_edits(manager["model"], modes)
            if problems:
                return {"ok": False, "reason": "; ".join(problems), "problems": problems}
            if modes_set:
                loaded = await bridge.send_command_async(
                    "pcb.load_stack_manager_model", {"model": model}, timeout=120.0
                )
                if not isinstance(loaded, dict) or loaded.get("success") is False:
                    return loaded
        result = await bridge.send_command_async(
            "pcb.compute_impedance", {"apply": "true" if apply else "false"}, timeout=120.0
        )
        if not isinstance(result, dict) or "model_after" not in result:
            return result
        try:
            report = impedance_solve_report(
                result.get("model_before") or "", result.get("model_after") or ""
            )
        except (ValueError, SyntaxError) as exc:  # ET.ParseError is a SyntaxError
            return {
                "ok": False,
                "applied": result.get("applied"),
                "reason": f"the Layer Stack Manager's model did not parse: {exc}",
            }
        out = {
            "applied": result.get("applied"),
            "solve_ms": result.get("solve_ms"),
            "apply_ms": result.get("apply_ms"),
            **report,
        }
        if modes:
            out["modes_set"] = modes_set
            if isinstance(loaded, dict):
                out["rules_relinked"] = loaded.get("rules_relinked")
                out["profile_rules"] = loaded.get("profile_rules")
                out["symmetric_after"] = loaded.get("symmetric_after")
        return out

    @mcp.tool()
    async def pcb_make_layer_stack(
        layers: list[dict[str, Any]],
        dry_run: bool = True,
        board_path: str = "",
    ) -> dict[str, Any]:
        """Make the board's layer stack match a wanted one, copper and
        dielectrics, top to bottom.

        Copper first: outer layers renamed, inner ones kept where the wanted
        stack has the same kind in the same order (a plane keeps its pour),
        the rest dropped (refused when objects lie on them), new ones added
        as plain copper. Then each gap's dielectrics are trimmed to the
        wanted count and set. A dielectric cannot be added, so a gap with
        fewer than wanted is refused: plan one per gap.

        The board must be saved first. Any failure closes it unsaved and
        reopens it, which restores it. A run that matches also brings the
        Layer Stack Manager's own copy of the stack in step
        (``stack_manager``, as pcb_sync_stack_manager reports it); save
        afterwards.

        Args:
            layers: Top to bottom: ``{"kind": "copper", "name",
                "thickness_mils", "plane": false}`` or ``{"kind":
                "dielectric", "thickness_mils", "type": "core" | "prepreg",
                "constant", "loss_tangent", "material", "name"}``.
            dry_run: Only plan (the default).
            board_path: The .PcbDoc; it is brought to the front.

        Returns:
            ``wanted``, ``copper_edits`` (and ``dielectric_edits`` once run),
            ``mismatches`` (empty when the board reads as wanted), ``done``,
            ``stack_manager`` after a run that matches, and ``restored``
            after a failure.
        """
        from ...design.layer_stack_plan import (
            StackError,
            copper_round,
            dielectric_round,
            mismatches,
            read_wanted,
        )

        try:
            wanted = read_wanted(layers)
        except StackError as exc:
            return {"ok": False, "reason": str(exc)}
        bridge = get_bridge()
        if board_path:
            front = await bridge.send_command_async(
                "application.set_active_document", {"file_path": board_path}
            )
            if isinstance(front, dict) and front.get("success") is False:
                return {
                    "ok": False,
                    "reason": f"{board_path} could not be brought to the front",
                    "reply": front,
                }
        doc = await bridge.send_command_async("application.get_active_document", {}) or {}
        board = str(doc.get("file_path", "")) if isinstance(doc, dict) else ""
        if not board.lower().endswith(".pcbdoc"):
            return {"ok": False, "reason": "no board is in front; give board_path"}
        on_board = {"board_path": board}

        async def rows() -> list[dict[str, Any]]:
            reply = await bridge.send_command_async("pcb.physical_stack", {})
            return (reply or {}).get("layers", []) if isinstance(reply, dict) else []

        async def copper() -> list[dict[str, Any]]:
            reply = await bridge.send_command_async("pcb.copper_layers", on_board)
            return (reply or {}).get("layers", []) if isinstance(reply, dict) else []

        try:
            first = copper_round(await rows(), wanted, await copper())
        except StackError as exc:
            return {"ok": False, "reason": str(exc)}
        result: dict[str, Any] = {
            "board": board,
            "dry_run": dry_run,
            "wanted": [w.describe() for w in wanted],
            "copper_edits": first,
        }
        if dry_run:
            return result
        if doc.get("modified"):
            return {
                **result,
                "ok": False,
                "reason": "save the board first; a failed run is undone by reopening it",
            }

        async def apply(edit: dict[str, Any]) -> Any | None:
            """None when the edit held, else what Altium answered."""
            if edit["do"] == "drop":
                reply = await bridge.send_command_async(
                    "pcb.drop_stack_layer", {**on_board, "layer": edit["layer"]}
                )
                return (
                    None if isinstance(reply, dict) and reply.get("still_there") is False else reply
                )
            if edit["do"] == "rename":
                ask = {**on_board, "layer": edit["layer"], "rename_to": edit["to"]}
                if "thickness_mils" in edit:
                    ask["thickness_mils"] = repr(float(edit["thickness_mils"]))
                reply = await bridge.send_command_async("pcb.tune_copper_layer", ask)
                return None if isinstance(reply, dict) and reply.get("missed") == [] else reply
            if edit["do"] == "add":
                names_before = {c["name"] for c in await copper()}
                await bridge.send_command_async(
                    "pcb.add_layer", {"layer": edit["slot"], "below": edit["under"]}
                )
                added = [c["name"] for c in await copper() if c["name"] not in names_before]
                if len(added) != 1:
                    return {"added": added}
                reply = await bridge.send_command_async(
                    "pcb.tune_copper_layer",
                    {
                        **on_board,
                        "layer": added[0],
                        "rename_to": edit["name"],
                        "thickness_mils": repr(float(edit["thickness_mils"])),
                        "plain": "true",
                    },
                )
                return None if isinstance(reply, dict) and reply.get("missed") == [] else reply
            ask = {"layer": edit["layer"], "rename_to": edit["to"]}
            for key in ("type", "material"):
                if key in edit:
                    ask[key] = str(edit[key])
            for key in ("thickness_mils", "constant", "loss_tangent"):
                if key in edit:
                    ask[key] = repr(float(edit[key]))
            reply = await bridge.send_command_async("pcb.set_dielectric", ask)
            return None if isinstance(reply, dict) and not reply.get("not_applied") else reply

        trouble: dict[str, Any] | None = None
        for edit in first:
            answer = await apply(edit)
            if answer is not None:
                trouble = {"edit": edit, "reply": answer}
                break
        if trouble is None:
            try:
                result["dielectric_edits"] = dielectric_round(await rows(), wanted)
            except StackError as exc:
                trouble = {"edit": "dielectrics", "reply": str(exc)}
        for edit in result.get("dielectric_edits", []) if trouble is None else []:
            answer = await apply(edit)
            if answer is not None:
                trouble = {"edit": edit, "reply": answer}
                break
        result["mismatches"] = None if trouble else mismatches(await rows(), wanted)
        result["failed"] = trouble
        result["done"] = trouble is None and not result["mismatches"]
        if result["done"]:
            # The rebuild does not reach the Layer Stack Manager's own copy of
            # the layers it kept; bring that copy in step before the save.
            result["stack_manager"] = await sync_stack_manager(bridge)
        if not result["done"]:
            await bridge.send_command_async(
                "application.close_document", {"file_path": board, "discard": "true"}
            )
            await bridge.send_command_async(
                "generic.run_process",
                {
                    "process": "WorkspaceManager:OpenObject",
                    "params": f"ObjectKind=Document|FileName={board}",
                },
            )
            result["restored"] = True
        return result

    @mcp.tool()
    async def pcb_set_dielectric(
        layer: str,
        dielectric_type: int | None = None,
        material: str | None = None,
        constant: float | None = None,
        loss_tangent: float | None = None,
        thickness_mils: float | None = None,
        stiffener: bool | None = None,
        rename_to: str | None = None,
    ) -> dict[str, Any]:
        """Set a dielectric or solder mask (coverlay) layer of the stack:
        its type (Altium's number), material, dielectric constant (Dk),
        loss tangent (Df), thickness and whether it is a stiffener. Each
        value is read back; any that did not take is in ``not_applied``.
        The Layer Stack Manager's own copy of the stack is then brought in
        step (``stack_manager``, as pcb_sync_stack_manager reports it).

        Args:
            layer: The layer's name as pcb_physical_stack lists it.
            rename_to: Its new name.
        """
        if not layer.strip():
            return {"ok": False, "reason": "layer is required"}
        params: dict[str, Any] = {"layer": layer.strip()}
        if dielectric_type is not None:
            if dielectric_type < 0:
                return {"ok": False, "reason": "dielectric_type is 0 or more"}
            params["type"] = str(dielectric_type)
        if material is not None:
            params["material"] = material
        for key, value, low in (
            ("constant", constant, 1.0),
            ("loss_tangent", loss_tangent, 0.0),
            ("thickness_mils", thickness_mils, 0.0),
        ):
            if value is not None:
                if value < low:
                    return {"ok": False, "reason": f"{key} is {low} or more"}
                params[key] = repr(float(value))
        if stiffener is not None:
            params["stiffener"] = "true" if stiffener else "false"
        if rename_to is not None:
            if not rename_to.strip():
                return {"ok": False, "reason": "rename_to is empty"}
            params["rename_to"] = rename_to.strip()
        if len(params) == 1:
            return {"ok": False, "reason": "nothing to set"}
        bridge = get_bridge()
        reply = await bridge.send_command_async("pcb.set_dielectric", params)
        if isinstance(reply, dict) and reply.get("success") is not False:
            # The write does not reach the Layer Stack Manager's own copy.
            reply["stack_manager"] = await sync_stack_manager(bridge)
        return reply

    @mcp.tool()
    async def pcb_impedance_profile(
        action: str,
        profile: str,
        name: str = "",
        target_ohms: float | None = None,
        tolerance: float | None = None,
        differential: bool | None = None,
        coplanar: bool | None = None,
    ) -> dict[str, Any]:
        """Create, change or remove an impedance profile in the Layer Stack
        Manager. pcb_get_impedance_profiles reads them, with the width
        Altium's solver works out per layer; pcb_impedance_profile_layer
        sets a profile's limits on one layer.

        Args:
            action: create, set or remove.
            profile: The profile's name (the new one's, for create).
            name: A new name (set).
            target_ohms: The target impedance.
            tolerance: The tolerance, in percent.
            differential: A differential pair profile.
            coplanar: Coplanar (reference copper beside the trace).

        Returns:
            ``profiles_before``, ``profiles_after`` and ``not_applied``.
        """
        action = action.strip().lower()
        if action not in ("create", "set", "remove"):
            return {"ok": False, "reason": "action is create, set or remove"}
        if not profile.strip():
            return {"ok": False, "reason": "profile is required"}
        params: dict[str, Any] = {"action": action, "profile": profile.strip()}
        if name.strip():
            params["name"] = name.strip()
        for key, value in (("target_ohms", target_ohms), ("tolerance", tolerance)):
            if value is not None:
                if value <= 0:
                    return {"ok": False, "reason": f"{key} is more than 0"}
                params[key] = repr(float(value))
        for key, value in (("differential", differential), ("coplanar", coplanar)):
            if value is not None:
                params[key] = "true" if value else "false"
        return await get_bridge().send_command_async("pcb.impedance_profile", params)

    @mcp.tool()
    async def pcb_impedance_profile_layer(
        profile: str,
        layer: str,
        enabled: bool | None = None,
        width_locked: bool | None = None,
        gap_locked: bool | None = None,
        width_mils: float | None = None,
        min_width_mils: float | None = None,
        max_width_mils: float | None = None,
        gap_mils: float | None = None,
        min_gap_mils: float | None = None,
        max_gap_mils: float | None = None,
        clearance_to_plane_mils: float | None = None,
        use_solder_mask: bool | None = None,
        mask_between_mils: float | None = None,
        mask_on_top_mils: float | None = None,
        top_reference: str = "",
        bottom_reference: str = "",
    ) -> dict[str, Any]:
        """Read, or set, one impedance profile's settings on one layer:
        whether it applies there, the trace width (locked, or worked out by
        Altium within its limits), the pair gap and its limits, clearance
        to plane for coplanar work, and how the solder mask over the trace
        is modelled. Every value set is read back.

        Args:
            profile: The profile's name.
            layer: The copper layer's name.
            top_reference, bottom_reference: The layers the solver takes
                as the trace's return above and below it ("none" clears
                one), as on a stack whose ground is a poured signal layer.

        A layer the profile does not hold yet is added to it
        (``layer_added``); it starts disabled with no width until Altium's
        solver runs in the Layer Stack Manager.

        Returns:
            The layer's settings with ``calculated_ohms`` (a maximum of
            ``null`` is no limit), and ``not_applied``.
        """
        if not profile.strip() or not layer.strip():
            return {"ok": False, "reason": "profile and layer are required"}
        params: dict[str, Any] = {"profile": profile.strip(), "layer": layer.strip()}
        for key, value in (
            ("top_reference", top_reference),
            ("bottom_reference", bottom_reference),
        ):
            if value.strip():
                params[key] = value.strip()
        for key, value in (
            ("enabled", enabled),
            ("width_locked", width_locked),
            ("gap_locked", gap_locked),
            ("use_solder_mask", use_solder_mask),
        ):
            if value is not None:
                params[key] = "true" if value else "false"
        for key, value in (
            ("width_mils", width_mils),
            ("min_width_mils", min_width_mils),
            ("max_width_mils", max_width_mils),
            ("gap_mils", gap_mils),
            ("min_gap_mils", min_gap_mils),
            ("max_gap_mils", max_gap_mils),
            ("clearance_to_plane_mils", clearance_to_plane_mils),
            ("mask_between_mils", mask_between_mils),
            ("mask_on_top_mils", mask_on_top_mils),
        ):
            if value is not None:
                if value < 0:
                    return {"ok": False, "reason": f"{key} is 0 or more"}
                params[key] = repr(float(value))
        reply = await get_bridge().send_command_async("pcb.impedance_profile_layer", params)
        if isinstance(reply, dict):
            # Altium keeps "no limit" as the largest coordinate, 214748.36 mils.
            for key in ("max_width_mils", "max_gap_mils"):
                if isinstance(reply.get(key), (int, float)) and reply[key] > 200000:
                    reply[key] = None
        return reply

    @mcp.tool()
    async def pcb_via_structures(limit: int = 200) -> dict[str, Any]:
        """How the board's vias are protected and drilled: each via's
        IPC-4761 type (0 = none .. 12, named as in lib_set_via_properties)
        and its features (tenting, plugging, filling and capping, each with
        side and material; Altium's numbers) and its back drilling (stub
        lengths and hole oversize). Vias that agree are counted together.

        Args:
            limit: The most distinct kinds listed.

        Returns:
            ``vias`` and ``structures`` (``vias``, ``structure_type``,
            ``structure``, ``structure_label``, ``features``,
            ``back_drilled``, ``top_stub_mils``, ``bottom_stub_mils``,
            ``oversize_mils``).
        """
        if limit < 1:
            return {"ok": False, "reason": "limit is 1 or more"}
        return await get_bridge().send_command_async("pcb.via_structures", {"limit": str(limit)})

    @mcp.tool()
    async def pcb_move_tracks_to_layer(
        net_name: str,
        target_layer: str,
        via_size_mils: float = 50,
        via_hole_mils: float = 28,
    ) -> dict[str, Any]:
        """Move all tracks of a net to one layer, adding vias where needed.

        Relayers every track of `net_name` onto `target_layer`, then drops a
        via at each same-net single-layer (SMD) pad that is NOT on the target
        layer, since that pad can now only connect through a layer change.
        Multilayer (through-hole) pads need no via. This flattens a net's
        routing onto one layer, so use it deliberately. Tracks only (arcs
        stay where they are), and every track of the net moves: those
        inside footprints and a hatched pour's tracks too.

        Args:
            net_name: Net whose tracks move.
            target_layer: Destination signal layer (e.g. "BottomLayer").
            via_size_mils: Via pad diameter for added vias (default 50).
            via_hole_mils: Via hole diameter (default 28).

        Returns:
            {"net", "target_layer", "moved", "vias_added"}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.move_tracks_to_layer",
            {
                "net_name": net_name,
                "target_layer": target_layer,
                "via_size_mils": str(via_size_mils),
                "via_hole_mils": str(via_hole_mils),
            },
            timeout=120.0,
        )

    @mcp.tool()
    async def pcb_get_layer_stackup() -> dict[str, Any]:
        """Get the full PCB layer stackup information.

        Returns copper layers with thickness, dielectric type/height/constant,
        and board name.

        Returns:
            Dictionary with "layers" array (each with name, order,
            copper_thickness_mils, dielectric_type, dielectric_height_mils,
            dielectric_constant), "layer_count", and "board_name"
        """
        from ...bridge.stackup import layer_stackup

        return await layer_stackup(get_bridge())

    @mcp.tool()
    async def pcb_get_impedance_profiles() -> dict[str, Any]:
        """Read the impedance profiles in the active board's Layer Stack Manager.

        Altium's field-solver figures: per profile and layer, the trace
        width (and pair gap) it chose, the impedance it calculated and its
        error from the target.

        Returns:
            ``profile_count``, ``read_errors`` (fields this build would
            not report) and ``profiles``: each with ``name``,
            ``target_ohms``, ``tolerance``, ``differential`` and
            ``layers``: ``layer``, ``stack`` (a rigid-flex board has one
            stack per kind of board region, each with its own lines),
            ``enabled``, ``trace_width_mils``, ``diff_pair_gap_mils``,
            ``calculated_impedance_ohms``, ``impedance_error``,
            ``etch_factor``, ``propagation_speed``, ``line_type`` and the
            ``top_reference`` / ``bottom_reference`` layers. A board with
            no profiles returns an empty list. Stack names, line types and
            references come from the Layer Stack Manager's model; when it
            cannot be read (below AD 22) rows keep only ``stack_index``.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_impedance_profiles", {})
        if isinstance(result, dict) and result.get("profiles"):
            stacks, why = await _stack_model(bridge)
            if stacks is None:
                result["stacks_note"] = why
            else:
                impedance_by_stack(result["profiles"], stacks)
        return result

    @mcp.tool()
    async def pcb_plane_state() -> dict[str, Any]:
        """For each internal plane layer, whether Altium holds it poured."""
        return await get_bridge().send_command_async("pcb.plane_state", {})

    @mcp.tool()
    async def pcb_add_layer(
        layer: str, above: str = "", below: str = "", reopen: bool = True
    ) -> dict[str, Any]:
        """Insert a copper layer into the PCB layer stack, then save and
        reopen the board so every via counts on the new layer.

        Valid names include MidLayer1..MidLayer30 (signal layers) and
        InternalPlane1..InternalPlane16 (power / ground planes). Top / Bottom
        are always present, they cannot be added; a layer already in the
        stack is refused (ALREADY_IN_STACK) and nothing is saved. With ``above`` or
        ``below`` (a layer already in the stack) it goes in at that place;
        otherwise Altium chooses.

        THIS SAVES THE BOARD, with every change made to it so far. A via
        placed since the board was opened does not count on a layer added
        after it was opened until the board is loaded again, and a pour
        there that removes dead copper stays empty. ``reopen=False`` adds
        the layer without saving: vias loaded with the board count at
        once, the others after a save and reopen (``note``).

        Args:
            layer: Layer name, e.g. "MidLayer1", "InternalPlane1"
            above: Put it directly above this layer.
            below: Put it directly below this layer.
            reopen: Save, close and reopen the board after the insert.

        Returns:
            ``layer`` and ``stack_order``, the copper layers top down;
            ``vias_refreshed``: free vias taken off the board and added
            back (a via in a component is left, ``vias_in_components``);
            ``reopened`` with ``saved``. ``reopened`` false carries
            ``reopen_stage`` and ``reopen_reason`` (a board never saved to
            a file is one) and the ``note``: the layer is in, the board
            is as it was left.
        """
        import os

        from ...bridge.reopen import save_close_reopen

        if above.strip() and below.strip():
            return {"ok": False, "reason": "give above or below, not both"}
        params: dict[str, Any] = {"layer": layer}
        if above.strip():
            params["above"] = above.strip()
        if below.strip():
            params["below"] = below.strip()
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.add_layer", params)
        if not reopen or not (isinstance(result, dict) and result.get("success")):
            return result
        path = str(result.get("file_path") or "")
        if not os.path.isfile(path):
            return {
                **result,
                "reopened": False,
                "reopen_stage": "save",
                "reopen_reason": "the board is not saved to a file yet",
            }
        done = await save_close_reopen(bridge, path)
        if not done["ok"]:
            return {
                **result,
                "reopened": False,
                "saved": done["saved"],
                "reopen_stage": done.get("stage"),
                "reopen_reason": done.get("reason") or done.get("close"),
            }
        out = {k: v for k, v in result.items() if k != "note"}
        return {**out, "saved": True, "reopened": True}

    @mcp.tool()
    async def pcb_move_layer(
        layer: str,
        direction: str,
        steps: int = 1,
        alone: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """Move a layer up or down the board's layer stack.

        Moves it one or more places and writes the new order into the board.

        This is the Layer Stack Manager's own intelligent move: the layer
        swaps with its neighbour of the same kind (copper with copper) and
        the dielectrics between them go with it. Objects stay on their
        layers, so the routing on a moved layer moves with it. A move that
        would leave the stack is refused; the moves done before it stay.

        On a symmetric stack the move is mirrored on the opposite half
        (moving L2 down also swaps the matching layers near the bottom),
        unless ``alone`` is set: symmetry is then switched off for the move
        and asked back on afterwards. Altium keeps a stack marked symmetric
        only when it is: after a move alone that leaves it lopsided it
        stays non-symmetric (``symmetric_after``).

        The move goes through the Layer Stack Manager's own copy of the
        stack and writes that copy into the board. Once a board carries
        that copy, script writes to the board's stack (pcb_set_dielectric,
        pcb_modify_layer, a rebuild) do not reach it, and a move would put
        the old values back. So the two are compared first and the move is
        refused while they disagree (``out_of_step``, as
        pcb_layer_stack_manager reports it; pcb_sync_stack_manager brings
        them in step); ``force`` moves anyway.

        Args:
            layer: The layer's name as the stack shows it, e.g. "Layer 2".
            direction: "up" or "down".
            steps: How many places, 1 to 64.
            alone: Move only this layer on a symmetric stack.
            force: Move even when the Layer Stack Manager disagrees with
                the board's stack (its values are then written back).

        Returns:
            ``layer``, ``direction``, ``steps_requested``, ``steps_done``,
            ``refused`` (the next move was refused), ``symmetric`` (the
            stack was symmetric), ``alone``, ``mirrored`` (the opposite
            layers moved too), ``symmetric_after``, ``order_before`` /
            ``order_after`` (the board's copper layers top down) and
            ``stack``; refused for disagreement: ``out_of_step``.
        """
        if not layer.strip():
            return {"ok": False, "reason": "layer is required"}
        direction = direction.strip().lower()
        if direction not in ("up", "down"):
            return {"ok": False, "reason": "direction is up or down"}
        if isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= 64:
            return {"ok": False, "reason": "steps is a whole number from 1 to 64"}
        bridge = get_bridge()
        if not force:
            manager = await bridge.send_command_async("pcb.layer_stack_manager", {})
            physical = await bridge.send_command_async("pcb.physical_stack", {})
            diff = stack_manager_out_of_step(manager, physical)
            if diff:
                return {
                    "ok": False,
                    "reason": (
                        "the Layer Stack Manager disagrees with the board's "
                        "stack; a move would write its values back over the "
                        "board's. pcb_sync_stack_manager brings it in step "
                        "(force=True moves anyway)"
                    ),
                    "out_of_step": diff,
                }
        params: dict[str, Any] = {
            "layer": layer.strip(),
            "direction": direction,
            "steps": str(steps),
            "alone": "true" if alone else "false",
        }
        return await bridge.send_command_async("pcb.move_layer", params, timeout=120.0)

    @mcp.tool()
    async def pcb_remove_layer(layer: str) -> dict[str, Any]:
        """Remove a copper layer from the PCB layer stack.

        Does nothing if the layer is not in the stack.

        Args:
            layer: Layer name, e.g. "MidLayer1", "InternalPlane2"

        Returns:
            Dictionary confirming the layer was removed.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.remove_layer", {"layer": layer})
        return result

    @mcp.tool()
    async def pcb_modify_layer(
        layer: str,
        name: str = "",
        copper_thickness_mils: float = 0,
        dielectric_type: str = "",
        dielectric_height_mils: float = 0,
        dielectric_constant: float = 0.0,
        dielectric_material: str = "",
    ) -> dict[str, Any]:
        """Tune properties on an existing copper layer.

        Only the values given (non-empty, non-zero) are applied.

        Args:
            layer: Target layer name, e.g. "MidLayer1"
            name: New layer name (optional)
            copper_thickness_mils: New copper thickness in mils (optional);
                fractions are kept, 1 oz is 1.378
            dielectric_type: "none" | "core" | "prepreg" | "surface" (optional)
            dielectric_height_mils: New dielectric height in mils (optional);
                fractions are kept
            dielectric_constant: New Dk value (optional)
            dielectric_material: New dielectric material string (optional)

        Returns:
            Dictionary confirming the changes, and ``stack_manager``: the
            Layer Stack Manager's own copy of the stack brought in step, as
            pcb_sync_stack_manager reports it.
        """
        bridge = get_bridge()
        params: dict[str, str] = {"layer": layer}
        if name:
            params["name"] = name
        if copper_thickness_mils:
            params["copper_thickness_mils"] = f"{copper_thickness_mils:g}"
        if dielectric_type:
            params["dielectric_type"] = dielectric_type
        if dielectric_height_mils:
            params["dielectric_height_mils"] = f"{dielectric_height_mils:g}"
        if dielectric_constant:
            params["dielectric_constant"] = str(dielectric_constant)
        if dielectric_material:
            params["dielectric_material"] = dielectric_material
        result = await bridge.send_command_async("pcb.modify_layer", params)
        if isinstance(result, dict) and result.get("success") is not False:
            # The write does not reach the Layer Stack Manager's own copy.
            result["stack_manager"] = await sync_stack_manager(bridge)
        return result

    @mcp.tool()
    async def pcb_check_stackup(
        template: str,
        thickness_tol_pct: float = 5.0,
        er_tol: float = 0.05,
    ) -> dict[str, Any]:
        """Compare the active board's stack-up with a fab stack-up.

        Reads the board (``pcb_get_layer_stackup``) and compares copper
        thickness, the dielectric height under each copper layer and its
        Dk with the template (``design_list_stackups``). The board keeps
        one dielectric per copper gap; a template gap of several plies is
        summed (heights) and thickness-weighted (Dk) first, so a correct
        board is not reported wrong for having fewer entries. A different
        copper count is ONE finding. Read only.

        Args:
            template: stack-up name, e.g. "JLC04161H-7628"
            thickness_tol_pct: allowed difference in thickness, percent
            er_tol: allowed difference in Dk

        Returns:
            ``{"ok": True, "matches": bool, "findings": [...], "board":
            {...}}`` or the bridge's error.
        """
        from ...bridge.stackup import layer_stackup

        board = await layer_stackup(get_bridge())
        if not isinstance(board, dict) or "layers" not in board:
            return {"ok": False, "reason": "could not read the board stack-up", "board": board}
        got = fab_library.compare_stackup(
            board, template, thickness_tol_pct=thickness_tol_pct, er_tol=er_tol
        )
        got["board"] = board.get("board_name")
        return got

    @mcp.tool()
    async def pcb_apply_stackup_template(
        template: str,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Give the active board a fab stack-up's thicknesses and Dk.

        A dry run by default: it returns the ``pcb_modify_layer`` calls it
        would make. With ``dry_run=False`` it makes them, each read back.
        Existing layers only: a board with a different copper count is
        refused (add or remove layers first). If a call fails part way,
        the result says which layers changed and which did not.

        Args:
            template: stack-up name, e.g. "JLC04161H-7628"
            dry_run: True to only plan (default)

        Returns:
            ``{"ok", "template", "calls", "dry_run"}``, plus per-layer
            ``results`` and ``changed`` / ``not_changed`` when applied.
        """
        from ...bridge.stackup import layer_stackup

        bridge = get_bridge()
        board = await layer_stackup(bridge)
        if not isinstance(board, dict) or "layers" not in board:
            return {"ok": False, "reason": "could not read the board stack-up", "board": board}
        plan = fab_library.plan_apply(board, template)
        if not plan["ok"] or dry_run:
            return {**plan, "dry_run": dry_run}
        results, changed, not_changed = [], [], []
        for call in plan["calls"]:
            params = {k: (f"{v:g}" if isinstance(v, float) else str(v)) for k, v in call.items()}
            try:
                res = await bridge.send_command_async("pcb.modify_layer", params)
            except Exception as exc:  # noqa: BLE001 - the error goes into the result
                res = {"success": False, "error": str(exc)}
            results.append({"layer": call["layer"], "result": res})
            ok = (
                isinstance(res, dict)
                and res.get("success") is not False
                and not res.get("rejected")
                and "error" not in res
            )
            (changed if ok else not_changed).append(call["layer"])
        return {
            "ok": not not_changed,
            "template": plan["template"],
            "dry_run": False,
            "calls": plan["calls"],
            "results": results,
            "changed": changed,
            "not_changed": not_changed,
        }

    @mcp.tool()
    async def pcb_set_plane_net(layer: str, net: str) -> dict[str, Any]:
        """Tie an internal plane layer to a net.

        A plane's net belongs to the layer; a polygon poured on a plane
        connects nothing.

        The net must exist on the board. A signal layer is refused
        (``NOT_A_PLANE``) and a layer the board lacks is ``UNKNOWN_LAYER``;
        "Internal Plane 1" and "InternalPlane1" both work. The net is
        read back, and if it did not take the reply is ``success: false``,
        ``applied: false``, with the board left unmarked.

        Args:
            layer: Internal plane layer, e.g. "InternalPlane1" or the name
                the stackup reports for it
            net: Existing net name to tie the plane to, e.g. "PGND"

        Returns:
            Dictionary with "success", "layer" (the RESOLVED layer),
            "layer_name", "net", "net_readback", "applied", "route" (which
            write took) and "note".
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.set_plane_net", {"layer": layer, "net": net})
        return result

    @mcp.tool()
    async def pcb_set_layer_visibility(
        layer: str = "",
        visible: bool = True,
        layers: Any | None = None,
    ) -> dict[str, Any]:
        """Show or hide a PCB layer, or several.

        Args:
            layers: Several layer names to set at once (a list, or a JSON
                list as text), instead of ``layer``.
            layer: Layer name string, e.g.:
                Copper: "TopLayer", "BottomLayer", "MidLayer1"-"MidLayer30"
                Overlay: "TopOverlay", "BottomOverlay"
                Mask: "TopPaste", "BottomPaste", "TopSolder", "BottomSolder"
                Plane: "InternalPlane1"-"InternalPlane16"
                Other: "DrillGuide", "DrillDrawing", "MultiLayer",
                       "KeepOutLayer", "Mechanical1" and up, or the
                       board's own name for a layer
            visible: True to show, False to hide

        Returns:
            Dictionary with layer name and visibility state
        """
        bridge = get_bridge()
        names = _layer_names(layer, layers)
        if not names:
            return {"success": False, "error": "give a layer, or layers"}
        if len(names) == 1:
            return await bridge.send_command_async(
                "pcb.set_layer_visibility",
                {"layer": names[0], "visible": "true" if visible else "false"},
            )
        results = []
        for name in names:
            results.append(
                await bridge.send_command_async(
                    "pcb.set_layer_visibility",
                    {"layer": name, "visible": "true" if visible else "false"},
                )
            )
        failed = [
            n
            for n, r in zip(names, results, strict=False)
            if isinstance(r, dict) and r.get("success") is False
        ]
        return {
            "success": not failed,
            "visible": visible,
            "layers": names,
            "failed": failed,
            "results": results,
        }

    @mcp.tool()
    async def pcb_get_mech_layer_names(
        count_primitives: bool = True,
    ) -> dict[str, Any]:
        """Every enabled mechanical layer on the board, and what is on it.

        ``primitive_count`` counts what sits on each layer: 0 is a spare
        layer, -1 not counted. Every enabled layer is listed, shown or
        not (``displayed``). ``kind`` is what the layer is FOR; a kind
        belongs to one layer (a paired kind to the pair), so assigning it
        moves it. ``kind_id`` -1 means this build has no layer kinds.

        Args:
            count_primitives: Count what sits on each layer. The board is
                walked once per enabled layer, so pass False when only
                the names are wanted.

        Returns:
            Dict with ``mechanical_layers`` (each: layer, number, name,
            enabled, displayed, kind, kind_id, partner_layer -- the
            enabled layer it is paired with, or None -- and
            primitive_count),
            ``count``, ``occupied_count``, ``counted_primitives`` and
            ``scanned_to``, the layer number the scan stopped at.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.get_mech_layer_names",
            {"count_primitives": "true" if count_primitives else "false"},
        )

    @mcp.tool()
    async def pcb_set_mech_layers(
        layers: list[dict[str, Any]],
        tidy_pairs: bool = False,
        timeout: float = 180.0,
    ) -> dict[str, Any]:
        """Name, enable and kind the mechanical layers of the open BOARD.

        The board counterpart of ``lib_set_mech_layers`` (which refuses
        a PcbDoc). Every change is read back, and one that did not take
        is reported against its layer.

        A kind ending in Top or Bottom belongs to the layer PAIR, stored
        without the side ("Courtyard Top" is pair kind "Courtyard"):
        give both sides in one call and they are paired and given the
        kind. Single kinds such as "Fab Notes" need no partner.

        Read ``pcb_get_mech_layer_names`` first: moving a kind off a
        layer whose ``primitive_count`` is not 0 orphans that geometry
        from anything that finds the layer by purpose.

        Args:
            layers: One dict per layer. Keys: ``layer`` (required, e.g.
                "Mechanical13"), and any of ``name``, ``enabled``
                (bool), ``kind`` (e.g. "Courtyard Top"). A layer with
                none of the three is reported as nothing asked for.
            tidy_pairs: Remove layer pairs no kind justifies. Off by
                default, because it REMOVES pairs.
            timeout: Seconds.

        Returns:
            Dict with ``document``, ``layers`` (each: layer, changed,
            problem), ``changed``, ``failed``, ``kinds_displaced``,
            ``pairs_removed``, ``pairs_tidied``, ``pairs_scanned_to`` and
            ``timing`` (ops_ms, tidy_ms, refresh_ms, holder_probes).
        """
        from ..library import _encode_layer_ops

        encoded = _encode_layer_ops(layers)
        if isinstance(encoded, dict):
            return encoded

        params: dict[str, Any] = {"layers": encoded}
        if tidy_pairs:
            params["tidy_pairs"] = "true"

        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.set_mech_layers",
            params,
            timeout=timeout,
        )
        return result or {}

    @mcp.tool()
    async def pcb_get_layer_display() -> dict[str, Any]:
        """Visibility and colour for every layer on the active board.

        Covers signal, plane, mechanical, mask, paste, silk, keepout and
        multilayer. Each entry gives the internal ``layer`` id, the user's
        ``name`` for it, whether it is ``visible``, ``in_stack``
        (a mid layer the stack does not use still reads as displayed), and
        its colour both as Altium's raw integer and as ``color_hex``.

        ``color_hex`` is #RRGGBB; the raw integer is byte-reversed.

        Returns:
            Dict with ``layers``, ``count`` and ``visible_count``.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.get_layer_display", {})

    @mcp.tool()
    async def pcb_layer_view(
        show: Any | None = None,
        hide: Any | None = None,
        lock: Any | None = None,
        unlock: Any | None = None,
        current_layer: str = "",
        single_layer_mode: bool | None = None,
    ) -> dict[str, Any]:
        """Read the board view, and change it in one call.

        With no arguments it only reads. The reply lists every layer with
        ``visible``, Mechanical17 and up included (enabled ones only), and
        for a mechanical layer ``single_layer_lock``: whether it stays drawn
        in single layer mode (the Ctrl+click lock in View Configuration).
        It also gives ``current_layer`` and ``single_layer_mode``, which is
        enough to put a view back the way it was.

        With a PcbLib in front it reads and changes the library's own
        view, the footprint being edited, never another open board.

        Args:
            show: Layers to display (a list, or text with commas).
            hide: Layers to hide.
            lock: Mechanical layers to keep drawn in single layer mode.
            unlock: Mechanical layers to release from that.
            current_layer: The layer to make current.
            single_layer_mode: True or False to switch single layer mode.

        A layer is a stack name, an id such as "Mechanical21", or the
        user's name of any mechanical layer. Every write is read back:
        ``not_applied`` lists what did not take, ``unknown_layers`` the
        names that matched no layer. View state only; the board is not
        marked modified.
        """
        params: dict[str, str] = {}
        for key, value in (("show", show), ("hide", hide), ("lock", lock), ("unlock", unlock)):
            names = _layer_names("", value)
            if names:
                params[key] = ",".join(names)
        if current_layer:
            params["current_layer"] = current_layer
        if single_layer_mode is not None:
            params["single_layer_mode"] = "true" if single_layer_mode else "false"
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.layer_view", params)

    @mcp.tool()
    async def pcb_layer_info(
        names: Any | None = None,
        used_layers: bool = False,
    ) -> dict[str, Any]:
        """Plain facts about the board's layers. Reads only.

        Always gives ``signal_layer_count`` (the layer stack's own count)
        and ``electrical_layers``, the copper and plane layers in stack
        order. Each layer has ``id`` (Altium's layer number), ``token``
        (Altium's name for it, as "Top Layer"), ``layer`` (the name the
        other pcb_ tools take, as "TopLayer"), ``name`` (the user's name),
        ``plane``, and ``used``: whether any primitive sits on it.

        With a PcbLib in front it reads the library's own board, the
        footprint being edited, never another open board.

        Args:
            names: Layer names to look up (a list, or text with commas),
                converted the way Altium's scripts convert one. Each comes
                back under ``names`` with ``asked`` and the fields above,
                or ``unknown`` true when Altium knows no layer by it.
                ``matches`` is false when Altium took the name for a layer
                whose token, name and user name all differ from it.
            used_layers: True to add ``used_layers``: every layer anything
                sits on, Mechanical17 and up included, enabled or not.
        """
        params: dict[str, str] = {}
        asked = _layer_names("", names)
        if asked:
            params["names"] = ",".join(asked)
        if used_layers:
            params["used_layers"] = "true"
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.layer_info", params)

    @mcp.tool()
    async def pcb_set_layer_color(layer: str, color: str) -> dict[str, Any]:
        """Recolour one layer.

        Read back before success is reported. Colour is a display setting
        of the installation, not saved in the board.

        Args:
            layer: Layer name, e.g. "TopOverlay" or "Mechanical13".
            color: Colour as "#RRGGBB".

        Returns:
            Dict with ``layer``, ``color`` and ``color_hex``.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.set_layer_color", {"layer": layer, "color": color}
        )

    @mcp.tool()
    async def pcb_set_mech_layer_kind(
        layer: str, kind: str, partner_layer: str = ""
    ) -> dict[str, Any]:
        """Set what a mechanical layer is FOR, not what it is called.

        Naming a layer "Courtyard Top" does not make it one: courtyard
        checks, assembly drawings, 3D bodies and via treatments read the
        KIND. A single kind ("Fab Notes") moves off any layer holding it
        (``cleared_from``). A kind ending in Top or Bottom belongs to a
        layer PAIR and needs ``partner_layer``; it moves off any other
        pair holding it (``pairs_released``). The write is read back.

        Args:
            layer: Mechanical layer, e.g. "Mechanical13".
            kind: e.g. "Courtyard Top", "Assembly Top", "3D Body Top",
                "Fab Notes", "Not Set", or a bare number. Read the
                current kinds with ``pcb_get_mech_layer_names``.
            partner_layer: The layer for the other side; required for a
                Top or Bottom kind.

        Returns:
            Dict with ``layer``, ``kind``, ``kind_id``, ``paired``,
            ``pair_kind``, ``partner_layer``, ``pairs_released`` and
            ``cleared_from``.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"layer": layer, "kind": kind}
        if partner_layer:
            params["partner_layer"] = partner_layer
        return await bridge.send_command_async("pcb.set_mech_layer_kind", params)
