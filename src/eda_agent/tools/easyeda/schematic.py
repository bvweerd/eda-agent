# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""EasyEDA schematic reads and edits.

Part of the easyeda tools; see the package docstring.
"""

from __future__ import annotations

import json
from typing import Any

from . import (
    _bulk_changes,
    _call,
    _points,
    _sch,
)


def register(mcp):
    """Register these 22 easyeda tools; return them by name."""

    @mcp.tool()
    async def easyeda_get_schematic_components() -> dict[str, Any]:
        """Every component on the current schematic.

        Separate from the PCB list on purpose: the two disagree while a
        design is mid-edit, and that disagreement is a finding rather
        than something to paper over by merging them.

        COUNTED BY KIND, because the raw number misleads on a
        hierarchical design. A live top page returned five rows for a
        111-part design: one page FRAME (reported as componentType
        "sheet", which is not a child sheet), two ordinary parts, and
        two block symbols standing in for child schematics. A reviewer
        reading "5 components" against a netlist of 111 has no way to
        tell a hierarchy from a broken read.

        Every row is still returned. The blocks and the frame are real
        objects a caller may want; what changes is that the counts now
        say which is which.
        """
        reply = _call("sch.components")
        if not reply.get("ok"):
            return reply

        rows = [c for c in (reply.get("components") or [])
                if isinstance(c, dict)]
        kinds: dict[str, int] = {}
        for row in rows:
            kind = str(row.get("componentType") or "unknown").strip().lower()
            kinds[kind] = kinds.get(kind, 0) + 1

        reply["count_by_type"] = kinds
        reply["part_count"] = kinds.get("part", 0)
        reply["block_count"] = kinds.get("block_symbol", 0)
        if kinds.get("block_symbol"):
            reply["hierarchy_note"] = (
                f"this page carries {kinds['block_symbol']} hierarchical "
                f"block(s), so most parts live in child schematics and "
                f"are NOT in this list. The netlist is flattened and "
                f"has them; easyeda_get_schematic_hierarchy names the "
                f"blocks")
        return reply

    @mcp.tool()
    async def easyeda_create_net_port(
        name: str, x: float, y: float,
        direction: str = "BI", rotation: float = 0.0, mirror: bool = False,
    ) -> dict[str, Any]:
        """Place a net port on the schematic, at a point.

        A sheet-level connector. For a power or ground rail glyph use
        ``easyeda_create_net_flag`` instead: EasyEDA treats those as a
        different object, and a port standing in for a rail symbol
        connects correctly while reading wrong to anyone used to the
        convention, so nothing catches it.

        Args:
            name: the net the port carries.
            x: placement x, in mils.
            y: placement y, in mils.
            direction: IN, OUT or BI.
            rotation: degrees.
            mirror: mirror the glyph.
        """
        if not str(name).strip():
            return {"ok": False, "reason": "name is required"}
        return _call("sch.create_net_port", {
            "name": name, "x": _sch(x), "y": _sch(y),
            "direction": direction, "rotation": rotation, "mirror": mirror,
        })

    @mcp.tool()
    async def easyeda_create_net_flag(
        name: str, x: float, y: float, kind: str = "Power",
        rotation: float = 0.0, mirror: bool = False,
    ) -> dict[str, Any]:
        """Place a power or ground rail glyph on the schematic.

        Args:
            name: the net the glyph carries, e.g. GND or V3V3.
            x: placement x, in mils.
            y: placement y, in mils.
            kind: Power, Ground, AnalogGround or ProtectGround. Analog
                ground is a separate glyph on purpose: drawing AGND with
                the plain ground symbol loses the distinction the
                schematic exists to show.
            rotation: degrees.
            mirror: mirror the glyph.
        """
        if not str(name).strip():
            return {"ok": False, "reason": "name is required"}
        return _call("sch.create_net_flag", {
            "name": name, "x": _sch(x), "y": _sch(y), "kind": kind,
            "rotation": rotation, "mirror": mirror,
        })

    @mcp.tool()
    async def easyeda_get_schematic_wires() -> dict[str, Any]:
        """Wires on the current schematic."""
        return _call("sch.wires")

    @mcp.tool()
    async def easyeda_get_schematic_attributes() -> dict[str, Any]:
        """Text attributes on the current schematic."""
        return _call("sch.attributes")

    @mcp.tool()
    async def easyeda_create_net_label(
        name: str, x: float, y: float,
    ) -> dict[str, Any]:
        """Place a net label on the schematic, at a point.

        The coordinates are not decoration. A label connects whatever it
        sits on, so one placed away from a pin names a net that touches
        nothing, and the schematic still looks labelled.

        Args:
            name: the net the label carries.
            x: placement x, in mils. Put it at the pin.
            y: placement y, in mils.
        """
        if not str(name).strip():
            return {"ok": False, "reason": "name is required"}
        return _call("sch.create_net_label", {
            "name": name, "x": _sch(x), "y": _sch(y),
        })

    @mcp.tool()
    async def easyeda_get_schematic_buses() -> dict[str, Any]:
        """Buses on the current schematic."""
        return _call("sch.buses")

    @mcp.tool()
    async def easyeda_list_schematics() -> dict[str, Any]:
        """Every schematic in the open project."""
        return _call("sch.list_schematics")

    @mcp.tool()
    async def easyeda_get_schematic_hierarchy() -> dict[str, Any]:
        """The sheet hierarchy: which blocks the open schematic contains.

        The vocabulary is not obvious and getting it wrong misreads the
        whole structure. A schematic page reports three kinds of
        component and only one of them is a part:

          sheet          the PAGE FRAME itself, at 0,0 with no
                         designator. Not a child sheet, despite the
                         name, which is the trap here.
          block_symbol   a hierarchical BLOCK, backed by its own
                         schematic document. subPartName carries the
                         block's name, measured as "ESP32.1" and
                         "Power.1".
          part           an ordinary component.

        Each block_symbol corresponds to a child schematic document
        rather than to a library symbol.

        This matters for a review because counting components on a top
        page returns the frame and the block outlines, not the parts
        inside them. The netlist is flattened and does cover the whole
        design, so netlist-based checks are correct; anything reading
        components directly is not.
        """
        components = _call("sch.components", timeout=60.0)
        if not components.get("ok"):
            return components

        rows = [c for c in (components.get("components") or [])
                if isinstance(c, dict)]
        blocks, parts, frames, other = [], 0, 0, []
        for row in rows:
            kind = str(row.get("componentType") or "").strip().lower()
            if kind == "block_symbol":
                blocks.append({
                    "name": str(row.get("subPartName") or "").strip(),
                    "designator": str(row.get("designator") or "").strip(),
                    "primitive_id": row.get("primitiveId"),
                    "symbol_uuid": str((row.get("symbol") or {}).get("uuid")
                                       or ""),
                })
            elif kind == "part":
                parts += 1
            elif kind == "sheet":
                frames += 1
            elif kind:
                other.append(kind)

        listing = _call("system.invoke", {
            "class_name": "dmt_Schematic",
            "method": "getAllSchematicsInfo", "args": [],
        }, timeout=30.0)
        documents = []
        if listing.get("ok") and isinstance(listing.get("value"), list):
            for entry in listing["value"]:
                if not isinstance(entry, dict):
                    continue
                documents.append({
                    "item_type": entry.get("itemType"),
                    "uuid": entry.get("uuid"),
                    "pages": [
                        {"uuid": pg.get("uuid"), "name": pg.get("name")}
                        for pg in (entry.get("page") or [])
                        if isinstance(pg, dict)
                    ],
                })

        result = {
            "ok": True,
            "verified_live": components.get("verified_live"),
            "blocks": blocks,
            "block_count": len(blocks),
            "parts_on_this_page": parts,
            "page_frames": frames,
            "schematic_documents": documents,
            "note": ("a block_symbol is a child schematic; the 'sheet' "
                     "entry is the page frame, not a child"),
        }
        if other:
            # An unmeasured componentType is worth surfacing rather
            # than folding into a count: the vocabulary here was
            # learned from one board.
            result["unrecognised_types"] = sorted(set(other))
        return result

    # ---- writing to the schematic -----------------------------------
    #
    # No layer here: a schematic sheet has none.
    #
    # Coordinates are in MILS, as everywhere else in this project, and
    # converted to EasyEDA's 0.01-inch schematic units on the way out.
    # The PCB tools above need no such conversion, because that canvas
    # already counts in mils.

    @mcp.tool()
    async def easyeda_add_wire(
        points: list[list[float]], net: str = "",
    ) -> dict[str, Any]:
        """Draw a wire on the current schematic.

        THE SCHEMATIC Y AXIS POINTS DOWN. Measured: every wire already
        on a live sheet reports geometry like
        ``[[400, -200, 300, -200]]``, and the editor stores exactly what
        it is given, applying no transformation of its own. So content
        above the origin has NEGATIVE y, and a wire meant to sit beside
        existing content needs coordinates in that same space.

        This is not converted for you, because
        ``easyeda_get_schematic_wires`` reports the editor's own
        geometry and silently flipping the sign here would make a
        read-modify-write land somewhere else. Note that
        ``sch_PrimitiveComponent`` reports POSITIVE y, so the two spaces
        differ and component coordinates cannot be used directly as wire
        coordinates.

        Args:
            points: the path, as at least two ``[x, y]`` pairs in MILS.
                More than two draws a polyline in one call rather than a
                wire per segment. Whole ``[x1, y1, x2, y2]`` segments
                are accepted too, which is the form the editor reports,
                so geometry read back can go straight in again.
            net: net to put the wire on. The editor infers one from what
                the wire touches when this is empty.
        """
        pts = _points(points, "points", 2, allow_segments=True)
        if isinstance(pts, dict):
            return pts
        # Every coordinate scales, whether the entry is a 2-number point
        # or a 4-number segment, so the conversion walks the entry
        # rather than naming indices 0 and 1.
        return _call("sch.add_wire", {
            "points": [[_sch(n) for n in p] for p in pts],
            "net": net,
        })

    # ---- placing library parts --------------------------------------

    @mcp.tool()
    async def easyeda_place_schematic_component(
        library_uuid: str, uuid: str, x: float, y: float,
        rotation: float = 0.0, sub_part: str = "", mirror: bool = False,
        add_to_bom: bool = True, add_to_pcb: bool = True,
    ) -> dict[str, Any]:
        """Place a library part on the current schematic.

        The part is identified by the uuid pair that
        ``easyeda_search_devices`` returns, never by name: two libraries
        can hold the same name, and choosing one silently is how a board
        ends up with the wrong footprint under a BOM line that reads
        correctly.

        Args:
            library_uuid: the library the part lives in.
            uuid: the part.
            x: placement x, in mils.
            y: placement y, in mils.
            rotation: degrees.
            sub_part: which section, for a multi-part symbol such as one
                gate of a quad. The whole part when empty.
            mirror: mirror the symbol.
            add_to_bom: include it in the BOM. False for a part that is
                drawn but not fitted.
            add_to_pcb: give it a footprint on the board. False for a
                schematic-only symbol.
        """
        # BOTH uuids, named separately. Placing with a blank one asks
        # the editor for a part that cannot exist, and the reply that
        # comes back says nothing about which half was missing.
        missing = [n for n, v in (("library_uuid", library_uuid),
                                  ("uuid", uuid))
                   if not str(v or "").strip()]
        if missing:
            return {"ok": False, "reason": (
                f"{' and '.join(missing)} required. Both come from one row "
                f"of easyeda_search_devices; a part is identified by the "
                f"PAIR, because two libraries can hold the same name")}
        return _call("sch.place_component", {
            "library_uuid": library_uuid, "uuid": uuid,
            "x": _sch(x), "y": _sch(y),
            "rotation": rotation, "sub_part": sub_part,
            "mirror": mirror,
            "add_to_bom": add_to_bom, "add_to_pcb": add_to_pcb,
        })

    @mcp.tool()
    async def easyeda_set_schematic_component_properties(
        primitive_id: str, changes: dict[str, Any],
    ) -> dict[str, Any]:
        """Change properties of one placed schematic component.

        Args:
            primitive_id: the component, from a schematic component
                listing.
            changes: properties to set. Recognised: x, y, rotation,
                mirror, addIntoBom, addIntoPcb, designator, name,
                uniqueId, manufacturer, manufacturerId, supplier,
                supplierId, and otherProperty for anything else.
        """
        if not changes:
            return {"ok": False, "reason": "changes must not be empty"}
        return _call("sch.set_component_properties", {
            "primitive_id": primitive_id, "changes": dict(changes),
        })

    @mcp.tool()
    async def easyeda_import_schematic_changes(
        confirm: bool = False, schematic_uuid: str = "",
    ) -> dict[str, Any]:
        """Apply the schematic to the board: EasyEDA's ECO.

        DESTRUCTIVE. A component the schematic no longer has is removed
        from the board along with its routing, so this is refused unless
        ``confirm`` is true.

        Fails rather than guessing on an orphaned PCB with no schematic
        of its own, which is why ``schematic_uuid`` exists.

        Args:
            confirm: must be true for anything to happen.
            schematic_uuid: which schematic to take changes from. The
                one belonging to this board when empty.
        """
        if not confirm:
            return {"ok": False, "reason": (
                "import_schematic_changes applies the schematic to the "
                "board, which can remove components and their routing. "
                "Pass confirm=True if that is intended.")}
        params: dict[str, Any] = {"confirm": True}
        if schematic_uuid:
            params["schematic_uuid"] = schematic_uuid
        return _call("pcb.import_changes", params, timeout=180.0)

    @mcp.tool()
    async def easyeda_delete_schematic_primitives(
        kind: str, primitive_ids: list[str], confirm: bool = False,
    ) -> dict[str, Any]:
        """Delete primitives from the current schematic by id.

        DESTRUCTIVE. Refused unless ``confirm`` is true, and the
        extension refuses independently.

        Args:
            kind: which primitive class the ids belong to: wire, text,
                rectangle, component or attribute.
            primitive_ids: ids to delete.
            confirm: must be true for anything to happen.
        """
        if not confirm:
            return {"ok": False, "reason": (
                "delete_schematic_primitives removes objects and is not "
                "undoable from here. Pass confirm=True if that is "
                "intended.")}
        if not primitive_ids:
            return {"ok": False, "reason": "primitive_ids must not be empty"}
        return _call("sch.delete_primitives", {
            "kind": kind, "primitive_ids": list(primitive_ids),
            "confirm": True,
        })

    # ---- turning a plan into EasyEDA calls ---------------------------

    @mcp.tool()
    async def easyeda_emit_template(
        template: dict[str, Any],
        plan_json: str | dict,
        resolved_parts: dict[str, dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Placement calls for a hand template: THE way to draw a sheet.

        The template is the sheet planned by hand, as for Altium's
        sch_preview_template: parts by designator at grid positions in
        mils, wires through pin anchors (``"U1.3"``), power ports and
        labels. This first pass places the parts where the template says,
        resolving each through the plan: an unresolved part becomes a
        search step and ``runnable`` stays false until resolved_parts
        names its library part. Run the calls, read the pins back with
        easyeda_get_schematic_pins (multiply its units by 10 for mils),
        then call easyeda_emit_template_connections.

        Args:
            template: the hand template; every plan part needs a position.
            plan_json: the DesignPlan, as JSON text or a dict.
            resolved_parts: refdes to ``{"library_uuid", "uuid"}``.
        """

        from pydantic import ValidationError

        from ...design.easyeda_emitter import emit_easyeda_plan
        from ...design.plan import DesignPlan

        payload = plan_json
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError as exc:
                return {"ok": False, "reason": f"plan_json is not JSON: {exc}"}
        try:
            plan = DesignPlan(**payload)
        except ValidationError as exc:
            return {"ok": False, "reason": "plan did not validate",
                    "errors": [str(e) for e in exc.errors()]}
        placements: dict[str, tuple[float, float, float]] = {}
        for part in (template or {}).get("parts") or []:
            try:
                placements[str(part["designator"])] = (
                    float(part.get("x", 0)), float(part.get("y", 0)),
                    float(part.get("rotation", 0) or 0))
            except (KeyError, TypeError, ValueError):
                return {"ok": False, "reason": f"template part {part!r} needs "
                                               "designator, x and y"}
        emitted = emit_easyeda_plan(
            plan, placements=placements, resolved_parts=resolved_parts)
        if emitted.nets_pending:
            emitted.next_step = "easyeda_emit_template_connections"
        out = emitted.to_dict()
        out["ok"] = True
        return out

    @mcp.tool()
    async def easyeda_emit_template_connections(
        template: dict[str, Any],
        pin_positions: dict[str, list[float]],
        plan_json: str | dict = "",
        grid: int = 100,
    ) -> dict[str, Any]:
        """The wiring calls for a hand template, checked against the pins
        as placed. Second pass after easyeda_emit_template.

        The template's wires, ports and labels are checked the same way
        as on Altium (shorts, overlapping wires, crossings, dangling
        ends, off-grid points, and with the plan its nets pin by pin)
        and emitted only if there is no error.

        Args:
            template: the same hand template.
            pin_positions: ``"REFDES.PIN"`` to ``[x, y]`` in MILS, read
                back from the editor (its units times 10). Anchors in the
                template must use pin numbers here.
            plan_json: the DesignPlan, to check its nets.
            grid: grid in mils for the off-grid check.
        """

        from ...design import sch_template as st
        from ...design.easyeda_emitter import emit_template_connections

        try:
            pins = st.pins_from_positions(pin_positions or {})
        except st.TemplateError as exc:
            return {"ok": False, "reason": str(exc)}
        notes: list[dict] = []
        if plan_json:
            from pydantic import ValidationError

            from ...design.plan import DesignPlan
            text = plan_json if isinstance(plan_json, str) else json.dumps(plan_json)
            try:
                plan = DesignPlan.model_validate_json(text)
            except ValidationError as exc:
                return {"ok": False, "reason": "plan did not validate",
                        "errors": [str(e) for e in exc.errors()]}
            template, _, notes = st.merge_plan(template, plan)
        try:
            drawing = st.build(template, pins, grid=grid)
        except st.TemplateError as exc:
            return {"ok": False, "reason": str(exc)}
        for n in notes:
            (drawing.errors if n["level"] == "error" else drawing.warnings).append(n)
        out = {**emit_template_connections(drawing).to_dict(), **drawing.report()}
        out["ok"] = drawing.ok
        return out

    @mcp.tool()
    async def easyeda_add_schematic_circle(
        x: float, y: float, radius: float,
    ) -> dict[str, Any]:
        """Draw a circle on the current schematic.

        Args:
            x: centre x, in mils.
            y: centre y, in mils.
            radius: radius, in mils. Must be greater than zero: the
                editor would take a zero and draw nothing, which is a
                primitive that exists and cannot be seen.
        """
        if radius <= 0:
            return {"ok": False, "reason": "radius must be greater than 0"}
        return _call("sch.add_circle", {
            "x": _sch(x), "y": _sch(y), "radius": _sch(radius),
        })

    @mcp.tool()
    async def easyeda_get_schematic_selection() -> dict[str, Any]:
        """What is selected on the current schematic.

        The schematic counterpart of ``easyeda_get_selection``. Kept
        separate because the two editors hold their own selections, and
        merging them would report objects from a sheet the caller is not
        looking at.
        """
        return _call("sch.selection")

    @mcp.tool()
    async def easyeda_select_schematic_primitives(
        primitive_ids: list[str],
    ) -> dict[str, Any]:
        """Select primitives on the current schematic, by id.

        Args:
            primitive_ids: ids to select. Replaces the current
                selection rather than adding to it.
        """
        if not primitive_ids:
            return {"ok": False, "reason": "primitive_ids must not be empty"}
        return _call("sch.select", {"primitive_ids": list(primitive_ids)})

    @mcp.tool()
    async def easyeda_clear_schematic_selection() -> dict[str, Any]:
        """Deselect everything on the current schematic."""
        return _call("sch.clear_selection")

    @mcp.tool()
    async def easyeda_add_bus(
        name: str, points: list[list[float]],
    ) -> dict[str, Any]:
        """Draw a bus on the current schematic.

        Args:
            name: the bus name, and what carries its members, e.g.
                ``D[0..7]``. Required: a bus drawn without one is a
                thick line. It looks like a bus, groups nothing, and the
                signals a reader assumes are in it are not.
            points: the path, as at least two ``[x, y]`` pairs in mils.
        """
        if not name.strip():
            return {"ok": False, "reason": (
                'name is required, e.g. "D[0..7]"; a bus without one '
                "groups nothing while looking like a bus")}
        if len(points) < 2:
            return {"ok": False, "reason": (
                "points must be at least 2 [x, y] pairs")}
        return _call("sch.add_bus", {
            "name": name,
            "points": [[_sch(p[0]), _sch(p[1])] for p in points],
        })

    @mcp.tool()
    async def easyeda_modify_schematic_components(
        changes: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Change properties on many schematic components at once.

        Each result is reported individually rather than as one verdict.
        A partial failure is the case that matters: knowing THAT
        something failed is no use without knowing which, because the
        rest did apply and the design is now half-edited.

        Args:
            changes: a list of ``{"primitive_id": ..., "changes": {...}}``.
                The inner keys are the same ones
                ``easyeda_set_schematic_component_properties`` accepts:
                x, y, rotation, mirror, designator, name, manufacturer
                and the rest.
        """
        if not changes:
            return {"ok": False, "reason": "changes must not be empty"}
        problem = _bulk_changes(changes)
        if problem:
            return {"ok": False, "reason": problem}
        return _call("sch.modify_components",
                     {"changes": [dict(c) for c in changes]}, timeout=180.0)

    return {k: v for k, v in locals().items() if callable(v)}
