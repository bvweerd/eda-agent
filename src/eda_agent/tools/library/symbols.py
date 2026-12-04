# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Schematic symbols: creating them and their pins, shapes, parts and aliases.

Part of the library tools; see the package docstring.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from ...bridge import get_bridge
from ...config import get_config
from ...units import format_length
from ..bulk import bulk_items_by
from . import (
    _NEW_SYMBOL,
    _SCHEMATIC_GRID_MILS,
    SYMBOL_LINE_COLOR,
    SYMBOL_LINE_WIDTH,
    _create_symbol,
    _emit_amplifier_symbol,
    _grouped_designators,
    _open_document,
    _payload_safe,
    _pin_check,
    _pin_list_reply,
    _pin_table_gate,
    _pins_payload,
    _show_new_symbol,
    _show_one_part,
    _snap_grid,
    _stacked_pins,
    read_pin_lists,
)


def register(mcp):
    """Register these 19 library tools."""

    # =========================================================================
    # Symbol Creation
    # =========================================================================

    @mcp.tool()
    async def lib_create_symbol(
        name: str,
        designator_prefix: str = "U",
        description: str = "",
        part_count: int = 1,
    ) -> dict[str, Any]:
        """Create a new schematic symbol in the open symbol library.

        It becomes the symbol lib_add_pins and lib_add_symbol_* write into,
        so add its pins before creating the next one. ``verified`` in the
        reply means the symbol exists, not that it has pins.

        Args:
            name: Component name
            designator_prefix: Default designator prefix (e.g., "U", "R", "C")
            description: Component description
            part_count: For multi-part components (quad op-amp, dual gate,
                etc), the number of sub-parts. Pins added via lib_add_pins
                with ``owner_part_id`` set to 1..part_count are assigned
                to that sub-part; ``owner_part_id=0`` shares the pin
                across all sub-parts (the usual power-pin pattern on a
                quad op-amp).

        Returns:
            Dictionary with created symbol information
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.create_symbol",
            {
                "name": name,
                "designator_prefix": designator_prefix,
                "description": description,
                "part_count": str(max(1, int(part_count))),
            },
        )
        _NEW_SYMBOL[:] = (
            [name] if not (isinstance(result, dict) and result.get("success") is False) else []
        )
        return result

    @mcp.tool()
    async def lib_create_ic_symbol(
        name: str,
        left_pins: list[dict[str, Any] | None],
        right_pins: list[dict[str, Any] | None],
        designator_prefix: str = "U",
        description: str = "",
        body: str = "auto",
        invert_on_top: bool = False,
        datasheet: dict[str, Any] | None = None,
        pin_length: int = 200,
        fill_color: int = 8454143,
        border_color: int = 0,
    ) -> dict[str, Any]:
        """Create a complete IC symbol (body plus every pin) in one call.
        It brings the open SchLib forward itself and fits the new symbol.

        Amplifiers get the standard triangle: with ``body="auto"`` it is
        chosen when the pin names form IN+/IN-/OUT units (+INA/-INA/OUTA
        and IN1+/IN1-/OUT1 count), and a dual or quad becomes one
        triangle per part plus a power part. Copying a standard part
        from the user's library with lib_copy_component is an
        alternative.

        Otherwise a rectangle: you group the pins (inputs, power and
        control LEFT; outputs and status RIGHT, discipline rule 18) and
        this lays them on grid with the top-left pin's wire end at the
        origin (rule 14).

        Args:
            name: Component name.
            left_pins: Pins on the LEFT side, top-to-bottom. Each a dict
                with `designator`, `name`, and optional `electrical_type`
                (input/output/power/passive/...); null for an empty row,
                which spaces one pin group from the next.
            right_pins: Pins on the RIGHT side, top-to-bottom, same shape.
                For an amplifier the sides are ignored: the triangle puts
                every pin where the convention does.
            designator_prefix: e.g. "U".
            description: Component description.
            body: "auto" (triangle for amplifiers, else rectangle),
                "amplifier" or "rectangle".
            invert_on_top: triangle only; put IN- above IN+.
            datasheet: ``{path, page}`` of the pin table. Every pin's
                number and name must be printed together in it, or the
                symbol is not built; pins named only by number skip it.
                A table with a pin-number column per package also takes
                ``package_column``, the package as the table heads its
                column ("LQFP48"): only that column's numbers are read.
            pin_length: rectangle only; pin length in the session's
                unit, a multiple of 100 mil (2.54 mm; default 200 mil).
                Give the length the library's own ICs use, so the new
                symbol matches them.
            fill_color, border_color: rectangle only; the body's fill
                and outline as Altium colour numbers (blue*65536 +
                green*256 + red). The defaults are Altium's pale yellow
                with a black outline; read a symbol already in the
                library (obj_query on eRectangle: AreaColor, Color) and
                give its values to keep the house style.

        Returns:
            Dict with the symbol name, pin count, ``body`` drawn, body
            extent, ``pin_table``, and the per-step bridge results.
        """
        from eda_agent.design.symbol_gen import (
            generate_amplifier_symbol,
            generate_ic_symbol,
            looks_like_amplifier,
        )

        wanted = (body or "auto").strip().lower()
        if wanted not in ("auto", "amplifier", "rectangle"):
            return {"ok": False, "reason": "body must be 'auto', 'amplifier' or 'rectangle'"}
        all_pins = [p for p in (*left_pins, *right_pins) if p is not None]
        refusal, table = await _pin_table_gate(datasheet, all_pins)
        if refusal:
            return refusal
        if wanted == "amplifier" or (
            wanted == "auto" and looks_like_amplifier(all_pins, description)
        ):
            try:
                amp = generate_amplifier_symbol(all_pins, invert_on_top=invert_on_top)
            except ValueError as e:
                if wanted == "amplifier":
                    return {"ok": False, "reason": str(e)}
                amp = None
            if amp is not None:
                made = await _emit_amplifier_symbol(name, amp, designator_prefix, description)
                return {**made, **table} if isinstance(made, dict) else made

        # The generator is a pure function and raises on bad geometry;
        # at the tool boundary that becomes a refusal, not a stack trace.
        for label, colour in (("fill_color", fill_color), ("border_color", border_color)):
            if not 0 <= int(colour) <= 0xFFFFFF:
                return {
                    "ok": False,
                    "reason": f"{label} must be an Altium colour number, 0 to 16777215",
                }
        try:
            geom = generate_ic_symbol(left_pins, right_pins, pin_length=int(pin_length))
        except ValueError as e:
            return {"ok": False, "reason": str(e)}

        bridge = get_bridge()
        created = await _create_symbol(
            bridge,
            {
                "name": name,
                "designator_prefix": designator_prefix,
                "description": description,
                "part_count": "1",
            },
        )

        # Built by the shared payload helper rather than inline. The
        # inline copy interpolated designator, name and electrical_type
        # straight into the string, so any of them carrying ";" or "~~"
        # reshaped the payload -- a pin name lifted from a datasheet
        # table is enough to do it by accident.
        # BODY FIRST, THEN PINS, AND THE ORDER IS NOT COSMETIC.
        # Altium exposes no z-order on schematic primitives: drawing order
        # IS insertion order, and there is no send-to-back to undo it. This
        # rectangle is solid (fill_color sets IsSolid), so adding it after
        # the pins paints it straight over the pin names, and the only
        # remedy is rebuilding the whole symbol. Reported from the field
        # 2026-09-21 after exactly that rebuild.
        body = geom.body
        rect_res = await bridge.send_command_async(
            "library.add_symbol_rectangle",
            {
                "x1": body["x1"],
                "y1": body["y1"],
                "x2": body["x2"],
                "y2": body["y2"],
                "fill_color": int(fill_color),
                "border_color": int(border_color),
            },
        )

        pins_payload, _ = _pins_payload(geom.pins)
        pins_res = await bridge.send_command_async("library.add_pins", {"pins": pins_payload})
        check = await _pin_check(bridge, name, geom.pins)

        shown = await _show_new_symbol(bridge)
        return {
            **check,
            "symbol": name,
            "shown": shown,
            "pins": len(geom.pins),
            "left": sum(1 for p in left_pins if p is not None),
            "right": sum(1 for p in right_pins if p is not None),
            "width_mils": geom.width_mils,
            "height_mils": geom.height_mils,
            "create": created,
            "pins_result": pins_res,
            "rectangle_result": rect_res,
            **table,
        }

    @mcp.tool()
    async def lib_create_symbol_in_parts(
        name: str,
        parts: list[dict[str, Any]],
        designator_prefix: str = "U",
        description: str = "",
        pin_length: int = 200,
        pin_pitch: int = 100,
        shared_pins: dict[str, Any] | None = None,
        datasheet: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a multi-part IC symbol, each part with its own body, in ONE call.
        It brings the open SchLib forward itself and fits the new symbol.

        A quad op-amp as four parts and a power part, an MCU as its ports,
        a relay as coil and contacts. Each part is laid out as
        lib_create_ic_symbol lays out one (pins left and right, origin at
        the top-left pin's wire end, 100-mil grid), gets its own body
        rectangle and its own pins. Put supply pins on a part of their
        own, or in ``shared_pins``.

        Args:
            name: Component name in the active SchLib.
            parts: In order, each ``{"left_pins": [...], "right_pins":
                [...]}`` with pin dicts as lib_create_ic_symbol takes
                (``designator``, ``name``, ``electrical_type``, ``hidden``);
                ``None`` in a list leaves a gap row between pin groups.
            designator_prefix: e.g. "U".
            description: Component description.
            pin_length, pin_pitch: mils, multiples of 100.
            shared_pins: ``{"left_pins": [...], "right_pins": [...]}`` on
                Part Zero, which Altium draws on every part: the supply
                pins of a quad op-amp. They sit below every part's own
                pins, at the same place on each, and every body is made
                as wide and tall as needed to hold them.
            datasheet: ``{path, page}`` of the pin table, checked as
                lib_create_ic_symbol checks it (``package_column`` too).

        Returns:
            ``symbol``, ``part_count``, ``parts`` (pins and body per part),
            ``shared`` (Part Zero pins), and the Altium replies; ``ok``
            false with ``stage`` when a step did not take.
        """
        from ...design.symbol_gen import generate_ic_symbol

        if not isinstance(parts, list) or len(parts) < 2:
            return {
                "ok": False,
                "reason": "give two parts or more; one part is lib_create_ic_symbol",
            }
        if shared_pins is not None and not isinstance(shared_pins, dict):
            return {"ok": False, "reason": "shared_pins is an object with left_pins and right_pins"}
        shared_left = list((shared_pins or {}).get("left_pins") or [])
        shared_right = list((shared_pins or {}).get("right_pins") or [])
        shared_ids = [
            str(p.get("designator", "")).strip().upper()
            for p in (*shared_left, *shared_right)
            if isinstance(p, dict)
        ]
        twice = sorted({d for d in shared_ids if shared_ids.count(d) > 1})
        if twice:
            return {"ok": False, "reason": "shared pin given twice: " + ", ".join(twice)}
        from ...design.pin_table import pins_from

        refusal, table = await _pin_table_gate(
            datasheet,
            pins_from(
                [shared_left, shared_right]
                + [
                    part.get(side)
                    for part in parts
                    if isinstance(part, dict)
                    for side in ("left_pins", "right_pins")
                ]
            ),
        )
        if refusal:
            return refusal

        def lay_out(min_inner: int | None) -> list:
            # Shared rows go under the tallest part's pins on every part,
            # so each Part Zero pin has one place whatever part is shown.
            rows = max(
                max(len(s.get("left_pins") or []), len(s.get("right_pins") or [])) for s in parts
            )
            out = []
            for number, spec in enumerate(parts, 1):
                try:
                    if not isinstance(spec, dict):
                        raise ValueError("not an object with left_pins and right_pins")
                    left = list(spec.get("left_pins") or [])
                    right = list(spec.get("right_pins") or [])
                    for pin in (*left, *right):
                        if (
                            isinstance(pin, dict)
                            and str(pin.get("designator", "")).strip().upper() in shared_ids
                        ):
                            raise ValueError(f"pin {pin['designator']} is also shared")
                    if shared_ids:
                        left += [None] * (rows - len(left)) + [None] + shared_left
                        right += [None] * (rows - len(right)) + [None] + shared_right
                    extra = {} if min_inner is None else {"min_inner_width": min_inner}
                    out.append(
                        generate_ic_symbol(
                            left, right, pin_length=pin_length, pin_pitch=pin_pitch, **extra
                        )
                    )
                except ValueError as exc:
                    return [f"part {number}: {exc}"]
            return out

        geoms = lay_out(None)
        if geoms and isinstance(geoms[0], str):
            return {"ok": False, "reason": geoms[0]}
        if shared_ids:
            # One width for every part, so a right-hand shared pin lines up too.
            geoms = lay_out(max(g.width_mils - 2 * pin_length for g in geoms))
        shared = [p for p in geoms[0].pins if p["designator"].upper() in shared_ids]
        geom_pins = [
            [p for p in g.pins if p["designator"].upper() not in shared_ids] for g in geoms
        ]
        where: dict[str, int] = {}
        for number, pins in enumerate(geom_pins, 1):
            for pin in pins:
                first = where.setdefault(pin["designator"].upper(), number)
                if first != number:
                    return {
                        "ok": False,
                        "reason": f"pin {pin['designator']} is on parts {first} and {number}",
                    }
        grouped = _grouped_designators([p for g in geoms for p in g.pins])
        if grouped:
            return {
                "ok": False,
                "reason": "one pin per designator; split these: " + ", ".join(grouped),
            }
        bridge = get_bridge()
        created = await _create_symbol(
            bridge,
            {
                "name": name,
                "designator_prefix": designator_prefix,
                "description": description,
                "part_count": str(len(parts)),
            },
        )
        if not isinstance(created, dict) or created.get("success") is False:
            return {"ok": False, "stage": "create", "create": created}
        # Every body goes down before any pin: a filled rectangle drawn over
        # the pins hides their names, and nothing sends it back.
        bodies = [
            await bridge.send_command_async(
                "library.add_symbol_rectangle",
                {
                    **{corner: geom.body[corner] for corner in ("x1", "y1", "x2", "y2")},
                    "fill_color": 8454143,
                    "border_color": 0,
                    "owner_part_id": str(number),
                },
            )
            for number, geom in enumerate(geoms, 1)
        ]
        placed = [
            {**pin, "owner_part_id": number}
            for number, pins in enumerate(geom_pins, 1)
            for pin in pins
        ]
        placed += [{**pin, "owner_part_id": 0} for pin in shared]
        pins_reply = await bridge.send_command_async(
            "library.add_pins", {"pins": _pins_payload(placed)[0]}
        )
        done = isinstance(pins_reply, dict) and pins_reply.get("added") == len(placed)
        check = await _pin_check(bridge, name, placed)
        done = done and check.get("pins_verified") is not False
        result = {
            **check,
            "ok": done,
            "symbol": name,
            "part_count": len(parts),
            "parts": [
                {
                    "part": number,
                    "pins": len(pins),
                    "body": geom.body,
                    "width_mils": geom.width_mils,
                    "height_mils": geom.height_mils,
                }
                for number, (geom, pins) in enumerate(zip(geoms, geom_pins, strict=True), 1)
            ],
            "shared": [p["designator"] for p in shared],
            "create": created,
            "bodies": bodies,
            "pins_result": pins_reply,
        }
        if done:
            result["shown_part"] = await _show_one_part(bridge, name)
        result = {**result, "shown": await _show_new_symbol(bridge)}
        result = {**result, **table}
        return result if done else {**result, "stage": "add_pins"}

    @mcp.tool()
    async def lib_create_passive_symbol(
        name: str,
        kind: str,
        designator_prefix: str = "",
        description: str = "",
        pin_map: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Create a standard DISCRETE symbol (the conventional glyph) in ONE call.
        It brings the open SchLib forward itself and fits the new symbol.

        Use this, not a rectangle, for any discrete part. Draws resistor,
        capacitor, polarized_capacitor, inductor (arcs), diode, led,
        crystal, fuse, zener, schottky, tvs, tvs_bidirectional, switch,
        push_button, and the three-pin nmos, pmos, npn and pnp. Two-pin
        parts have pin 1 on the left and pin 2 on the right; a transistor
        has its gate/base on the left and the other two leaving the top
        and bottom. Pins stay on the 100-mil grid.

        Args:
            name: Component name (e.g. "R_0402").
            kind: one of the kinds above (aliases such as r/c/cp/l/d/xtal/
                f/z/sd/tvs_bi/sw/button/nfet/pfet/bjt_npn are accepted).
            designator_prefix: default by kind (R/C/L/D/Y/F/S/Q) if omitted.
            description: Component description.
            pin_map: transistors only, role -> pin number, e.g.
                {"G": "1", "S": "2", "D": "3"}. Defaults are the common
                SOT-23 assignment (MOSFET 1=G 2=S 3=D, BJT 1=B 2=E 3=C);
                check the datasheet.

        Returns:
            Dict with the symbol name and per-step bridge results.
        """
        from eda_agent.design.symbol_gen import (
            TRANSISTOR_DEFAULT_PINS,
            generate_passive_symbol,
            generate_transistor_symbol,
        )

        try:
            if kind.strip().lower() in (
                "nmos",
                "pmos",
                "npn",
                "pnp",
                "nfet",
                "pfet",
                "n_mosfet",
                "p_mosfet",
                "mosfet_n",
                "mosfet_p",
                "bjt_npn",
                "bjt_pnp",
            ):
                geom = generate_transistor_symbol(kind, pin_map)
            elif pin_map:
                return {
                    "ok": False,
                    "reason": "pin_map applies to transistors only "
                    f"({sorted(TRANSISTOR_DEFAULT_PINS)})",
                }
            else:
                geom = generate_passive_symbol(kind)
        except ValueError as e:
            return {"ok": False, "reason": str(e)}
        prefix = designator_prefix or {
            "resistor": "R",
            "r": "R",
            "res": "R",
            "capacitor": "C",
            "c": "C",
            "cap": "C",
            "polarized_capacitor": "C",
            "cap_pol": "C",
            "electrolytic": "C",
            "cp": "C",
            "inductor": "L",
            "l": "L",
            "ind": "L",
            "diode": "D",
            "d": "D",
            "led": "D",
            "diode_led": "D",
            "crystal": "Y",
            "xtal": "Y",
            "y": "Y",
            "fuse": "F",
            "f": "F",
            "zener": "D",
            "z": "D",
            "schottky": "D",
            "sd": "D",
            "tvs": "D",
            "tvs_uni": "D",
            "tvs_bidirectional": "D",
            "tvs_bi": "D",
            "bidirectional_tvs": "D",
            "switch": "S",
            "spst": "S",
            "sw": "S",
            "push_button": "S",
            "pushbutton": "S",
            "button": "S",
            "tactile": "S",
            "nmos": "Q",
            "pmos": "Q",
            "npn": "Q",
            "pnp": "Q",
            "nfet": "Q",
            "pfet": "Q",
            "n_mosfet": "Q",
            "p_mosfet": "Q",
            "mosfet_n": "Q",
            "mosfet_p": "Q",
            "bjt_npn": "Q",
            "bjt_pnp": "Q",
        }.get(kind.strip().lower(), "U")

        bridge = get_bridge()
        created = await _create_symbol(
            bridge,
            {
                "name": name,
                "designator_prefix": prefix,
                "description": description,
                "part_count": "1",
            },
        )

        # Third copy of this format, now the last: all three built the
        # payload inline and interpolated designator, name and
        # electrical_type raw, so a value carrying ";" or "~~" reshaped
        # it. One builder means one place to get the grammar right.
        pins_payload, _ = _pins_payload(geom.pins)
        pins_res = await bridge.send_command_async("library.add_pins", {"pins": pins_payload})

        steps: dict[str, Any] = {}
        for i, r in enumerate(geom.rectangles):
            steps[f"rect{i}"] = await bridge.send_command_async(
                "library.add_symbol_rectangle",
                {
                    "x1": r["x1"],
                    "y1": r["y1"],
                    "x2": r["x2"],
                    "y2": r["y2"],
                    "fill_color": -1,
                    "border_color": SYMBOL_LINE_COLOR,
                },
            )
        if geom.lines:
            # width is Altium's line-size code (0 smallest .. 3 large), not
            # mils: 10 drew every plate and lead as a fat bar, so a
            # capacitor read as a blue blob.
            line_ops = [
                ";".join(
                    [
                        f"x1={l['x1']}",
                        f"y1={l['y1']}",
                        f"x2={l['x2']}",
                        f"y2={l['y2']}",
                        f"width={SYMBOL_LINE_WIDTH}",
                    ]
                )
                for l in geom.lines
            ]
            steps["lines"] = await bridge.send_command_async(
                "library.add_symbol_lines", {"lines": "~~".join(line_ops)}
            )
        for i, poly in enumerate(geom.polygons):
            verts = ",".join(str(v) for pt in poly["points"] for v in pt)
            steps[f"poly{i}"] = await bridge.send_command_async(
                "library.add_symbol_polygon", {"vertices": verts}
            )
        for i, arc in enumerate(geom.arcs):
            steps[f"arc{i}"] = await bridge.send_command_async(
                "library.add_symbol_arc",
                {
                    "x_center": arc["x"],
                    "y_center": arc["y"],
                    "radius": arc["radius"],
                    "start_angle": arc["start"],
                    "end_angle": arc["end"],
                    "width": 1,
                },
            )

        check = await _pin_check(bridge, name, geom.pins)
        shown = await _show_new_symbol(bridge)
        return {
            **check,
            "symbol": name,
            "kind": kind,
            "designator_prefix": prefix,
            "shown": shown,
            "pins": len(geom.pins),
            "create": created,
            "pins_result": pins_res,
            "glyph": steps,
        }

    @mcp.tool()
    async def lib_set_current_component(
        component_name: str,
        part: int | None = None,
    ) -> dict[str, Any]:
        """Make a named component the editor's current selection in the
        active SchLib.

        Call it before ``obj_modify`` (one filter or ``items``) with scope
        "active_doc" on a symbol's pins, rectangles or parameters: those
        act on the current component, which reading one with
        ``lib_get_component_details`` does not change. (Scope
        "lib_component:NAME" selects the symbol for you.) It is also
        the symbol ``lib_add_pins`` and the ``lib_add_symbol_*`` tools
        then write into.

        Args:
            component_name: Component name (LibRef) in the active SchLib.
            part: The part to display, from 1, moved by the editor's own
                command and read back. The library editor's "current
                part" commands (Tools > Remove Part and the like) then act
                on it. Part 1 is reached by reselecting the symbol from
                another one, so the saved library needs a second symbol.

        Returns:
            Dict with ``success`` + ``name`` (and ``part``,
            ``part_count`` when a part was given), or an error if no
            SchLib is active, the name isn't in it, or the part was not
            reached (``PART_NOT_REACHED``).
        """
        bridge = get_bridge()
        if _NEW_SYMBOL and _NEW_SYMBOL[0].lower() != str(component_name).lower():
            _NEW_SYMBOL.clear()
        params: dict[str, Any] = {"name": component_name}
        if part is not None:
            if part < 1:
                return {"ok": False, "reason": "part starts at 1"}
            params["part"] = str(part)
        return await bridge.send_command_async("library.set_current_component", params)

    @mcp.tool()
    async def lib_add_pins(
        pins: list[dict[str, Any]],
        pins_on_part: int | None = None,
        datasheet: dict[str, Any] | None = None,
        grid: int = _SCHEMATIC_GRID_MILS,
    ) -> dict[str, Any]:
        """Add MANY pins to the current symbol in ONE call (there is no
        single-pin variant).

        The current symbol is the one created, copied, renamed or made
        current LAST in this library this session (lib_set_current_component,
        or any "lib_component:NAME" scope, a read-only obj_query
        included), else the one on screen; ``lib_get_pin_list()`` with no
        name reads it. Make a symbol and add its pins before making the
        next: a batch of lib_create_symbol followed by lib_add_pins puts
        every pin on the last symbol. To add pins to an existing symbol,
        lib_set_current_component first. lib_create_ic_symbol makes the
        symbol and its pins together.

        Args:
            pins: List of pin dicts, each with:
                - designator, name (required)
                - x, y: where the pin meets the BODY (Altium's
                  Location), mils. The wire connects at the other end,
                  ``length`` away in the rotation's direction.
                - length: mils (default 200)
                - rotation: the way the pin points out of the body:
                  0 right, 90 up, 180 left, 270 down (default 0). A
                  left-side pin at the body edge x=0 is rotation 180 and
                  connects at x=-length; a top pin at y=0 is 90.
                - electrical_type: input, output, bidirectional, passive
                  (default), open_collector, open_emitter, power, hiz, io
                - hidden: hide the pin (default False)
                - owner_part_id: sub-part of a multi-part symbol; 0 shares
                  the pin across all parts (power pins).
                - symbol_outer_edge / symbol_inner_edge: IEEE decoration,
                  e.g. "dot" (active low) outside, "clock" inside, or any
                  TIeeeSymbol name.
                - show_name / show_designator: draw the pin's name or
                  number (a resistor shows neither).
            pins_on_part: The part a pin without its own owner_part_id
                goes on (0 puts it on every part). Left out, such pins
                go on the symbol's current part.
            datasheet: ``{path, page}`` of the pin table. Needed for pins
                going into a symbol lib_create_symbol has just made: they
                are checked as lib_create_ic_symbol checks its pins
                (``package_column`` too).
            grid: the grid the pins' x, y and length snap to (default
                100 mils); 0 keeps them exactly as given.

        Returns:
            Dict with added, failed, total counts.
        """
        if pins_on_part is not None and (type(pins_on_part) is not int or pins_on_part < 0):
            return {
                "ok": False,
                "reason": "pins_on_part is a part number, 0 or more",
                "added": 0,
                "total": len(pins),
            }
        grouped = _grouped_designators(pins)
        if grouped:
            return {
                "ok": False,
                "reason": "one pin per designator; split these: " + ", ".join(grouped),
                "added": 0,
                "total": len(pins),
            }
        table: dict[str, Any] = {}
        if _NEW_SYMBOL:
            refusal, table = await _pin_table_gate(datasheet, list(pins))
            if refusal:
                return {**refusal, "added": 0, "total": len(pins), "symbol": _NEW_SYMBOL[0]}
        payload, skipped_invalid = _pins_payload(pins, pins_on_part, grid)

        if not payload:
            return {
                "error": "No valid pins (every entry was missing a designator)",
                "added": 0,
                "total": len(pins),
                "skipped_invalid": skipped_invalid,
            }

        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.add_pins",
            {"pins": payload},
        )
        if isinstance(result, dict) and skipped_invalid:
            result["skipped_invalid"] = skipped_invalid
        stacked = _stacked_pins(pins)
        if isinstance(result, dict) and stacked:
            # Altium allows it, but stacked pins hide how many share the net
            # and print their numbers over one another.
            result["stacked"] = stacked
        if isinstance(result, dict) and table:
            result.update(table)
        return result

    @mcp.tool()
    async def lib_add_symbol_rectangle(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        fill_color: int = -1,
        border_color: int = 0,
        line_width: int | None = None,
        is_solid: bool | None = None,
        owner_part_id: int | None = None,
        grid: int = _SCHEMATIC_GRID_MILS,
    ) -> dict[str, Any]:
        """Add a rectangle to the current symbol body.

        ADD THE BODY BEFORE THE PINS: drawing order is insertion order,
        and a filled rectangle added after the pins paints over their
        names (the only fix is rebuilding the symbol).

        Args:
            x1: First corner X in mils
            y1: First corner Y in mils
            x2: Opposite corner X in mils
            y2: Opposite corner Y in mils
            fill_color: Fill color index (-1 = no fill)
            border_color: Border color index
            line_width: Border width, 0 (smallest) to 3 (large); omit
                for Altium's default.
            is_solid: Fill (True) or outline only (False); omit and a
                fill colour makes it solid.
            owner_part_id: the part of a multi-part symbol it belongs to;
                omit for the current part.
            grid: the grid the corners snap to (default 100 mils); 0
                keeps them exactly as given.

        Returns:
            Dictionary confirming rectangle addition, with the style it
            now holds read back: ``color``, ``area_color``,
            ``line_width``, ``is_solid``.
        """
        if line_width is not None and line_width not in (0, 1, 2, 3):
            return {"success": False, "error": "line_width is 0 to 3"}
        params: dict[str, Any] = {
            "x1": _snap_grid(round(x1), grid),
            "y1": _snap_grid(round(y1), grid),
            "x2": _snap_grid(round(x2), grid),
            "y2": _snap_grid(round(y2), grid),
            "fill_color": fill_color,
            "border_color": border_color,
        }
        if line_width is not None:
            params["line_width"] = int(line_width)
        if is_solid is not None:
            params["is_solid"] = "true" if is_solid else "false"
        if owner_part_id is not None:
            params["owner_part_id"] = str(int(owner_part_id))
        bridge = get_bridge()
        result = await bridge.send_command_async("library.add_symbol_rectangle", params)
        return result

    @mcp.tool()
    async def lib_add_symbol_text(
        texts: list[dict[str, Any]],
        grid: int = _SCHEMATIC_GRID_MILS,
    ) -> dict[str, Any]:
        """Add MANY body-text items to the current symbol in ONE call.

        Free text such as polarity marks, pin-group headings and "NC".

        Args:
            texts: List of text dicts, each with:
                - text     (str, required; empty is refused)
                - x, y     (int, mils)
                - rotation (int, default 0), 0/90/180/270
                - font_size (int, default 10): Altium's font size, not
                  mils and not converted
                - font_name (str, default "Arial")
                - bold, italic (bool, default False)
                - owner_part_id (int, optional): as in ``lib_add_pins``,
                  1..part_count picks a sub-part, 0 shares it
            grid: the grid x and y snap to (default 100 mils); 0 keeps
                them.

        Returns:
            Dict with ``added``, ``failed``, ``total`` counts.
        """
        op_strs: list[str] = []
        for item in texts:
            content = _payload_safe(str(item.get("text", "")).strip())
            if not content:
                continue
            fields = [
                f"text={content}",
                f"x={_snap_grid(round(item.get('x', 0)), grid)}",
                f"y={_snap_grid(round(item.get('y', 0)), grid)}",
                f"rotation={round(item.get('rotation', 0))}",
                f"font_size={int(item.get('font_size', 10))}",
                f"font_name={_payload_safe(item.get('font_name', 'Arial'))}",
                f"bold={'true' if item.get('bold') else 'false'}",
                f"italic={'true' if item.get('italic') else 'false'}",
            ]
            if item.get("owner_part_id") is not None:
                fields.append(f"owner_part_id={int(item['owner_part_id'])}")
            op_strs.append(";".join(fields))
        if not op_strs:
            return {"error": "No texts provided", "added": 0}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.add_symbol_text",
            {"texts": "~~".join(op_strs)},
        )

    @mcp.tool()
    async def lib_add_symbol_lines(
        lines: list[dict[str, Any]],
        grid: int = 25,
    ) -> dict[str, Any]:
        """Add MANY lines to the current symbol body in ONE call.

        One Altium transaction for the whole list.

        Args:
            lines: list of dicts, each with keys ``x1``, ``y1``,
                ``x2``, ``y2`` (mils, int), ``width`` (int 0-3,
                default 1), an optional ``color`` (Altium colour
                integer) and ``owner_part_id`` (as in ``lib_add_pins``).
            grid: snap grid (mils) for the line endpoints. Glyph lines do
                NOT need the 100-mil pin grid (rule 15), so the default is
                a finer 25 mils for clean glyph detail; pass 100 mils for
                the coarse grid or 0 to disable snapping.

        Returns:
            Dict with ``added``, ``failed``, ``total`` counts.
        """
        op_strs: list[str] = []
        for line in lines:
            fields = [
                f"x1={_snap_grid(line.get('x1', 0), grid)}",
                f"y1={_snap_grid(line.get('y1', 0), grid)}",
                f"x2={_snap_grid(line.get('x2', 0), grid)}",
                f"y2={_snap_grid(line.get('y2', 0), grid)}",
                f"width={int(line.get('width', 1))}",
            ]
            if line.get("color") is not None:
                fields.append(f"color={int(line['color'])}")
            if line.get("owner_part_id") is not None:
                fields.append(f"owner_part_id={int(line['owner_part_id'])}")
            op_strs.append(";".join(fields))
        if not op_strs:
            return {"error": "No lines provided", "added": 0}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.add_symbol_lines",
            {"lines": "~~".join(op_strs)},
        )

    @mcp.tool()
    async def lib_add_symbol_arc(
        x_center: int,
        y_center: int,
        radius: int,
        start_angle: float = 0,
        end_angle: float = 360,
        width: int = 1,
        grid: int = 25,
        color: int | None = None,
        owner_part_id: int | None = None,
    ) -> dict[str, Any]:
        """Add an arc to the current library symbol.

        Args:
            x_center: Center X coordinate in mils
            y_center: Center Y coordinate in mils
            radius: Arc radius in mils
            start_angle: Start angle in degrees (0 = right, 90 = up)
            end_angle: End angle in degrees
            width: Line width (0=zero, 1=small, 2=medium, 3=large)
            grid: snap grid (mils); arcs are glyph detail and don't need
                the 100-mil pin grid (rule 15), so the default is a finer
                25 mils (e.g. inductor coils). Pass 100 mils for coarse,
                0 for none.
            color: line colour (Altium colour integer); omit for the
                default.
            owner_part_id: the part of a multi-part symbol it belongs to;
                omit for the current part.

        Returns:
            Dictionary confirming arc addition, with ``color`` and
            ``line_width`` read back
        """
        params: dict[str, Any] = {
            "x_center": _snap_grid(x_center, grid),
            "y_center": _snap_grid(y_center, grid),
            "radius": _snap_grid(radius, grid),
            "start_angle": start_angle,
            "end_angle": end_angle,
            "width": width,
        }
        if color is not None:
            params["color"] = int(color)
        if owner_part_id is not None:
            params["owner_part_id"] = str(int(owner_part_id))
        bridge = get_bridge()
        result = await bridge.send_command_async("library.add_symbol_arc", params)
        return result

    @mcp.tool()
    async def lib_add_symbol_polygon(
        vertices: str,
        grid: int = 25,
        fill_color: int | None = None,
        owner_part_id: int | None = None,
        color: int | None = None,
        line_width: int | None = None,
        is_solid: bool | None = None,
    ) -> dict[str, Any]:
        """Add a polygon (filled shape) to the current library symbol.

        Args:
            vertices: Comma-separated x,y coordinate pairs.
                Example: "0,0,100,0,100,100,0,100" creates a square with
                vertices at (0,0), (100,0), (100,100), (0,100).
                Minimum 3 vertices (6 values) required.
            grid: snap grid (mils) for the vertices. A filled polygon is
                glyph detail (e.g. a diode triangle) and doesn't need the
                100-mil pin grid (rule 15), so the default is a finer 25
                mils; pass 100 mils for coarse or 0 to disable snapping.
            fill_color: omit for a solid glyph in the line colour (a diode
                triangle); a colour such as 8454143, Altium's block yellow,
                makes it a filled BODY (an amplifier triangle); -1 draws
                an outline only.
            owner_part_id: the part of a multi-part symbol to draw on;
                omit for the current part.
            color: border colour (Altium colour integer).
            line_width: border width, 0 (smallest) to 3 (large).
            is_solid: fill (True) or outline only (False), over what
                ``fill_color`` implies.

        Returns:
            Dictionary confirming polygon addition with vertex count, and
            the style it now holds read back: ``color``, ``area_color``,
            ``line_width``, ``is_solid``
        """
        if line_width is not None and line_width not in (0, 1, 2, 3):
            return {"success": False, "error": "line_width is 0 to 3"}
        # Snap each (x, y) vertex pair to the chosen glyph grid (default 25;
        # finer than the 100-mil pin grid per rule 15) so triangles/chevrons
        # keep their shape instead of collapsing.
        try:
            coords = [float(v.strip()) for v in vertices.split(",") if v.strip()]
            if len(coords) >= 6 and len(coords) % 2 == 0:
                vertices = ",".join(
                    str(_snap_grid(round(c), grid)) if grid > 1 else format_length(c)
                    for c in coords
                )
        except (ValueError, AttributeError):
            # Pass through; bridge will reject malformed vertices itself.
            pass
        params: dict[str, Any] = {"vertices": vertices}
        if fill_color is not None:
            params["fill_color"] = int(fill_color)
        if owner_part_id is not None:
            params["owner_part_id"] = int(owner_part_id)
        if color is not None:
            params["color"] = int(color)
        if line_width is not None:
            params["line_width"] = int(line_width)
        if is_solid is not None:
            params["is_solid"] = "true" if is_solid else "false"
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.add_symbol_polygon",
            params,
        )
        return result

    @mcp.tool()
    async def lib_set_component_description(
        component_name: str,
        description: str,
    ) -> dict[str, Any]:
        """Set the description field on a library component.

        Args:
            component_name: Name of the component in the active library
            description: New description text

        Returns:
            Dictionary confirming the description was set
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.set_component_description",
            {"component_name": component_name, "description": description},
        )
        return result

    async def _pin_lists_by_library(items, shared):
        """A list of named symbols, read one library at a time: each
        library is brought forward once and all of its symbols are read in
        one request. None leaves anything else to the item-by-item run."""
        allowed = {"component_name", "library_path", "output_path", "inline_limit"}
        merged = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                return None
            m = {**shared, **item}
            if (
                set(m) - allowed
                or not str(m.get("component_name") or "").strip()
                or not isinstance(m.get("inline_limit", 150), int)
            ):
                return None
            merged.append(m)
        if len(merged) < 2:
            return None
        groups: dict[str, list[int]] = {}
        for i, m in enumerate(merged):
            groups.setdefault(str(m.get("library_path") or "").strip(), []).append(i)
        # The library in front first, before any other is brought forward.
        order = sorted(groups, key=lambda lib: lib != "")
        bridge = get_bridge()
        out: list[Any] = [None] * len(merged)
        for lib in order:
            idx = groups[lib]
            if lib:
                problem = await _open_document(bridge, lib)
                if problem:
                    for i in idx:
                        out[i] = {"success": False, "error": problem}
                    continue
            replies = await read_pin_lists(
                bridge, [str(merged[i]["component_name"]).strip() for i in idx]
            )
            for i in idx:
                m = merged[i]
                out[i] = _pin_list_reply(
                    dict(replies[str(m["component_name"]).strip()]),
                    str(m.get("output_path") or ""),
                    m.get("inline_limit", 150),
                )
        failed = sum(1 for r in out if isinstance(r, dict) and r.get("success") is False)
        return {
            "bulk": True,
            "count": len(merged),
            "succeeded": len(merged) - failed,
            "failed": failed,
            "libraries": len(groups),
            "items": out,
        }

    @mcp.tool()
    @bulk_items_by(_pin_lists_by_library)
    async def lib_get_pin_list(
        component_name: str = "",
        output_path: str = "",
        inline_limit: int = 150,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Get all pins of a library component.

        Name the component: without ``component_name`` this reads the
        current symbol, the one ``lib_add_pins`` writes into (see there),
        which need not be the one on screen. Pin names and types in a
        symbol can be wrong; check them against the datasheet before
        relying on them. With ``items`` the symbols of one library are
        read 25 to a request.

        Args:
            component_name: library reference of the symbol to read.
                Empty reads the current symbol.
            output_path: write the full pin array here as JSON and
                return a summary instead.
            inline_limit: above this many pins the array goes to a file
                (``pins_path``); 0 always returns inline.
            library_path: the .SchLib to read; it is brought to the front
                (opened if need be) first, so a sheet in front does not
                stop the read. Empty reads the library in front.

        Returns:
            "count", "component", and "pins", each with designator,
            name, electrical_type, x, y, orientation, hidden,
            ``owner_part_id`` and ``display_mode`` (0 normal, 1+ an
            alternate mode, not a duplicate). Spilled: "pins_path" and
            "summary" instead of "pins". Plus `_datasheet_guidance`.
        """
        bridge = get_bridge()
        if library_path:
            problem = await _open_document(bridge, library_path)
            if problem:
                return {"success": False, "error": problem}
        params: dict[str, Any] = {}
        if str(component_name).strip():
            params["component_name"] = component_name
        result = await bridge.send_command_async("library.get_pin_list", params)
        return _pin_list_reply(result, output_path, inline_limit)

    @mcp.tool()
    async def lib_set_pin_owner_part(
        pin_designators: str,
        owner_part_id: int,
        component_name: str = "",
    ) -> dict[str, Any]:
        """Reassign pins of a multi-part symbol to a sub-part, or to Part Zero.

        ``owner_part_id=0`` is Part Zero: the pin belongs to the package,
        not one sub-part, which is where supply pins go. A supply pin
        owned by a sub-part is drawn at every instance and can short two
        rails where instances sit close.

        Changes the library only. Placed instances pick it up on the
        next Update From Libraries, which produces an ECO.

        Args:
            pin_designators: comma-separated pin numbers, e.g. "3,12".
            owner_part_id: 0 for Part Zero, or 1..part_count.
            component_name: library reference of the symbol to edit.
                Empty edits the current symbol (see ``lib_add_pins``).

        Returns:
            Dictionary with "component", "owner_part_id", the
            "pins_changed" list and its "count".
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "pin_designators": pin_designators,
            "owner_part_id": int(owner_part_id),
        }
        if str(component_name).strip():
            params["component_name"] = str(component_name).strip()
        return await bridge.send_command_async("library.set_pin_owner_part", params)

    @mcp.tool()
    async def lib_export_kicad_symbol(
        component_name: str = "",
        output_path: str = "",
        reference: str = "U",
    ) -> dict[str, Any]:
        """Export a SchLib symbol to a KiCad .kicad_sym file.

        A KiCad 6+ symbol: a body rectangle round the pins and every pin
        with number, name, type and position, in mm. Naming a component
        leaves it current in the library (``current_component``), so a
        later call without a name, such as ``lib_add_pins``, acts on it.

        Args:
            component_name: LibRef to export. If empty, exports whatever
                component is currently selected in the SchLib.
            output_path: Destination .kicad_sym file. Defaults to
                workspace/<name>.kicad_sym.
            reference: Reference designator prefix for the symbol (default
                "U").

        Returns:
            {"output_path", "symbol", "pin_count"} or an error.
        """
        from pathlib import Path

        bridge = get_bridge()
        if component_name:
            await bridge.send_command_async(
                "library.set_current_component", {"name": component_name}
            )
        pin_data = await bridge.send_command_async("library.get_pin_list", {})
        if not isinstance(pin_data, dict):
            return {"success": False, "error": "could not read pin list"}
        name = component_name or str(pin_data.get("component") or "").strip()
        if not name:
            return {"success": False, "error": "no component selected and none named"}
        pins = pin_data.get("pins", []) or []

        from eda_agent.units import MM_PER_MIL as MM  # mils -> mm

        def esc(s: str) -> str:
            return str(s).replace("\\", "\\\\").replace('"', '\\"')

        # Altium electrical type -> KiCad pin electrical type.
        etype_map = {
            "input": "input",
            "output": "output",
            "io": "bidirectional",
            "bidirectional": "bidirectional",
            "opencollector": "open_collector",
            "open_collector": "open_collector",
            "openemitter": "open_emitter",
            "open_emitter": "open_emitter",
            "power": "power_in",
            "power_in": "power_in",
            "power_out": "power_out",
            "hiz": "tri_state",
            "tristate": "tri_state",
            "tri_state": "tri_state",
            "passive": "passive",
        }
        # Altium orientation 0/1/2/3 (right/up/left/down) -> KiCad pin angle.
        angle_map = {0: 0, 1: 90, 2: 180, 3: 270}
        # Unit direction of each orientation, to find each pin's body root.
        dir_map = {0: (1, 0), 1: (0, 1), 2: (-1, 0), 3: (0, -1)}
        PIN_LEN_MILS = 100

        roots_x: list[float] = []
        roots_y: list[float] = []
        pin_lines: list[str] = []
        for p in pins:
            try:
                px = float(p.get("x", 0))
                py = float(p.get("y", 0))
            except (TypeError, ValueError):
                continue
            orient = int(p.get("orientation", 0)) % 4
            dx, dy = dir_map[orient]
            roots_x.append((px - dx * PIN_LEN_MILS) * MM)
            roots_y.append((py - dy * PIN_LEN_MILS) * MM)
            ktype = etype_map.get(
                str(p.get("electrical_type", "")).strip().lower().replace(" ", ""),
                "unspecified",
            )
            number = esc(p.get("designator", ""))
            pname = esc(p.get("name", "") or "~")
            pin_lines.append(
                f"        (pin {ktype} line (at {px * MM:.4f} {py * MM:.4f} "
                f"{angle_map[orient]}) (length {PIN_LEN_MILS * MM:.4f})\n"
                f'          (name "{pname}" (effects (font (size 1.27 1.27))))\n'
                f'          (number "{number}" (effects (font (size 1.27 1.27)))))'
            )

        if roots_x and roots_y:
            minx, maxx = min(roots_x), max(roots_x)
            miny, maxy = min(roots_y), max(roots_y)
            if maxx - minx < 2.54:
                maxx = minx + 2.54
            if maxy - miny < 2.54:
                maxy = miny + 2.54
        else:
            minx, miny, maxx, maxy = -2.54, -2.54, 2.54, 2.54

        nm = esc(name)
        body = (
            f"(kicad_symbol_lib\n"
            f"  (version 20211014)\n"
            f"  (generator eda_agent)\n"
            f'  (symbol "{nm}"\n'
            f"    (in_bom yes)\n"
            f"    (on_board yes)\n"
            f'    (property "Reference" "{esc(reference)}" (at 0 {maxy + 2.54:.4f} 0)\n'
            f"      (effects (font (size 1.27 1.27))))\n"
            f'    (property "Value" "{nm}" (at 0 {miny - 2.54:.4f} 0)\n'
            f"      (effects (font (size 1.27 1.27))))\n"
            f'    (property "Footprint" "" (at 0 0 0)\n'
            f"      (effects (font (size 1.27 1.27)) hide))\n"
            f'    (property "Datasheet" "" (at 0 0 0)\n'
            f"      (effects (font (size 1.27 1.27)) hide))\n"
            f'    (symbol "{nm}_0_1"\n'
            f"      (rectangle (start {minx:.4f} {maxy:.4f}) (end {maxx:.4f} {miny:.4f})\n"
            f"        (stroke (width 0.254) (type default))\n"
            f"        (fill (type background)))\n"
            f"    )\n"
            f'    (symbol "{nm}_1_1"\n'
            + "\n".join(pin_lines)
            + ("\n" if pin_lines else "")
            + "    )\n"
            "  )\n"
            ")\n"
        )

        if output_path:
            out = Path(output_path)
        else:
            safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
            out = get_config().workspace_dir / f"{safe}.kicad_sym"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(body, encoding="utf-8")

        result = {
            "success": True,
            "output_path": str(out),
            "symbol": name,
            "pin_count": len(pin_lines),
        }
        # Naming a component SELECTS it, and the selection outlives this
        # call. Library tools that take no component name act on whatever
        # is current, so a later lib_add_pins would land here rather than
        # on whatever the caller was editing. Reported instead of
        # restored: the caller asked about this component, so leaving it
        # selected is reasonable, but leaving it silent is not.
        if component_name:
            result["current_component"] = name
            result["note"] = (
                f"the library is now on '{name}'; tools that take no component name will act on it"
            )
        return result

    @mcp.tool()
    async def lib_split_pin_functions() -> dict[str, Any]:
        """Split slash-delimited pin names into pin function lists.

        For the current library symbol (see ``lib_add_pins``), parses each
        pin whose name is `PRIMARY/ALT1/ALT2/...` into the pin's function
        list (the alternate-function popup). The pin's name is left as it
        was: shorten it yourself if only `PRIMARY` should show. Pins
        without a `/` are unchanged.

        Returns:
            {"pins_processed": N}, every pin looked at, with or without
            a `/`.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("library.split_pin_functions", {})

    @mcp.tool()
    async def lib_set_symbol_parts(
        name: str,
        library_path: str = "",
        part_count: int | None = None,
        display_mode_count: int | None = None,
        remove_parts: list[int] | None = None,
        allow_pins: bool = False,
    ) -> dict[str, Any]:
        """Set how many parts and display modes a SchLib symbol has, or
        remove given parts.

        Uses the library editor's own Add Part / Remove Part and Add /
        Remove Display Mode, one step at a time, each read back. Parts
        and modes are added and removed at the end: a part count going
        from 4 to 2 removes parts 4 and 3 WITH THEIR PINS and graphics
        (``pins_removed`` says how many). A new part or mode is empty;
        draw it with lib_add_pins and the lib_add_symbol_* tools.

        Args:
            name: The symbol (its library reference).
            library_path: The .SchLib. Defaults to the focused library.
            part_count: Parts wanted, from 1. Omit to leave as is.
            display_mode_count: Display modes wanted, from 1 (the normal
                mode only). Omit to leave as is.
            remove_parts: Part numbers to take out from anywhere, e.g.
                [4, 6, 11]: removed highest first, each checked by what
                every other part still holds; the parts after a removed
                one move down. Given alone, without the counts. A part
                that still has pins is refused (``PART_HAS_PINS``, nothing
                changed) unless ``allow_pins``.
            allow_pins: Remove parts in ``remove_parts`` with their pins.

        Does NOT save the library.

        Returns:
            ``part_count_before``, ``part_count``,
            ``display_mode_count_before``, ``display_mode_count``,
            ``pins_removed``, and ``complete`` (false with ``stopped``
            saying which step did not take). With ``remove_parts``:
            ``removed_parts`` and ``parts`` (pins per part left).
        """
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        if remove_parts:
            if part_count is not None or display_mode_count is not None:
                return {
                    "ok": False,
                    "reason": "give remove_parts alone, without part_count or display_mode_count",
                }
            if any(int(p) < 1 for p in remove_parts):
                return {"ok": False, "reason": "parts are numbered from 1"}
            params_rm: dict[str, Any] = {
                "name": name.strip(),
                "remove_parts": ",".join(str(int(p)) for p in remove_parts),
                "allow_pins": "true" if allow_pins else "false",
            }
            path = library_path.strip()
            if path:
                if not Path(path).is_file():
                    return {"ok": False, "reason": f"{path} is not a file"}
                params_rm["library_path"] = path
            return await get_bridge().send_command_async(
                "library.set_symbol_parts", params_rm, timeout=60.0
            )
        if part_count is None and display_mode_count is None:
            return {
                "ok": False,
                "reason": "give part_count, display_mode_count, remove_parts, or both counts",
            }
        params: dict[str, Any] = {"name": name.strip()}
        for key, value in (("part_count", part_count), ("display_mode_count", display_mode_count)):
            if value is None:
                continue
            if value < 1:
                return {"ok": False, "reason": f"{key} starts at 1"}
            params[key] = str(value)
        path = library_path.strip()
        if path:
            if not Path(path).is_file():
                return {"ok": False, "reason": f"{path} is not a file"}
            params["library_path"] = path
        bridge = get_bridge()
        return await bridge.send_command_async("library.set_symbol_parts", params, timeout=60.0)

    @mcp.tool()
    async def lib_set_symbol_aliases(
        name: str,
        library_path: str = "",
        add: list[str] | None = None,
        remove: list[str] | None = None,
    ) -> dict[str, Any]:
        """Read, add or remove a SchLib symbol's aliases.

        An alias lets one symbol be placed under several part names (a
        74HC00 drawn once, offered as 74HCT00 too). Removal runs before
        adding. Call with only ``name`` to read.

        Args:
            name: The symbol (its library reference).
            library_path: The .SchLib. Defaults to the focused library.
            add: Alias names to add.
            remove: Alias names to remove.

        Does NOT save the library.

        Returns:
            ``aliases_before`` and ``aliases``.
        """
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        params: dict[str, Any] = {"name": name.strip()}
        for key, values in (("add", add), ("remove", remove)):
            items = [v.strip() for v in (values or []) if v and v.strip()]
            if any("\t" in v for v in items):
                return {"ok": False, "reason": f"{key}: an alias cannot hold a tab"}
            if items:
                params[key] = "\t".join(items)
        path = library_path.strip()
        if path:
            if not Path(path).is_file():
                return {"ok": False, "reason": f"{path} is not a file"}
            params["library_path"] = path
        return await get_bridge().send_command_async(
            "library.set_symbol_aliases", params, timeout=60.0
        )

    @mcp.tool()
    async def lib_set_pin_timing(
        component_name: str,
        pins: dict[str, dict[str, float]],
        library_path: str = "",
    ) -> dict[str, Any]:
        """Set symbol pins' package length and propagation delay.

        The length and delay inside the package, from the die to the
        pin, which Altium adds to a net's routed length when it matches
        lengths. Every pin with the designator is set, a pin repeated in
        another display mode too. The edit is in memory until
        app_save_all.

        Args:
            component_name: The symbol in the .SchLib.
            pins: designator -> ``{"package_length_mil": 120.5,
                "propagation_delay_ps": 35}``; either key alone sets only
                that value. 0 clears it.
            library_path: The .SchLib. Defaults to the focused library.

        Returns:
            ``pins_changed``, ``not_found`` (designators no pin has) and
            ``pins`` [{designator, package_length_mil,
            propagation_delay_ps}], read back from every pin.
        """
        if not component_name.strip():
            return {"ok": False, "reason": "component_name is required"}
        if not pins:
            return {"ok": False, "reason": "pins is empty"}
        items = []
        for des, values in pins.items():
            des = str(des).strip()
            if not des or any(c in des for c in ("=", ",", "~~")):
                return {
                    "ok": False,
                    "reason": f"pin designator {des!r} is empty or holds '=', ',' or '~~'",
                }
            if not isinstance(values, dict):
                return {"ok": False, "reason": f"pin {des}: give a dict of values"}
            unknown = set(values) - {"package_length_mil", "propagation_delay_ps"}
            if unknown or not values:
                return {
                    "ok": False,
                    "reason": f"pin {des}: the keys are "
                    "package_length_mil and propagation_delay_ps",
                }
            fields = []
            for key in ("package_length_mil", "propagation_delay_ps"):
                value = values.get(key)
                if value is None:
                    fields.append("")
                    continue
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    return {"ok": False, "reason": f"pin {des}: {key} is not a number"}
                if not math.isfinite(number) or number < 0:
                    return {"ok": False, "reason": f"pin {des}: {key} must be 0 or more"}
                fields.append(repr(number))
            items.append(f"{des}={fields[0]},{fields[1]}")
        params: dict[str, Any] = {
            "component_name": component_name.strip(),
            "pins": "~~".join(items),
        }
        if library_path.strip():
            params["library_path"] = library_path.strip()
        return await get_bridge().send_command_async(
            "library.set_pin_timing", params, timeout=120.0
        )
