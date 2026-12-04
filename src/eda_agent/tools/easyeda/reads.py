# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""EasyEDA board reads.

Part of the easyeda tools; see the package docstring.
"""

from __future__ import annotations

import json
from typing import Any

from . import (
    _call,
    _schematic_scope,
)


def register(mcp):
    """Register these 32 easyeda tools; return them by name."""

    @mcp.tool()
    async def easyeda_get_components() -> dict[str, Any]:
        """Every component placed on the current PCB.

        Designator, footprint, layer, position and rotation as the
        editor reports them.
        """
        return _call("pcb.components")

    @mcp.tool()
    async def easyeda_get_nets() -> dict[str, Any]:
        """Nets in the design, with the pins on each.

        The board read is tried first, then the schematic netlist.

        THE SCHEMATIC PATH EXISTS BECAUSE THE OBVIOUS ONE RETURNS
        NOTHING. Measured on a schematic with 332 connected
        pins: sch_Net.getAllNets, getAllNetsName and
        getCurrentProjectAllNets each returned an EMPTY LIST. Not an
        error, not a refusal, just zero, which reads as a design with
        no nets and is the quietest way to be wrong.

        The netlist has them: every part carries pin number to net
        name, so the nets and their members can be rebuilt exactly.
        That also gives something the raw net list would not, the pins
        on each net, which is what a fanout or single-pin check needs.
        """
        board = _call("pcb.nets", timeout=60.0)
        if board.get("ok"):
            nets = board.get("nets")
            if isinstance(nets, list) and nets:
                board["source"] = "pcb.nets"
                board["net_count"] = len(nets)
                return board

        reply = _call("sch.netlist", timeout=60.0)
        if not reply.get("ok"):
            # Neither source answered. Return the BOARD failure, since
            # that is the one a caller on a PCB was asking about.
            return board if not board.get("ok") else reply

        raw = reply.get("netlist")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError):
                raw = None
        if not isinstance(raw, dict):
            return board

        members: dict[str, list] = {}
        for entry in raw.values():
            if not isinstance(entry, dict):
                continue
            props = entry.get("props") if isinstance(entry.get("props"),
                                                     dict) else {}
            designator = str(props.get("Designator") or "").strip()
            pins = entry.get("pins")
            if not isinstance(pins, dict):
                continue
            for number, net in pins.items():
                name = str(net or "").strip()
                if not name:
                    continue
                members.setdefault(name, []).append(
                    f"{designator or '?'}.{number}")

        nets = [{"name": name, "pin_count": len(pins),
                 "pins": sorted(pins)}
                for name, pins in sorted(members.items())]
        single = [n["name"] for n in nets if n["pin_count"] < 2]
        out = {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "source": "sch.netlist",
            "nets": nets,
            "net_count": len(nets),
            "single_pin_nets": single,
            "note": ("rebuilt from the netlist because the schematic's "
                     "own net reads return an empty list"),
        }
        out.update(_schematic_scope())
        return out

    @mcp.tool()
    async def easyeda_get_net_length(net: str = "") -> dict[str, Any]:
        """Routed length of one net, as the editor measures it.

        Read from the editor rather than computed here: a length this
        project calculated could disagree with what the user sees, and
        two numbers for one net is worse than one.

        A reply carrying no length is a FAILURE here, not a success
        with a missing field. Measured on a schematic tab, where net
        reads answer from either document: the editor returned the net
        name and nothing else, and passing that through as ``ok`` left
        a caller reading ``length`` as absent. Absent is one careless
        line away from being treated as zero, and zero length is the
        definition of an unrouted net.

        Args:
            net: exact net name. Required; an empty name is refused
                rather than defaulting to some net.
        """
        if not str(net).strip():
            return {"ok": False, "reason": "net is required"}
        reply = _call("pcb.net_length", {"net": net})
        if not reply.get("ok"):
            return reply
        value = reply.get("length")
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return {
                "ok": False,
                "reason": (
                    f"the editor returned no length for {net!r}. That is "
                    f"not a length of zero: it means the net was not "
                    f"measured. A schematic tab answers net reads without "
                    f"a board to measure, so open the PCB"),
                "net": net,
                "command": "pcb.net_length",
            }
        return reply

    @mcp.tool()
    async def easyeda_get_net_classes() -> dict[str, Any]:
        """Net classes defined on the current PCB."""
        return _call("pcb.net_classes")

    @mcp.tool()
    async def easyeda_get_differential_pairs() -> dict[str, Any]:
        """Differential pairs the editor knows about.

        The editor's own list, not this project's naming-based
        inference, so it reflects what the router will actually treat
        as a pair.
        """
        return _call("pcb.differential_pairs")

    @mcp.tool()
    async def easyeda_get_layers() -> dict[str, Any]:
        """Layers on the current PCB."""
        return _call("pcb.layers")

    @mcp.tool()
    async def easyeda_get_netlist() -> dict[str, Any]:
        """The schematic netlist, parsed.

        The editor returns this as a JSON STRING, measured on a live
        schematic, not as an object. Handing that through unchanged
        meant every caller received one long string where it expected a
        mapping: no iteration, no lookup, and no error either, because
        a string is perfectly valid JSON to whatever received it.

        The parsed shape, measured: keyed by a component's uniqueId,
        each entry carrying ``props`` (Designator, Device, Footprint,
        Datasheet and the rest) and ``pins`` as pin number to net name.

        ``netlist_raw`` keeps the original string, since the export
        tools deal in file content and a caller writing it out should
        not have to re-serialise what the editor already formatted.
        """
        reply = _call("sch.netlist", timeout=60.0)
        if not reply.get("ok"):
            return reply

        raw = reply.get("netlist")
        if not isinstance(raw, str):
            # Already an object, or absent. Either way there is nothing
            # to parse and the reply passes through as it arrived.
            return reply

        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError) as exc:
            return dict(reply, ok=False, reason=(
                f"the netlist did not parse as JSON: {exc}"),
                netlist_raw=raw)

        out = dict(reply)
        out["netlist"] = parsed
        out["netlist_raw"] = raw
        if isinstance(parsed, dict):
            out["part_count"] = len(parsed)
        return out

    @mcp.tool()
    async def easyeda_get_vias() -> dict[str, Any]:
        """Vias on the current PCB."""
        return _call("pcb.vias")

    @mcp.tool()
    async def easyeda_get_lines() -> dict[str, Any]:
        """Line primitives (tracks and graphics) on the current PCB."""
        return _call("pcb.lines")

    @mcp.tool()
    async def easyeda_get_primitives_in_region(
        x1: float = 0.0, y1: float = 0.0,
        x2: float = 0.0, y2: float = 0.0,
    ) -> dict[str, Any]:
        """Everything inside a rectangle on the current PCB.

        The way to inspect one area without pulling the whole board
        across the link. A zero-area rectangle is refused rather than
        returning an empty list, because "nothing is there" and "you
        asked about nothing" are different answers.

        Args:
            x1, y1: one corner.
            x2, y2: the opposite corner.
        """
        if x1 == x2 or y1 == y2:
            return {"ok": False, "reason": (
                "the region has zero width or height; an empty result "
                "would be indistinguishable from an empty area")}
        return _call("pcb.primitives_in_region",
                     {"x1": x1, "y1": y1, "x2": x2, "y2": y2})

    @mcp.tool()
    async def easyeda_get_arcs() -> dict[str, Any]:
        """Arc primitives on the current PCB."""
        return _call("pcb.arcs")

    @mcp.tool()
    async def easyeda_get_regions() -> dict[str, Any]:
        """Filled regions (copper pours) on the current PCB."""
        return _call("pcb.regions")

    @mcp.tool()
    async def easyeda_get_attributes() -> dict[str, Any]:
        """Text attributes on the current PCB.

        Designators, values and free text. What silkscreen audits read,
        and where placeholder values hide.
        """
        return _call("pcb.attributes")

    @mcp.tool()
    async def easyeda_get_dimensions() -> dict[str, Any]:
        """Dimension objects on the current PCB.

        What a fabricator reads off the drawing, so a board whose
        dimensions disagree with its outline is worth catching here.
        """
        return _call("pcb.dimensions")

    @mcp.tool()
    async def easyeda_get_paths() -> dict[str, Any]:
        """Where the editor keeps documents, projects and libraries.

        Read from the editor rather than inferred. The extension runs
        sandboxed and the server has no way to know these, so a guessed
        path is how an export ends up somewhere nobody looks.
        """
        return _call("sys.paths")

    @mcp.tool()
    async def easyeda_get_strings() -> dict[str, Any]:
        """Text primitives on the current PCB.

        Silkscreen and copper text: designators, values, legends. What a
        mirrored-text or off-board-text audit reads.
        """
        return _call("pcb.strings")

    @mcp.tool()
    async def easyeda_get_pours() -> dict[str, Any]:
        """Copper pour outlines on the current PCB.

        The shape the user drew, not the copper it produced. Compare
        with ``easyeda_get_poured``: an outline with no poured copper is
        a pour that was never executed, which looks fine on screen and
        ships as a missing plane.
        """
        return _call("pcb.pours")

    @mcp.tool()
    async def easyeda_get_poured() -> dict[str, Any]:
        """Copper actually filled in by pouring."""
        return _call("pcb.poured")

    @mcp.tool()
    async def easyeda_get_fills() -> dict[str, Any]:
        """Solid fill primitives on the current PCB."""
        return _call("pcb.fills")

    @mcp.tool()
    async def easyeda_get_images() -> dict[str, Any]:
        """Images placed on the current PCB.

        Worth checking before release: a linked rather than embedded
        image renders as a blank on any machine without the source file,
        which the Altium side audits for too.
        """
        return _call("pcb.images")

    @mcp.tool()
    async def easyeda_get_bounding_box(primitive_ids: str = "") -> dict[str, Any]:
        """Bounding box enclosing the named primitives.

        Args:
            primitive_ids: comma-separated ids from any query result.
        """
        ids = [i.strip() for i in str(primitive_ids).split(",") if i.strip()]
        if not ids:
            return {"ok": False, "reason": (
                "primitive_ids is required, comma separated, from a query "
                "result")}
        return _call("pcb.bbox", {"primitive_ids": ids})

    @mcp.tool()
    async def easyeda_get_selection() -> dict[str, Any]:
        """What the user currently has selected in the editor.

        The bridge between a human pointing at something and a tool
        acting on it, without either having to name coordinates.
        """
        return _call("pcb.selection")

    @mcp.tool()
    async def easyeda_get_assembly_variants() -> dict[str, Any]:
        """Assembly variant configurations.

        Which parts are fitted in which build. The same question the
        Altium variant tools answer, and the reason a BOM alone is not
        enough to order a board.

        KNOWN NOT TO ANSWER. Measured twice against a live schematic
        holding 111 parts: the editor accepts the call and never
        returns. It is not a missing class and not an empty project,
        because the same document answers ``sch.components`` and
        ``sch.netlist``. The refusal arrives after a short budget rather
        than the full timeout, and it is a refusal, NOT an empty variant
        list: nothing was read, so nothing can be concluded about which
        parts are fitted.
        """
        return _call("sch.assembly_variants")

    @mcp.tool()
    async def easyeda_get_length_match_groups() -> dict[str, Any]:
        """Equal-length net groups defined on the current PCB."""
        return _call("pcb.length_match_groups")

    @mcp.tool()
    async def easyeda_get_net_rules() -> dict[str, Any]:
        """Per-net rule values in force on the current PCB.

        The widths and clearances the editor will actually enforce, as
        opposed to what a calculator here suggests.
        """
        return _call("pcb.net_rules")

    @mcp.tool()
    async def easyeda_get_rule_configurations() -> dict[str, Any]:
        """Rule configurations on the current PCB, and which is active.

        A board can hold several rule sets and route against one. Which
        one is current decides what DRC means, so a violation count is
        only meaningful alongside it.
        """
        return _call("pcb.rule_configurations")

    @mcp.tool()
    async def easyeda_get_embedded_objects() -> dict[str, Any]:
        """Binary embedded objects on the current PCB.

        Not the same as ``easyeda_get_images``, despite the name.
        EasyEDA keeps colour-silkscreen artwork as embedded binary
        objects whose payload is data rather than geometry, and they
        are a fabrication question of their own: a fabricator who
        cannot process them prints nothing where the artwork was.
        """
        return _call("pcb.embedded_objects")

    @mcp.tool()
    async def easyeda_get_net_lengths() -> dict[str, Any]:
        """Routed copper length of every net, in one call.

        The per-net tool asked net by net would cost a round trip each,
        so the loop runs inside the editor.

        A net the editor cannot measure comes back as ``null`` rather
        than zero, because zero means "carries no copper" and that is a
        finding, not a missing measurement.

        An EMPTY list is called out rather than returned as a count of
        zero. Net data is reachable from either document, so asking
        from a schematic tab answers with no entries instead of
        refusing, and "0 nets measured" reads as "no net carries any
        copper" when it means the board was never consulted.
        """
        reply = _call("pcb.net_lengths", timeout=180.0)
        if not reply.get("ok"):
            return reply
        entries = reply.get("lengths")
        if not entries:
            reply["measured"] = 0
            reply["note"] = (
                "no nets were measured, which is not the same as no net "
                "carrying copper. Net reads answer from either document, "
                "so a schematic tab returns an empty list rather than "
                "refusing. Open the PCB to measure it")
        else:
            reply["measured"] = len(entries)
        return reply

    @mcp.tool()
    async def easyeda_get_unrouted_nets() -> dict[str, Any]:
        """Nets with no routed copper at all.

        WHAT THIS CATCHES, precisely: a net that carries zero routed
        length. That is the common case worth finding before ordering,
        a connection nobody drew.

        WHAT IT DOES NOT CATCH: a net that is PARTLY routed. EasyEDA
        reports a length per net and no ratline list, so a net with one
        segment drawn and one pin still floating measures non-zero and
        reads as routed here. Run the editor's own DRC for that; this is
        a cheap first pass, not a replacement for it.

        A net whose length could not be measured is listed separately
        rather than counted as unrouted, since "no answer" and "no
        copper" are different and only one of them is a defect.
        """
        lengths = _call("pcb.net_lengths", timeout=180.0)
        if not lengths.get("ok"):
            return lengths

        unrouted, unmeasured, routed = [], [], 0
        for entry in lengths.get("lengths") or []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("net") or "")
            if not name:
                continue
            value = entry.get("length")
            if not isinstance(value, (int, float)):
                unmeasured.append(name)
            elif value <= 0:
                unrouted.append(name)
            else:
                routed += 1

        examined = len(unrouted) + len(unmeasured) + routed
        if examined == 0:
            # Zero nets measured is not zero nets unrouted, and the two
            # read identically in a summary: "unrouted_count: 0" on an
            # empty read says the board is fully routed. Measured on a
            # schematic tab, where pcb.net_lengths answers with an empty
            # list rather than refusing, because net data is reachable
            # from either document and there is simply no board.
            return {
                "ok": False,
                "reason": (
                    "no nets were measured, so nothing was checked. That "
                    "is not the same as a board with nothing unrouted. "
                    "pcb.net_lengths returned no entries, which on a "
                    "schematic tab means there is no board to measure"),
                "examined": 0,
            }

        return {
            "ok": True,
            "verified_live": lengths.get("verified_live"),
            "unrouted_count": len(unrouted),
            "unrouted": sorted(unrouted),
            "unmeasured": sorted(unmeasured),
            "routed_count": routed,
            "examined": examined,
            "note": ("finds nets with NO copper; a partly routed net "
                     "measures non-zero and is not listed"),
        }

    @mcp.tool()
    async def easyeda_get_bounding_boxes(
        primitive_ids: str = "",
    ) -> dict[str, Any]:
        """One bounding box per primitive, in a single call.

        Different from ``easyeda_get_bounding_box``, which returns ONE
        box enclosing everything it is given. That is the right answer
        for "how big is this group" and the wrong one for "where is each
        of these", and getting each separately used to cost a round trip
        apiece.

        A box that cannot be measured comes back as null rather than
        stopping the batch: this is a read, and the answers already
        gathered are worth keeping.

        Args:
            primitive_ids: comma separated, from any query result.
        """
        ids = [i.strip() for i in str(primitive_ids).split(",") if i.strip()]
        if not ids:
            return {"ok": False, "reason": (
                "primitive_ids is required, comma separated, from a query "
                "result")}
        return _call("pcb.bboxes", {"primitive_ids": ids}, timeout=300.0)

    @mcp.tool()
    async def easyeda_get_board_statistics() -> dict[str, Any]:
        """Counts and extents for the whole board, in one call.

        What a review opens with and what a fab quote needs: how many
        components, nets, pads, vias and track segments, how much copper
        is routed, how many layers, and how big the board is.

        Five reads bundled into one round trip. The board extent comes
        out of the same track list rather than a sixth read, since the
        outline on this backend is just lines on a particular layer.

        A section whose read fails is reported as UNAVAILABLE with the
        reason, never as zero. "No vias on this board" and "the via list
        could not be read" are different statements, and quoting a fab
        from the second one mistaken for the first is how a board comes
        back missing its drills.

        Track length is the sum of the segments the editor reports and
        is only as good as those coordinates. Segments whose endpoints
        cannot be read are counted separately rather than treated as
        zero length.
        """
        sections: dict[str, Any] = {}
        unavailable: dict[str, str] = {}

        def _read(name: str, command: str, key: str, timeout: float = 60.0):
            reply = _call(command, timeout=timeout)
            if not reply.get("ok"):
                unavailable[name] = str(
                    reply.get("reason") or "the editor did not answer")
                return None
            value = reply.get(key)
            return value if isinstance(value, list) else []

        components = _read("components", "pcb.components", "components")
        if components is not None:
            sections["component_count"] = len(components)

        nets = _read("nets", "pcb.nets", "nets")
        if nets is not None:
            sections["net_count"] = len(nets)

        pads = _read("pads", "pcb.pads", "pads", timeout=120.0)
        if pads is not None:
            netted = 0
            for pad in pads:
                if isinstance(pad, dict) and str(
                        pad.get("net") or "").strip():
                    netted += 1
            sections["pad_count"] = len(pads)
            sections["pads_on_a_net"] = netted

        vias = _read("vias", "pcb.vias", "vias")
        if vias is not None:
            sections["via_count"] = len(vias)

        layers = _read("layers", "pcb.layers", "layers")
        if layers is not None:
            sections["layer_count"] = len(layers)

        lines = _read("lines", "pcb.lines", "lines", timeout=120.0)
        if lines is not None:
            per_layer: dict[str, dict[str, float]] = {}
            widths: list[float] = []
            unmeasured = 0
            for line in lines:
                if not isinstance(line, dict):
                    continue
                layer = str(line.get("layer") or "unknown")
                entry = per_layer.setdefault(
                    layer, {"segments": 0, "length": 0.0})
                entry["segments"] += 1
                width = line.get("lineWidth", line.get("width"))
                if isinstance(width, (int, float)):
                    widths.append(float(width))
                try:
                    # startX/endX, the spelling get_board_outline
                    # already reads this same list with. x1/y1 is the
                    # obvious guess and is wrong here: it would mark
                    # every segment unmeasured and report a board with
                    # no routing on it.
                    dx = float(line["endX"]) - float(line["startX"])
                    dy = float(line["endY"]) - float(line["startY"])
                except (KeyError, TypeError, ValueError):
                    # Endpoints unreadable. Adding nothing would report
                    # this segment as zero length, which understates the
                    # copper on the board.
                    unmeasured += 1
                    continue
                entry["length"] += (dx * dx + dy * dy) ** 0.5

            sections["track_segment_count"] = len(lines)
            sections["tracks_by_layer"] = {
                layer: {"segments": int(v["segments"]),
                        "length_mils": round(v["length"], 3)}
                for layer, v in sorted(per_layer.items())}
            sections["routed_length_mils"] = round(
                sum(v["length"] for v in per_layer.values()), 3)
            sections["segments_without_readable_endpoints"] = unmeasured
            sections["narrowest_track_mils"] = min(widths) if widths else None
            sections["widest_track_mils"] = max(widths) if widths else None

        # Derived from the line list already read, plus the arcs.
        #
        # Lines alone are not enough: a rounded or routed board can draw
        # its entire outline as arcs with no straight segments, and the
        # extent then reads as absent on a board that plainly has one.
        # The arcs are a second read because the line list does not
        # contain them.
        if lines is None:
            unavailable["board_extent"] = unavailable.get(
                "lines", "the line list could not be read")
        else:
            outline_arcs = []
            arcs_reply = _call("pcb.arcs", timeout=60.0)
            if arcs_reply.get("ok"):
                outline_arcs = [a for a in (arcs_reply.get("arcs") or [])
                                if isinstance(a, dict)]
            xs: list[float] = []
            ys: list[float] = []
            for line in list(lines) + outline_arcs:
                if not isinstance(line, dict):
                    continue
                if str(line.get("layer", "")).upper().replace(
                        " ", "_") not in ("BOARD_OUTLINE", "11"):
                    continue
                for key in ("startX", "endX"):
                    value = line.get(key)
                    if isinstance(value, (int, float)):
                        xs.append(float(value))
                for key in ("startY", "endY"):
                    value = line.get(key)
                    if isinstance(value, (int, float)):
                        ys.append(float(value))
            if xs and ys:
                sections["board_extent"] = {
                    "min_x": min(xs), "min_y": min(ys),
                    "max_x": max(xs), "max_y": max(ys),
                    "width": max(xs) - min(xs),
                    "height": max(ys) - min(ys),
                }
            else:
                # Not a failure: a board with nothing on its outline
                # layer has no outline yet.
                unavailable["board_extent"] = (
                    "nothing is drawn on the board outline layer")

        # Reporting ok:True with an EMPTY sections dict is the same
        # failure the review aggregator had: with no editor connected
        # every section lands in `unavailable`, and a caller reading
        # the envelope alone is told the call succeeded. It did not
        # measure anything. Partial data is still a success, because
        # some sections legitimately have nothing to report; no data at
        # all is not.
        out = {
            "ok": bool(sections),
            "sections": sections,
            "unavailable": unavailable,
            "complete": not unavailable,
            "note": ("a section that could not be read is listed under "
                     "unavailable rather than reported as zero"),
        }
        if not sections:
            out["reason"] = (
                "not one section could be read, so this is not an empty "
                "board: nothing was measured. See 'unavailable' for why.")
        return out

    @mcp.tool()
    async def easyeda_get_measured_shapes(
        command: str = "",
    ) -> dict[str, Any]:
        """What live sessions have established about the editor's replies.

        The published API reference lists methods and not the shape of
        what they return, so this project measures shapes against a real
        editor and records them. This tool reads that record back:
        which commands have round-tripped, the field names their replies
        carried, and a truncated example value where one was sampled.

        Consult this BEFORE writing anything against a reply field. A
        guessed field name does not fail loudly; it reads nothing and
        reports a clean empty, which is the most expensive failure shape
        this backend has produced.

        Offline: reads the record, never the editor. Empty results mean
        no session has measured that yet, which is the honest answer.

        Args:
            command: one command name for its full detail, or empty for
                the overview of everything measured.
        """
        from eda_agent.bridge.easyeda_verified import load_verified

        record = load_verified()
        commands = record.get("commands") or {}
        shapes = record.get("shapes") or {}
        samples = record.get("samples") or {}

        wanted = str(command or "").strip()
        if wanted:
            return {
                "ok": True,
                "command": wanted,
                "verified_live": bool(commands.get(wanted)),
                "shape": shapes.get(wanted, ""),
                "sample": samples.get(wanted, ""),
                "recorded_at": record.get("recorded_at"),
                "editor": record.get("editor"),
            }

        return {
            "ok": True,
            "recorded_at": record.get("recorded_at"),
            "editor": record.get("editor"),
            "verified_count": sum(1 for v in commands.values() if v),
            "command_count": len(commands),
            "verified": sorted(k for k, v in commands.items() if v),
            "unverified": sorted(k for k, v in commands.items() if not v),
            "shapes": dict(sorted(shapes.items())),
        }

    return {k: v for k, v in locals().items() if callable(v)}
