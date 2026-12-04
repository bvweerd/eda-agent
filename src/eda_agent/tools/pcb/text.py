# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""PCB text, silkscreen, designators and dimensions.

Part of the pcb tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any

from ...bridge import get_bridge
from ...layout import dimensions
from ...units import format_length
from . import _TEXT_ANCHORS, _dimension_values, _text_anchor


def register(mcp):
    """Register these 11 pcb tools."""

    @mcp.tool()
    async def pcb_auto_position_text(
        designators: list[str] | None = None,
        name_position: str | None = None,
        comment_position: str | None = None,
    ) -> dict[str, Any]:
        """Put parts' designator and comment back in Altium's automatic
        positions, or at a chosen anchor.

        With no position given, Altium re-places both texts at each
        part's current anchor (a part set to manual stays). Altium moves
        only text that is shown: a hidden designator or comment takes
        the anchor and keeps its place (``name_shown`` /
        ``comment_shown`` in the reply). Unlike pcb_autoplace_silkscreen,
        this does not look for clearance.

        Args:
            designators: The parts. ``None`` means every part.
            name_position, comment_position: One of manual, top_left,
                center_left, bottom_left, top_center, center,
                bottom_center, top_right, center_right, bottom_right
                (the part's own frame, so a rotated part turns them),
                or Altium's number 0 to 9.

        Returns:
            ``parts``, ``not_found`` and ``changed`` (each part's
            anchors, shown flags and text positions ``before`` and
            ``after``, the first 200).
        """
        params: dict[str, Any] = {}
        items = [d.strip() for d in (designators or []) if d and d.strip()]
        if designators is not None and not items:
            return {"ok": False, "reason": "designators is empty"}
        if items:
            params["designators"] = "\t".join(items)
        for key, value in (
            ("name_position", name_position),
            ("comment_position", comment_position),
        ):
            if value is None:
                continue
            anchor = _text_anchor(value)
            if anchor is None:
                return {
                    "ok": False,
                    "reason": f"{key} is one of " + ", ".join(_TEXT_ANCHORS) + " or 0 to 9",
                }
            params[key] = str(anchor)
        return await get_bridge().send_command_async(
            "pcb.auto_position_text", params, timeout=120.0
        )

    @mcp.tool()
    async def pcb_autoplace_silkscreen(
        silk_clearance_mils: float | None = None,
        mask_clearance_mils: float | None = None,
        mask_expansion_mils: float = 4,
        designators: list[str] | None = None,
        rotations: list[float] | None = None,
        check_only: bool = False,
    ) -> dict[str, Any]:
        """Move designators that break silk clearance to a clear position.

        With ``check_only`` nothing is moved: it lists the designators that
        need work and, for each, the anchors (and angles) that would clear
        (``options``: [{designator, options: [{anchor, rotation}]}]; an
        empty list means none clears, so it needs a hand). Put one there
        with ``pcb_auto_position_text`` (``name_position`` = the anchor).

        A visible designator that is closer than the silk clearance to
        anything else on its overlay layer (component outlines, texts,
        fills), closer than the mask clearance to a pad's mask opening on
        its side, or off the board, is tried at a ring of auto-position
        anchors and left on the first that clears. A designator that is
        already clear is not touched, and one no anchor clears goes back
        where it was and is listed in ``unplaced_designators`` for a
        person. First-fit on bounding rectangles, so it errs towards
        "blocked"; run DRC after.

        Args:
            silk_clearance_mils: Silk to silk clearance. ``None`` reads the
                board's Silk To Silk rule.
            mask_clearance_mils: Silk to solder mask clearance. ``None``
                reads the board's Silk To Solder Mask rule.
            mask_expansion_mils: How far a pad's mask opening extends past
                its copper (default 4, Altium's default).
            designators: Only these components. ``None`` means all.
            rotations: Reading directions in board degrees, tried in
                order (``[0, 90]``: horizontal, else vertical). A
                designator at none of them is turned even when clear;
                each angle gets the whole anchor ring before the next.
                One that nothing clears keeps its own angle and place.
                Different parts, different directions: ``items``.

        Refused with NO_CLEARANCE, moving nothing, when a clearance is
        neither given nor readable from an enabled rule.

        Returns:
            ``placed``, ``turned`` (placed at a new angle),
            ``already_clear``, ``unplaced``, ``hidden``,
            ``total``, the placed and unplaced designators, and each
            clearance used with its source (``argument`` or the rule's
            name). ``skipped`` is ``unplaced + hidden``.
        """
        params: dict[str, str] = {"mask_expansion_mils": str(float(mask_expansion_mils))}
        for name, val in (
            ("silk_clearance_mils", silk_clearance_mils),
            ("mask_clearance_mils", mask_clearance_mils),
        ):
            if val is not None:
                if val < 0:
                    return {"ok": False, "reason": f"{name} cannot be negative"}
                params[name] = str(float(val))
        if mask_expansion_mils < 0:
            return {"ok": False, "reason": "mask_expansion_mils cannot be negative"}
        if designators:
            bad = [d for d in designators if "|" in str(d)]
            if bad:
                return {"ok": False, "reason": f"a designator cannot contain |: {bad[0]}"}
            params["designators"] = "|".join(str(d) for d in designators)
        if rotations:
            try:
                params["rotations"] = "|".join(format_length(float(r)) for r in rotations)
            except (TypeError, ValueError):
                return {"ok": False, "reason": "rotations are angles in degrees"}
        if check_only:
            params["check_only"] = "true"
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.autoplace_silkscreen", params)

    @mcp.tool()
    async def pcb_copy_designators_to_mech(layer: str = "Mechanical1") -> dict[str, Any]:
        """Copy each component designator onto a mechanical layer (assembly prep).

        Places a `.Designator` special-string text on `layer` over every
        component, for an assembly drawing that survives silkscreen edits.

        Args:
            layer: target mechanical layer (default Mechanical1).

        Returns:
            {"copied": N, "layer": "..."}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.copy_designators_to_mech", {"layer": layer})

    @mcp.tool()
    async def pcb_resize_designators(
        designators: list[str] | None = None,
        top_layer: str = "",
        bottom_layer: str = "",
        smallest_mm: float = 0.1,
        largest_mm: float = 1.0,
        stroke_share: float = 0.25,
        stroke_cap_mm: float = 0.254,
        dry_run: bool = True,
        board_path: str = "",
    ) -> dict[str, Any]:
        """Resize, turn and centre designators to fit their parts, for an
        assembly drawing.

        A stroke font centred on the part, along its longer side, the characters
        sharing that side but no taller than the part is wide, kept between
        ``smallest_mm`` and ``largest_mm``; the stroke is ``stroke_share`` of
        the height, at most ``stroke_cap_mm``. Bottom parts read mirrored;
        upright parts turn 90 degrees on the top and 270 on the bottom. The
        outline is the part without its designator and comment. Run it
        again after parts move.

        Args:
            designators: Only these parts; empty for every part.
            top_layer, bottom_layer: Layers to move the texts to, usually two
                mechanical layers of an assembly drawing ("Mechanical10",
                "Mechanical11"). Empty leaves each text on its layer.
            smallest_mm, largest_mm, stroke_share, stroke_cap_mm: The bounds.
            dry_run: True (default) only plans; False writes and reads back.
            board_path: The .PcbDoc; defaults to the focused board.

        Returns:
            ``plan`` per part (height, stroke, angle, mirrored, ``move_to``;
            ``limited_by_width`` and ``natural_mm`` where they apply),
            ``turned``, ``limited_by_width``; once written also ``held``,
            ``refused``, ``missing`` and ``wrong`` (part and what read back
            differently).
        """
        from ...design.designator_sizing import (
            DesignatorLimits,
            batch_op,
            shortfalls,
            size_designator,
        )

        limits = DesignatorLimits(
            smallest_mm=smallest_mm,
            largest_mm=largest_mm,
            stroke_share=stroke_share,
            stroke_cap_mm=stroke_cap_mm,
            top_layer=top_layer.strip(),
            bottom_layer=bottom_layer.strip(),
        )
        if limits.problems():
            return {"ok": False, "reason": "; ".join(limits.problems())}
        names = [d.strip() for d in designators or [] if d.strip()]
        if any(c in d for d in names for c in ("|", ";", "=", "~~")):
            return {"ok": False, "reason": "a designator holds | ; = or ~~"}
        on_board = {"board_path": board_path} if board_path else {}
        bridge = get_bridge()
        read = await bridge.send_command_async(
            "pcb.part_outlines", {**on_board, "designators": "|".join(names)}, timeout=300.0
        )
        if not isinstance(read, dict) or "parts" not in read:
            return read
        parts = {p["designator"]: p for p in read["parts"]}
        plans = [size_designator(p, limits) for p in parts.values()]
        out: dict[str, Any] = {
            "board": read.get("board"),
            "dry_run": dry_run,
            "parts": len(plans),
            "turned": [p["designator"] for p in plans if p["angle"]],
            "limited_by_width": [p["designator"] for p in plans if p.get("limited_by_width")],
            "plan": plans,
        }
        if dry_run or not plans:
            return out
        wrote = await bridge.send_command_async(
            "pcb.set_designator_texts",
            {**on_board, "ops": "~~".join(batch_op(p) for p in plans)},
            timeout=600.0,
        )
        if not isinstance(wrote, dict) or "parts" not in wrote:
            return {**out, "write": wrote}
        planned = {p["designator"]: p for p in plans}
        wrong = []
        for row in wrote["parts"]:
            name = row.get("designator")
            issues = [] if row.get("held") else ["Altium did not keep the write"]
            if name in planned:
                issues += shortfalls(planned[name], parts[name], row.get("label") or {})
            if issues:
                wrong.append({"designator": name, "issues": issues})
        out.update(
            held=wrote.get("held"),
            refused=wrote.get("refused"),
            missing=wrote.get("missing"),
            wrong=wrong,
        )
        return out

    @mcp.tool()
    async def pcb_set_text_visibility(
        designators: bool | None = None,
        comments: bool | None = None,
        filter: list[str] | None = None,
    ) -> dict[str, Any]:
        """Bulk-toggle component designator and / or comment visibility.

        Args:
            designators: If True/False, set ``Component.NameOn`` for
                matched components. ``None`` leaves designator visibility
                alone.
            comments: If True/False, set ``Component.CommentOn``. ``None``
                leaves comment visibility alone.
            filter: Restrict to these designator names (e.g. ``["U1",
                "U2", "C5"]``). ``None`` applies to every component.
                Match is case-sensitive whole-string.

        At least one of ``designators`` / ``comments`` must be supplied.

        Returns:
            Dict with:
              - ``matched``: components inspected (after filter)
              - ``updated_names``: components whose NameOn flipped
              - ``updated_comments``: components whose CommentOn flipped
        """
        if designators is None and comments is None:
            return {"ok": False, "reason": ("supply at least one of designators / comments")}
        bridge = get_bridge()
        params: dict[str, str] = {}
        if designators is not None:
            params["designators"] = "true" if designators else "false"
        if comments is not None:
            params["comments"] = "true" if comments else "false"
        if filter:
            params["filter"] = "|".join(str(d) for d in filter)
        return await bridge.send_command_async(
            "pcb.set_text_visibility",
            params,
        )

    @mcp.tool()
    async def pcb_set_text_style(
        height_mils: float | None = None,
        stroke_mils: float | None = None,
        designators: list[str] | None = None,
        which: str = "designator",
    ) -> dict[str, Any]:
        """Set the height and stroke width of component designators or comments.

        Stroke text has a height and a stroke width only; the characters
        scale with the height (0.8 mm / 0.1 mm is ``height_mils=31.5,
        stroke_mils=3.94``).

        For free texts use ``obj_modify`` on ``eTextObject`` with
        ``Height`` and ``StrokeWidth`` (filter ``IsDesignator=false``).

        Args:
            height_mils: Text height in mils. ``None`` leaves it.
            stroke_mils: Stroke width in mils. ``None`` leaves it.
            designators: Only these components (e.g. ``["U1", "R5"]``).
                ``None`` applies to every component.
            which: ``"designator"`` (default), ``"comment"`` or ``"both"``.

        At least one of ``height_mils`` / ``stroke_mils`` must be given.

        Returns:
            Dict with ``matched`` components, ``changed`` and ``failed``
            texts, ``not_found`` designators, and ``texts``: each one's
            height and stroke as read back after the write. ``success``
            is false when any text did not take or a designator was not
            found.
        """
        if height_mils is None and stroke_mils is None:
            return {"ok": False, "reason": "give height_mils, stroke_mils or both"}
        if which not in ("designator", "comment", "both"):
            return {"ok": False, "reason": 'which is "designator", "comment" or "both"'}
        for name, val in (("height_mils", height_mils), ("stroke_mils", stroke_mils)):
            if val is not None and not val > 0:
                return {"ok": False, "reason": f"{name} must be above zero"}
        bad = [d for d in designators or [] if "|" in str(d)]
        if bad:
            return {"ok": False, "reason": f"a designator cannot contain |: {bad[0]}"}
        bridge = get_bridge()
        params: dict[str, str] = {"which": which}
        if height_mils is not None:
            params["height_mils"] = str(float(height_mils))
        if stroke_mils is not None:
            params["stroke_mils"] = str(float(stroke_mils))
        if designators:
            params["designators"] = "|".join(str(d) for d in designators)
        return await bridge.send_command_async("pcb.set_text_style", params)

    @mcp.tool()
    async def pcb_place_text(
        text: str,
        x: float,
        y: float,
        layer: str = "TopOverlay",
        height: float = 60,
        rotation: float = 0,
        stroke: float = 0,
        kind: str = "",
        stroke_font: str = "",
        font_name: str = "",
        bold: bool | None = None,
        italic: bool | None = None,
        justification: str = "",
        frame_width: float = 0,
        frame_height: float = 0,
        inverted: bool | None = None,
        margin: float | None = None,
        mirror: bool | None = None,
    ) -> dict[str, Any]:
        """Place a text string on the active PCB.

        Args:
            text: Text content to place
            x: Text X position in the session's unit (length_units),
                as every length here. With a justification, the point
                the justification names (the centre for "center").
            y: Text Y position, as x.
            layer: PCB layer name (default "TopOverlay"). Common choices:
                "TopOverlay", "BottomOverlay", "TopLayer", "BottomLayer",
                "Mechanical1" and up, or the board's own layer name
            height: Text height (default 60 mil), decimals allowed
            rotation: Rotation angle in degrees (default 0); a justified
                text turns about its justification point.
            stroke: Stroke width; 0 keeps Altium's default.
                To resize existing designators use ``pcb_set_text_style``.
            kind: "stroke" or "truetype"; empty keeps Altium's default.
                font_name, bold, italic or inverted alone ask for truetype.
            stroke_font: "default", "sans_serif" or "serif" (stroke only).
            font_name: TrueType font name, e.g. "Arial".
            bold: TrueType bold.
            italic: TrueType italic.
            justification: top_left, top_center, top_right, center_left,
                center, center_right, bottom_left, bottom_center or
                bottom_right. Makes the text multiline: Altium justifies a
                text only inside its frame, a single-line text ignores it.
            frame_width: Frame width; 0 = as wide as the text's
                longest line, measured on the placed text. A frame narrower
                than a line wraps it at its spaces: Altium grows a frame
                only to the longest word (plus margin).
            frame_height: Frame height; 0 = fitted to the text (all
                its lines).
            inverted: TrueType text cut out of a filled box (silkscreen
                labels). On a justified text the filled box is the frame,
                so frame_width / frame_height make the label larger.
            margin: Inverted margin, the minimum fill round the text.
            mirror: None mirrors a text on a bottom layer (BottomOverlay,
                BottomLayer, BottomSolder, BottomPaste), as Altium's Place
                String does, so it reads right from below. True / False
                force it (True for a bottom mechanical layer). The text
                keeps the box it has unmirrored, so x / y mean the same.

        Returns:
            Dictionary with placed text properties as read back from the
            placed text: height, stroke, kind, font_id, font_name, bold,
            italic, mirror, multiline, justification, frame, inverted,
            margin, location (the frame's corner) and bounds.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "text": text,
            "x": str(x),
            "y": str(y),
            "layer": layer,
            "height": str(height),
            "rotation": str(rotation),
        }
        if stroke:
            params["stroke"] = str(stroke)
        for name, value in (
            ("kind", kind),
            ("stroke_font", stroke_font),
            ("font_name", font_name),
            ("justification", justification),
        ):
            if value:
                params[name] = value
        for name, flag in (
            ("bold", bold),
            ("italic", italic),
            ("inverted", inverted),
            ("mirror", mirror),
        ):
            if flag is not None:
                params[name] = "true" if flag else "false"
        for name, mils in (("frame_width", frame_width), ("frame_height", frame_height)):
            if mils:
                params[name] = str(mils)
        if margin is not None:
            params["margin"] = str(margin)
        result = await bridge.send_command_async("pcb.place_text", params)
        return result

    @mcp.tool()
    async def pcb_get_dimensions(index: int = -1, pieces: bool = False) -> dict[str, Any]:
        """Read the board's dimensions: kind, position, references, callouts.

        Each dimension's ``references`` say whether Altium bound that end to
        a board object (``bound``: it follows the pad or arc when that
        moves). ``texts`` are the callouts as drawn. Kinds: linear, angular,
        radial, leader, datum, baseline, center, original, linear_diameter,
        radial_diameter, each with its own values (angle, size, radius,
        sector, label, shape, text_locations).

        Args:
            index: One dimension by its index; -1 (default) reads all.
            pieces: Also list the tracks, arcs and texts it is drawn from.

        Returns:
            ``count`` (dimensions on the board) and ``dimensions``.
        """
        params = {"index": str(int(index))}
        if pieces:
            params["pieces"] = "true"
        return await get_bridge().send_command_async("pcb.get_dimensions", params)

    @mcp.tool()
    async def pcb_dimension_bindings() -> dict[str, Any]:
        """Which dimensions have ends bound to board objects.

        A bound end follows its pad or arc when that moves. pcb_edit_dimension
        refuses to change a bound dimension's geometry unless told to unbind
        it, after which it no longer follows. A radial or diameter is bound
        to its arc and is never unbound (free, it reads 0).

        Returns:
            ``bound``: each bound dimension's index, kind, x, y and how many
            of its references are bound; ``count`` dimensions on the board.
        """
        reply = await get_bridge().send_command_async(
            "pcb.get_dimensions", {"index": "-1", "bound_only": "true"}
        )
        if not isinstance(reply, dict) or "dimensions" not in reply:
            return reply
        bound = [
            {
                "index": d.get("index"),
                "kind": d.get("kind"),
                "x": d.get("x"),
                "y": d.get("y"),
                "bound_references": sum(1 for r in d.get("references", []) if r.get("bound")),
            }
            for d in reply["dimensions"]
        ]
        return {"count": reply.get("count"), "bound": bound}

    @mcp.tool()
    async def pcb_create_dimension(
        kind: str,
        points: list,
        layer: str = "TopOverlay",
        angle: float = 0,
        offset: float = 300,
        spacing: float = 300,
        label: str = "",
        shape: str = "none",
        radius: float | None = None,
        sector: int = 1,
        size: float | None = None,
        text_height: float | None = None,
        line_width: float | None = None,
        unit: str = "",
        precision: int | None = None,
        prefix: str | None = None,
        suffix: str | None = None,
    ) -> dict[str, Any]:
        """Draw a measuring dimension from points: Altium works out the value.

        Its ends are FREE points: they do not follow a pad that moves later
        (a script cannot bind them; dragging an end onto a pad in Altium
        does). A radial needs that binding (free, it draws 0), so a radius
        is drawn as a leader from the arc labelled "R <radius>": right when
        placed, not following the arc after. A diameter is refused.

        Args:
            kind: linear, angular, radial, leader, datum, baseline, center,
                original.
            points: [x, y] pairs. linear: the two points. angular: vertex,
                one point on each line. radial: the arc's centre, and the
                point on the arc to call out from unless radius is given.
                leader: tip, bends, end. datum: origin, then each point.
                baseline: base, then each point. center: the centre.
                original: start, end.
            layer: Layer to draw on (default TopOverlay).
            angle: Measuring direction in degrees (linear, datum, baseline;
                the cross's turn on a center).
            offset: How far the line (linear), callout row (datum) or first
                line (baseline) sits from the points.
            spacing: Distance between a baseline's lines.
            label, shape: A leader's text and frame (none, round, square).
            radius, sector: An angular's arc radius and which of the four
                angles (1-4); the radius a radial calls out.
            size: A center mark's size.
            text_height, line_width, unit (mil, mm, deg), precision,
                prefix, suffix: The callout's style.

        Returns:
            ``created`` and the new ``dimension`` as pcb_get_dimensions
            reads it (its ``index`` for pcb_edit_dimension).
        """
        try:
            params = dimensions.params_for(
                kind,
                points,
                angle=angle,
                offset=offset,
                spacing=spacing,
                radius=radius,
                label_unit=unit,
                label_precision=precision,
            )
            params.update(
                _dimension_values(
                    angle=angle,
                    label=label or None,
                    shape=shape if kind.strip().lower() == "leader" else None,
                    sector=sector if kind.strip().lower() == "angular" else None,
                    size=size
                    if size is not None
                    else (100 if kind.strip().lower() == "center" else None),
                    text_height=text_height,
                    line_width=line_width,
                    unit=unit,
                    precision=precision,
                    prefix=prefix,
                    suffix=suffix,
                )
            )
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        params["layer"] = layer
        reply = await get_bridge().send_command_async("pcb.create_dimension", params)
        if kind.strip().lower() == "radial" and isinstance(reply, dict) and reply.get("created"):
            reply["note"] = (
                "drawn as a leader labelled with the radius: Altium "
                "binds a radial dimension to an arc only when it is "
                "placed by hand, so this label does not follow the "
                "arc if its radius changes"
            )
        return reply

    @mcp.tool()
    async def pcb_edit_dimension(
        index: int,
        x: float,
        y: float,
        keep_bindings: bool = True,
        points: list | None = None,
        dx: float = 0,
        dy: float = 0,
        angle: float | None = None,
        offset: float | None = None,
        spacing: float | None = None,
        label: str | None = None,
        shape: str | None = None,
        radius: float | None = None,
        sector: int | None = None,
        size: float | None = None,
        text_height: float | None = None,
        line_width: float | None = None,
        unit: str | None = None,
        precision: int | None = None,
        prefix: str | None = None,
        suffix: str | None = None,
    ) -> dict[str, Any]:
        """Change a dimension: its points, position, angle or style.

        A dimension with ends bound to board objects (pcb_dimension_bindings)
        is refused for geometry changes while keep_bindings is true. With
        keep_bindings=false its ends are unbound first: it is then drawn as
        before but NO LONGER FOLLOWS the pad or arc it was bound to (fine
        when the drawing is redone by a tool anyway; rebind by dragging an
        end onto the object in Altium). keep_bindings=false alone just
        unbinds. A radial or diameter keeps its arc: only style changes.

        Args:
            index, x, y: The dimension, as pcb_get_dimensions gives it; x, y
                must still match (a stale index is refused).
            keep_bindings: False unbinds bound ends (see above).
            points: New points, as pcb_create_dimension takes them.
            dx, dy: Move the whole dimension.
            angle, offset, spacing, label, shape, radius, sector, size,
                text_height, line_width, unit, precision, prefix, suffix:
                As in pcb_create_dimension.

        Returns:
            ``edited``, ``unbound`` (references released) and the
            ``dimension`` as read afterwards.
        """
        params: dict[str, str] = {
            "index": str(int(index)),
            "x": format_length(x),
            "y": format_length(y),
        }
        if not keep_bindings:
            params["keep_bindings"] = "false"
        try:
            if points is not None:
                current = await get_bridge().send_command_async(
                    "pcb.get_dimensions", {"index": str(int(index))}
                )
                found = (current or {}).get("dimensions") or []
                if not found:
                    return {"ok": False, "reason": f"no dimension at index {index}"}
                kind = found[0].get("kind", "")
                use_angle = angle if angle is not None else float(found[0].get("angle") or 0)
                geo = dimensions.params_for(
                    kind, points, angle=use_angle, offset=offset, spacing=spacing, radius=radius
                )
                geo.pop("kind", None)
                params.update(geo)
            params.update(
                _dimension_values(
                    angle=angle,
                    label=label,
                    shape=shape,
                    sector=sector,
                    size=size,
                    radius=radius if points is None else None,
                    text_height=text_height,
                    line_width=line_width,
                    unit=unit or "",
                    precision=precision,
                    prefix=prefix,
                    suffix=suffix,
                )
            )
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        if dx:
            params["dx"] = format_length(dx)
        if dy:
            params["dy"] = format_length(dy)
        return await get_bridge().send_command_async("pcb.edit_dimension", params)
