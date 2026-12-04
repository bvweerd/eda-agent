# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""PCB design rules, DRC, rooms, net classes and xSignals.

Part of the pcb tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any

from ...bridge import get_bridge
from ..library import _mils
from . import (
    _TESTPOINT_SETTINGS,
    MATCH_MODES,
    RELIEF_ANGLES,
    _rule_edit,
    _scope_refusal,
    clearance_table_spec,
    create_rule_params,
)


def register(mcp):
    """Register these 22 pcb tools."""

    @mcp.tool()
    async def pcb_get_net_classes(members: bool = True) -> dict[str, Any]:
        """Get all net classes on the active PCB, with the nets in each.

        Members are found by asking each class about every net, so on a
        big board ``members=False`` is quicker when only names are needed.

        Args:
            members: Read each class's nets (default). False returns the
                class names only.

        Returns:
            Dictionary with "net_classes" (each with name, super_class and,
            when members are read, "nets", "member_count" and
            "probe_errors"), "count" (built-in superclasses included),
            "user_class_count" (without them) and "members_read". A class with
            probe_errors above 0 may have more nets than listed.
        """
        bridge = get_bridge()
        params = {} if members else {"members": False}
        reply = await bridge.send_command_async("pcb.get_net_classes", params, timeout=90.0)
        # Altium's built-in superclasses (All Nets) count in ``count``;
        # the classes someone made are counted apart.
        if isinstance(reply, dict) and isinstance(reply.get("net_classes"), list):
            reply["user_class_count"] = sum(
                1 for c in reply["net_classes"] if isinstance(c, dict) and not c.get("super_class")
            )
        return reply

    @mcp.tool()
    async def pcb_create_net_class(
        name: str,
        nets: str | list[str],
    ) -> dict[str, Any]:
        """Create a net class (or add nets to an existing one) on the active PCB.

        Args:
            name: Name for the net class (e.g., "PowerNets", "HighSpeed")
            nets: Net names to add, as a list or comma-separated
                  (e.g., "VCC,GND,3V3")

        Returns:
            Dictionary with class_name, class_created (bool), nets_added count
        """
        if isinstance(nets, (list, tuple)):
            nets = ",".join(str(n).strip() for n in nets)
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.create_net_class",
            {"name": name, "nets": nets},
        )
        return result

    @mcp.tool()
    async def pcb_find_dominant_rule(
        object1: str,
        object2: str = "",
        rule_name: str = "",
        rule_kind: int | None = None,
    ) -> dict[str, Any]:
        """Which rule Altium itself applies to an object, or a pair of objects.

        Altium's own resolution (scopes and priorities), the rule DRC and
        the router use, not a reading of the scope text. Use it to check a
        rule really reaches the copper it was written for.

        Args:
            object1: "U1" a part, "U1.3" pad 3 of U1, or "net:GND" a net.
            object2: A second object, for a rule between two objects
                (clearance, for example). Empty for a one-object rule.
            rule_name: Any rule of the kind wanted (pcb_get_design_rules
                lists them); its kind is used. Or give rule_kind.
            rule_kind: The rule kind number, as pcb_get_design_rules
                reports it.

        Returns:
            ``found`` and ``rule`` (``name``, ``kind``, ``priority``,
            ``enabled``, ``scope1``, ``scope2``, ``descriptor``).
        """
        if not object1.strip():
            return {"ok": False, "reason": "object1 is required"}
        if not rule_name.strip() and rule_kind is None:
            return {"ok": False, "reason": "give rule_name or rule_kind"}
        params: dict[str, Any] = {"object1": object1.strip()}
        if object2.strip():
            params["object2"] = object2.strip()
        if rule_name.strip():
            params["rule_name"] = rule_name.strip()
        elif rule_kind is not None:
            params["rule_kind"] = str(int(rule_kind))
        return await get_bridge().send_command_async("pcb.find_dominant_rule", params)

    @mcp.tool()
    async def pcb_measure_clearance(object1: str, object2: str) -> dict[str, Any]:
        """How far apart two board objects are, and whether that breaks a rule.

        The edge-to-edge distance Altium measures between the two
        (PrimPrimDistance), the clearance rule Altium itself applies to the
        pair (its own scope and priority resolution) and Altium's own check
        of that rule against the pair (ActualCheck): the same resolution and
        the same check the online DRC makes, for one pair, without a DRC run.

        Args:
            object1: "U1.3" pad 3 of U1, or "<type>:<filter>" for a free
                primitive in the generic filter grammar, e.g.
                "track:Layer=TopLayer|X1=100|Y1=200|X2=300|Y2=200" or
                "via:Net=GND|X=1200|Y=800". The filter must match exactly
                one object. Net=, Component=, X1/Y1 or BoundsLeft/
                BoundsBottom find it at once; X=/Y= alone check every
                object of the type (seconds on a busy board). A whole component ("U1") or a net ("net:GND") is
                refused: a distance needs one primitive.
            object2: The second object, in the same forms.

        Returns:
            ``distance_mils``, ``distance_mm``, ``touching`` (distance 0),
            ``rule`` (``name``, ``kind``, ``priority``, ``enabled``,
            ``scope1``, ``scope2``, ``descriptor``; null when no clearance
            rule applies), ``gap_mm`` (the rule's gap, null when unknown)
            and ``violation`` (false when no rule applies). With no rule,
            ``scoped_rule`` is the clearance rule whose two scopes take the
            pair anyway, with ``scoped_gap_mm``, ``net_scope_matches`` (false
            when its net scope leaves the pair out, as for two objects with
            no net on a different-nets rule) and ``below_scoped_gap``.
        """
        if not object1.strip() or not object2.strip():
            return {"ok": False, "reason": "object1 and object2 are required"}
        params: dict[str, Any] = {"object1": object1.strip(), "object2": object2.strip()}
        return await get_bridge().send_command_async("pcb.measure_clearance", params)

    @mcp.tool()
    async def pcb_check_rule_scope(
        rule_name: str,
        object1: str,
        object2: str = "",
    ) -> dict[str, Any]:
        """Whether a rule's scopes take in an object, or a pair of objects.

        Altium's own test of the rule's scope queries against the real
        objects, before priorities: the check that a rule written as
        InNet('VBUS') really matches the VBUS pads.

        Args:
            rule_name: The rule.
            object1: "U1", "U1.3" or "net:GND".
            object2: A second object, for a two-scope rule.

        Returns:
            ``scope1_includes_object1``, ``scope2_includes_object2``,
            ``applies`` (Altium's unary or binary scope check), ``unary``
            and the rule's summary.
        """
        if not rule_name.strip() or not object1.strip():
            return {"ok": False, "reason": "rule_name and object1 are required"}
        params: dict[str, Any] = {"rule_name": rule_name.strip(), "object1": object1.strip()}
        if object2.strip():
            params["object2"] = object2.strip()
        return await get_bridge().send_command_async("pcb.rule_scope_check", params)

    @mcp.tool()
    async def pcb_get_xsignals() -> dict[str, Any]:
        """List the board's xSignals with their lengths.

        An xSignal is a signal path from pin to pin that may run through
        series parts (a resistor or an AC-coupling capacitor), so a bus
        can be length-matched across them.

        Returns:
            ``count`` and ``xsignals``: ``name``, ``length_mils``,
            ``routed_length_mils``, ``unrouted_length_mils``,
            ``node_count`` and ``items`` (the pins and parts it runs
            through, as Altium names them).
        """
        return await get_bridge().send_command_async("pcb.get_xsignals", {})

    @mcp.tool()
    async def pcb_create_xsignals(
        pins: list[str],
        class_name: str = "",
    ) -> dict[str, Any]:
        """Create xSignals between pins, through any series parts.

        Altium works out the paths between the pins given, the same as
        its Create xSignals command, and can put the new xSignals in an
        xSignal class for length-matching rules.

        Args:
            pins: At least two pins as "U1.3" (designator.pad).
            class_name: Optional xSignal class to put them in.

        Returns:
            ``count_before``, ``count_after``, ``created`` (the new
            xSignals, as pcb_get_xsignals lists them),
            ``class_assigned`` (every new xSignal read back as a member of
            the class) and ``not_in_class`` (the ones that were not).
        """
        items = [p.strip() for p in (pins or []) if p and p.strip()]
        if len(items) < 2:
            return {"ok": False, "reason": "give at least two pins"}
        bad = [p for p in items if "." not in p.strip(".") or "\t" in p]
        if bad:
            return {"ok": False, "reason": f"pins are 'U1.3': {', '.join(bad)}"}
        params: dict[str, Any] = {"pins": "\t".join(items)}
        if class_name.strip():
            params["class_name"] = class_name.strip()
        return await get_bridge().send_command_async("pcb.create_xsignals", params, timeout=120.0)

    @mcp.tool()
    async def pcb_delete_xsignals(
        names: list[str] | None = None,
        all: bool = False,
    ) -> dict[str, Any]:
        """Delete xSignals by name, or all of them.

        Args:
            names: xSignal names, as pcb_get_xsignals lists them (any case).
            all: Delete every xSignal on the board.

        Returns:
            ``count_before``, ``count_after`` and ``deleted`` (names).
        """
        items = [n.strip() for n in (names or []) if n and n.strip()]
        if all and items:
            return {"ok": False, "reason": "give names or all, not both"}
        if not all and not items:
            return {"ok": False, "reason": "give names, or all=True"}
        if any("\t" in n for n in items):
            return {"ok": False, "reason": "a name cannot hold a tab"}
        params: dict[str, Any] = {"all": "true"} if all else {"names": "\t".join(items)}
        return await get_bridge().send_command_async("pcb.delete_xsignals", params, timeout=120.0)

    @mcp.tool()
    async def pcb_get_design_rules() -> dict[str, Any]:
        """Get all design rules from the active PCB.

        Every rule kind. ``rule_kind`` is a raw enum ordinal that differs
        between builds; read ``descriptor``, which names the kind and its
        values. Clearance-family rules also carry ``gap_mm``; trust it
        over the descriptor for Board Outline Clearance, whose descriptor
        always says ``Gap=0mil``. That rule's per-object table cannot be
        read. ``from_schematic``
        is true for a rule defined by a directive or parameter on the
        schematic: the next update from the schematic rewrites it, so
        change it there.

        Returns:
            Dictionary with "rules" array (each with name, rule_kind,
            enabled, priority, scope_1, scope_2, comment, descriptor,
            from_schematic, and
            gap_mm for clearance, component, hole-to-hole and board
            outline clearance rules) and "count".
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_design_rules", {})
        return result

    @mcp.tool()
    async def pcb_drc_rules(action: str = "show", note: str = "") -> dict[str, Any]:
        """The design rules a DRC checks against, and the approved set.

        A DRC passes under whatever rules the board holds, so the rules
        themselves are approved: the approved sheet is kept beside the
        board (<board>.DrcRules.json), and every DRC compares against it
        and names each rule added, removed, loosened, re-scoped or switched
        off since. Rule edits made through the tools are logged beside it
        (<board>.DrcRules.log.jsonl).

        Args:
            action: "show" (the rule sheet, its fingerprint and its
                difference from the approved set), "changes" (only the
                difference and the logged edits), or "approve" (keep the
                current rules as the approved set). Approve only when the
                user has read the sheet and said to approve it; never to
                make a DRC pass.
            note: Kept with an approval: who approved it and why.

        Returns:
            ``board_path``, ``fingerprint``, ``approved`` with
            ``approved_at``, ``changes_since_approval`` (each with
            ``loosened``: true lets more through, null needs review),
            ``logged_changes``, and for show the ``sheet``.
        """
        from ...export import drc_rules

        action = (action or "show").strip().lower()
        if action not in ("show", "changes", "approve"):
            return {"ok": False, "reason": "action is show, changes or approve"}
        got = await get_bridge().send_command_async("pcb.get_design_rules", {})
        if not isinstance(got, dict) or not isinstance(got.get("rules"), list):
            return {"ok": False, "reason": "the board's rules could not be read", "reply": got}
        rules, board = got["rules"], str(got.get("board_path") or "")
        if not board:
            return {"ok": False, "reason": "the board has no file path; save it first"}
        if action == "approve":
            done = drc_rules.write_baseline(board, rules, note=note)
            return {"ok": True, "approved": True, "board_path": board, **done}
        baseline = drc_rules.read_baseline(board)
        out: dict[str, Any] = {
            "ok": True,
            "board_path": board,
            "count": len(rules),
            "fingerprint": drc_rules.fingerprint(rules),
            "approved": baseline is not None,
        }
        if baseline:
            out["approved_at"] = baseline.get("approved_at")
            out["approved_note"] = baseline.get("note", "")
            out["changes_since_approval"] = drc_rules.diff(baseline["rules"], rules)
            out["logged_changes"] = drc_rules.read_log(
                board, since=str(baseline.get("approved_at") or "")
            )
        else:
            out["logged_changes"] = drc_rules.read_log(board)
            out["note"] = (
                "no approved rule set yet: show the sheet to the user, "
                "and approve it once they have"
            )
        if action == "show":
            out["sheet"] = drc_rules.sheet(rules)
        return out

    @mcp.tool()
    async def pcb_set_rules_enabled(
        names: list[str],
        enabled: bool,
        match: str = "name",
    ) -> dict[str, Any]:
        """Bulk-toggle the DRC-enabled flag on design rules by name.

        For example, silence Silk-to-Silk while sweeping Clearance. It
        flips ``DRCEnabled`` (whether DRC checks the rule), not
        ``Enabled``.

        Args:
            names: Rule names to toggle. With ``match="name"`` (default)
                each entry is matched case-insensitively against
                ``Rule.Name``; a trailing ``*`` wildcards the suffix
                (``"Clearance*"``). With ``match="kind"`` each entry is
                a TRuleKind ordinal as a string (look up via
                ``pcb_get_design_rules``).
            enabled: New value for ``DRCEnabled``. True turns the rule
                ON in DRC; False disables it for this run.
            match: ``"name"`` (default) or ``"kind"``.

        Returns:
            Dict with:
              - ``matched``: rules that matched any pattern
              - ``updated``: how many actually changed value
              - ``enabled``: the requested target value (for confirmation)
              - ``items``: per-matched ``{name, kind, prev_enabled, new_enabled}``
        """
        if not names:
            return {"ok": False, "reason": "names list is empty"}
        # The list rides a pipe-separated field, and this tool MUTATES
        # rule state: 'A|B' would arrive as two patterns, and with the
        # trailing-* wildcard a fragment can plausibly match real rules.
        # Refuse rather than strip: stripping produces a different
        # valid pattern.
        bad = [n for n in names if "|" in str(n)]
        if bad:
            return {
                "ok": False,
                "reason": f"rule names {bad} contain '|', which is the "
                "wire-format separator; fragments could match other "
                "rules, so the call is refused",
            }
        params = {
            "names": "|".join(str(n) for n in names),
            "enabled": "true" if enabled else "false",
            "match": match,
        }
        return await _rule_edit("pcb_set_rules_enabled", params, "pcb.set_rules_enabled", params)

    @mcp.tool()
    async def pcb_get_clearance_violations(
        net: str = "",
        offset: int = 0,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Read the violations ALREADY on the board, optionally filtered
        to one net. Does NOT run DRC.

        Reads the violation records the last DRC left; opens no dialog.
        ``violation_count: 0`` means none are STORED, not that the board
        passes: with no DRC run this session it is 0 either way (see
        ``note``). ``pcb_run_drc`` runs a fresh check, with no dialog.

        Each violation has ``x_mils``, ``y_mils``, ``layer`` and
        ``primitive1`` / ``primitive2`` ``{detail, type, net, layer,
        x_mils, y_mils}``.

        Args:
            net: Substring matched against each violation's description
                and name. Empty returns all.
            offset: How many matching violations to skip, for paging.
            limit: How many to return, 200 by default.

        Returns:
            ``violation_count`` (all matches), ``offset``, ``limit``,
            ``returned``, ``has_more`` (page on by ``returned``),
            ``drc_triggered``, ``note``, ``violations``.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"net": net} if net else {}
        if offset:
            params["offset"] = max(0, int(offset))
        if limit != 200:
            params["limit"] = max(1, int(limit))
        return await bridge.send_command_async("pcb.get_clearance_violations", params, timeout=90.0)

    @mcp.tool()
    async def pcb_run_drc(allow_modal: bool = False, detail: str = "full") -> dict[str, Any]:
        """Run Design Rule Check on the active PCB, with no dialog.

        Altium's batch check of the rules ticked for batch checking, and
        the violations it leaves on the board. Nothing opens, the focus
        does not move, and the report goes to the bridge workspace.
        ``drc_confirmed`` is true only if this run wrote its report.

        Args:
            allow_modal: True runs the check through Altium's Design Rule
                Checker DIALOG instead, which blocks the bridge for every
                session until a person presses Run or Cancel. Only for
                someone at the keyboard who wants that dialog's options.
            detail: "full" (default) or "summary": no ``rules.sheet``
                (``sheet_omitted``; read it with pcb_drc_rules) and
                ``report_rules`` only with violations
                (``report_rules_checked`` counts all). Fingerprint,
                changes and verdict stay. For repeated runs.

        Returns:
            ``violation_count`` (all), ``mode`` ("batch" or "dialog"),
            ``drc_triggered``, ``drc_confirmed``, ``report_path`` and
            ``violations`` (first 100): name, description, rule, x_mils,
            y_mils, layer, and ``primitive1`` / ``primitive2`` {detail,
            type, net, layer, x_mils, y_mils} (primitive2 empty for
            single-object rules). ``reason`` when not confirmed.
            From the report Altium wrote: ``report_counts`` (warnings,
            rule_violations, waived_violations, kept apart),
            ``report_rules`` (every rule checked and its count; a rule
            not listed was not checked), ``report_rules_add_up`` and
            ``report_stopped_at_limit`` with ``report_violation_limit``
            (Altium stopped early, so the run is not complete).
            ``rules``: what the check ran under, ``sheet`` (every rule's
            values, scopes, priority, enabled and drc_enabled),
            ``fingerprint``, ``not_checked`` with why, pours set to ignore
            violations, and against the rules the user approved
            (pcb_drc_rules) ``changes_since_approval`` and the logged rule
            changes. ``verdict``: pass, pass_with_waivers,
            pass_under_changed_rules, pass_unapproved_rules, fail,
            incomplete, not_run; ``verdict_reason`` says why. Report the
            verdict, never only the violation count.
        """
        from ...export.drc_rules import DETAILS, enrich_drc

        detail = (detail or "full").strip().lower()
        if detail not in DETAILS:
            return {"ok": False, "reason": "detail is full or summary"}
        bridge = get_bridge()
        if allow_modal:
            return await bridge.send_command_async("pcb.run_drc", {"allow_modal": "true"})
        result = await bridge.send_command_async("pcb.run_drc", {}, timeout=120.0)
        if isinstance(result, dict):
            await enrich_drc(bridge, result, detail=detail)
        return result

    @mcp.tool()
    async def pcb_add_testpoints_for_net_class(
        net_class: str,
        type: str = "smd",
        pad_size_mils: float = 40,
        hole_size_mils: float = 20,
        fab_top: bool = False,
        fab_bottom: bool = False,
        assy_top: bool = True,
        assy_bottom: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """For each net in a netclass with no testpoint yet, place a pad
        with the net and testpoint flags, in a row above the board, to be
        moved into place.

        A net counts as covered when any pad or via on it carries any of
        the four testpoint flags; ``force`` places anyway.

        Args:
            net_class: Netclass name to scan.
            type: ``"smd"`` (top-layer SMD pad, no hole) or
                ``"through_hole"`` (multi-layer pad with drill).
            pad_size_mils: Outer pad size in mils. Default 40.
            hole_size_mils: Drill diameter, only used for through-hole
                testpoints. Default 20.
            fab_top: Set ``IsTestpoint_Top`` (top-side bed-of-nails).
            fab_bottom: Set ``IsTestpoint_Bottom``.
            assy_top: Set ``IsAssyTestpoint_Top`` (top-side assembly
                probe). Default True.
            assy_bottom: Set ``IsAssyTestpoint_Bottom``.
            force: Ignore existing testpoint coverage and always
                place a new pad.

        Returns:
            Dict with ``{net_class, type, placed, skipped_already_covered,
            placed_nets[], skipped_nets[]}``.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.add_testpoints_for_net_class",
            {
                "net_class": net_class,
                "type": type,
                "pad_size_mils": _mils(pad_size_mils),
                "hole_size_mils": _mils(hole_size_mils),
                "fab_top": "true" if fab_top else "false",
                "fab_bottom": "true" if fab_bottom else "false",
                "assy_top": "true" if assy_top else "false",
                "assy_bottom": "true" if assy_bottom else "false",
                "force": "true" if force else "false",
            },
            timeout=60.0,
        )

    @mcp.tool()
    async def pcb_create_design_rule(
        name: str,
        rule_type: str = "clearance",
        value: float = 10,
        max_value: float | None = None,
        favored_value: float | None = None,
        max_uncoupled_length: int | None = None,
        scope: str = "",
        net_scope: str = "different_nets",
        allowed: bool | None = None,
        connect_style: str = "direct",
        match_mode: str | None = None,
    ) -> dict[str, Any]:
        """Create a new design rule on the active PCB.

        Args:
            name: Rule name (e.g., "Min Clearance 6mil"). A name already on
                the board is refused (RULE_EXISTS).
            rule_type: "polygon_connect" / "plane_connect" (no value:
                connect_style decides, e.g. scope "IsVia" with "direct"
                so vias never get thermal reliefs; set relief widths
                and gaps afterwards with pcb_set_rule_properties),
            rule_type: "clearance" (value = gap), "width" (value = min,
                max_value/favored_value optional), "via_size" (value = min
                hole), "differential_pairs" (value = min gap, max_value,
                favored_value, max_uncoupled_length),
                "solder_mask_expansion" / "paste_mask_expansion" (value =
                SIGNED radial expansion; negative with scope "IsVia" tents
                vias), "vias_under_smd" (set ``allowed``, not value),
                "length" (value = min length, max_value = max),
                "signal_impedance" (value = min ohms, max_value = max),
                "flight_time_rising" / "flight_time_falling" (value =
                max flight time in ns). These four read their limits back
                in ``limits``; change them later with
                pcb_set_rule_properties. "matched_lengths" (value =
                tolerance; scope a net / pair / xSignal class)
                reads its settings back in ``settings``.
            value: Primary value, a length in the session's unit
                (length_units) for the length kinds (the MIN for ranged
                kinds).
            max_value: MAX for ranged kinds (default 5x value).
            favored_value: Preferred value (default value).
            max_uncoupled_length: differential_pairs only, the session's
                unit (default 1000 mil).
            scope: Query for Scope1, matching the kind: "InNet('GND')",
                "InNetClass('Power')" or "All" for net rules;
                "InDifferentialPair('USB')" or "IsDifferentialPair" for
                pairs (InNet on a pair rule never matches). Bracket
                comparisons: "IsPad And (HoleSize > 3)"; the unbracketed
                form is refused with ``suggested_scope``.
            net_scope: "different_nets" (default), "any_net" or
                "same_net"; ignored by pair, mask and via-in-pad rules.
            allowed: vias_under_smd only: False forbids via-in-pad.
                Omitted means True, Altium's default.
            match_mode: matched_lengths only: "group" (the pairs,
                xSignals and nets in scope against each other, Altium's
                default) or "within_pair" (the two nets of each pair).

        Returns:
            Dictionary with created rule details.

        Component, hole-to-hole and board-outline clearance rules cannot
        be created; existing ones can be changed with
        pcb_set_rule_properties.
        """
        params = create_rule_params(
            name,
            rule_type,
            value,
            max_value,
            favored_value,
            max_uncoupled_length,
            scope,
            net_scope,
            allowed,
            connect_style,
            match_mode,
        )
        if "name" not in params:
            return params
        return await _rule_edit("pcb_create_design_rule", params, "pcb.create_design_rule", params)

    @mcp.tool()
    async def pcb_delete_design_rule(
        name: str,
    ) -> dict[str, Any]:
        """Delete a design rule by name from the active PCB.

        Args:
            name: Exact name of the design rule to delete

        Returns:
            Dictionary confirming deletion
        """
        return await _rule_edit(
            "pcb_delete_design_rule", {"name": name}, "pcb.delete_design_rule", {"name": name}
        )

    @mcp.tool()
    async def pcb_get_diff_pair_rules() -> dict[str, Any]:
        """Get all differential pair routing rules from PCB design rules.

        The routing rules, not the pairs themselves
        (pcb_get_differential_pairs lists those).

        Returns:
            Dictionary with "diff_pair_rules" array (each with name, enabled,
            scope_1, scope_2, comment, descriptor) and "count"
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_diff_pair_rules", {})
        return result

    @mcp.tool()
    async def pcb_get_room_rules() -> dict[str, Any]:
        """Get all room-like rules (confinement constraint design rules).

        The confinement rules, not room objects. Bounds in mils.

        Returns:
            Dictionary with "room_rules" array (each with name, enabled, kind,
            scope_1, comment, x1, y1, x2, y2) and "count"
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_room_rules", {})
        return result

    @mcp.tool()
    async def pcb_create_room(
        name: str,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        components: str = "",
    ) -> dict[str, Any]:
        """Create a room for component grouping on the active PCB.

        Creates a confinement constraint rule that defines a rectangular
        region. Components can be assigned via scope expression.

        Args:
            name: Room name (e.g., "Power Section", "USB Block")
            x1: First corner X in mils
            y1: First corner Y in mils
            x2: Second corner X in mils
            y2: Second corner Y in mils
            components: Comma-separated component designators to confine
                (e.g., "U1,U2,R1,R2"). Optional; empty = applies to all.

        Returns:
            Dictionary with created status, name, coordinates, and scope
        """
        params: dict[str, Any] = {
            "name": name,
            "x1": str(x1),
            "y1": str(y1),
            "x2": str(x2),
            "y2": str(y2),
        }
        if components:
            params["components"] = components
        result = await _rule_edit("pcb_create_room", params, "pcb.create_room", params)
        return result

    @mcp.tool()
    async def pcb_create_diff_pair(
        positive_net: str,
        negative_net: str,
        name: str = "",
    ) -> dict[str, Any]:
        """Create a differential pair object from two existing nets.

        Both nets must exist on the board.

        A PAIR MADE ONLY ON THE BOARD IS REMOVED BY THE NEXT SCHEMATIC
        SYNC. To keep it, define it in the schematic too: net names ending
        _P/_N with a DifferentialPair directive (sch_add_directive).

        Args:
            positive_net: Positive-side net name (e.g. "USB_DP")
            negative_net: Negative-side net name (e.g. "USB_DM")
            name: Optional diff-pair name (defaults to "<pos>_<neg>")

        Returns:
            Dictionary confirming creation with name, positive_net, negative_net
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.create_diff_pair",
            {
                "positive_net": positive_net,
                "negative_net": negative_net,
                "name": name,
            },
        )
        if isinstance(result, dict) and result.get("success", True) is not False:
            result.setdefault(
                "note",
                (
                    "board-only: the next schematic sync removes this pair unless "
                    "the schematic defines it too (DifferentialPair directive on "
                    "_P/_N nets)"
                ),
            )
        return result

    @mcp.tool()
    async def pcb_get_rule_properties(name: str) -> dict[str, Any]:
        """Read a named PCB design rule: name, rule_kind, enabled,
        priority, and a ``descriptor`` string holding the constraint
        values as Altium words them, e.g.
        ``"Clearance Constraint (Gap=0.127mm) (All),(All)"``. Parse it
        for numbers.

        To CHANGE a constraint use ``pcb_set_rule_properties``;
        ``obj_modify`` reports a match and changes nothing.

        A clearance-family rule also returns ``gap_mm`` from the rule
        itself; for Board Outline Clearance the descriptor says
        ``Gap=0mil`` whatever the rule holds, so read ``gap_mm``.

        Args:
            name: Design rule name (e.g., "Clearance", "Width", "RoutingVias").

        Returns:
            Dict with name, rule_kind, enabled, priority, descriptor,
            scope_1, scope_2 and comment; gap_mm for a clearance-family
            rule; ``object_clearances`` (mils by pair of object kinds,
            such as ``"Track-SMDPad"``) for a Clearance rule; and
            ``clearance_to_exposed_copper`` for a Silk To Solder Mask
            Clearance rule.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.get_rule_properties", {"name": name})

    @mcp.tool()
    async def pcb_set_rule_properties(
        name: str,
        enabled: bool | None = None,
        scope1: str | None = None,
        scope2: str | None = None,
        comment: str | None = None,
        priority: int | None = None,
        gap_mils: int | None = None,
        gap_mm: float | None = None,
        min_width_mils: float | None = None,
        max_width_mils: float | None = None,
        favored_width_mils: float | None = None,
        min_width_mm: float | None = None,
        max_width_mm: float | None = None,
        favored_width_mm: float | None = None,
        connect_style: str | None = None,
        relief_width_mils: float | None = None,
        relief_width_mm: float | None = None,
        air_gap_mils: float | None = None,
        air_gap_mm: float | None = None,
        entries: int | None = None,
        relief_angle: int | None = None,
        relief_expansion_mils: float | None = None,
        dp_min_gap_mils: float | None = None,
        dp_max_gap_mils: float | None = None,
        dp_preferred_gap_mils: float | None = None,
        dp_min_gap_mm: float | None = None,
        dp_max_gap_mm: float | None = None,
        dp_max_uncoupled_length_mils: float | None = None,
        dp_preferred_gap_mm: float | None = None,
        dp_impedance_driven: bool | None = None,
        dp_min_impedance: float | None = None,
        dp_max_impedance: float | None = None,
        dp_preferred_impedance: float | None = None,
        height_min_mils: float | None = None,
        height_max_mils: float | None = None,
        height_preferred_mils: float | None = None,
        vertical_gap_mils: float | None = None,
        show_distances: bool | None = None,
        collision_check_mode: int | None = None,
        corner_min_setback_mils: float | None = None,
        corner_max_setback_mils: float | None = None,
        antenna_tolerance_mils: float | None = None,
        object_clearances_mils: dict[str, float] | None = None,
        clearance_to_exposed_copper: bool | None = None,
        fanout_style: int | None = None,
        fanout_direction: int | None = None,
        bga_fanout_direction: int | None = None,
        bga_via_mode: int | None = None,
        fanout_via_grid_mils: float | None = None,
        width_impedance_driven: bool | None = None,
        width_min_impedance: float | None = None,
        width_max_impedance: float | None = None,
        width_preferred_impedance: float | None = None,
        check_connected_copper: bool | None = None,
        min_hole_size_mils: float | None = None,
        max_hole_size_mils: float | None = None,
        min_via_size_mils: float | None = None,
        max_via_size_mils: float | None = None,
        preferred_via_size_mils: float | None = None,
        min_via_hole_mils: float | None = None,
        max_via_hole_mils: float | None = None,
        preferred_via_hole_mils: float | None = None,
        testpoint: dict[str, Any] | None = None,
        min_length_mils: float | None = None,
        max_length_mils: float | None = None,
        min_signal_impedance_ohms: float | None = None,
        max_signal_impedance_ohms: float | None = None,
        max_flight_time_ns: float | None = None,
        matched_tolerance_mils: float | None = None,
        matched_mode: str | None = None,
    ) -> dict[str, Any]:
        """Update metadata AND constraint values of a named PCB design rule.

        Pass only what should change. Constraint fields by rule kind:
        clearance kinds (Clearance, ComponentClearance, HoleToHole,
        BoardOutline, MinimumSolderMaskSliver, SilkToSolderMaskClearance,
        SilkToSilkClearance): ``gap_mils`` or ``gap_mm`` (0.2 mm cannot
        be said in whole mils); Width: the three width fields, every layer;
        HoleSize: the hole fields; Routing Via: the via size and hole
        fields, checked as a set (min <= preferred <= max, diameter >
        hole). Writes are read back: ``gap_written``, ``via_sizes_written``
        and ``properties_updated`` count only what took. A template-mode
        via rule keeps its templates (``via_note``). Rules keep their
        places (``priority_kept``); ``priority`` (1 = first) moves this one.

        Args:
            name: Rule name to update.
            enabled: Whether DRC enforces the rule.
            scope1 / scope2: Rule scope query expressions. A comparison
                joined by And/Or/Xor/Not must be bracketed
                (``"IsPad And (HoleSize > 3)"``) or joined with ``&&``;
                an unbracketed one is refused before anything is sent.
            comment: Free-form comment.
            gap_mils: Clearance gap (a sliver rule: the sliver width).
            min_width_mils / max_width_mils / favored_width_mils:
                Width values, every layer; decimals allowed. The *_mm forms are exact (0.09 mm is 3.543 mil).
                On a Differential Pairs Routing rule (kind 51) they set the
                pair's track widths.
            dp_min_gap_mils / dp_max_gap_mils / dp_preferred_gap_mils and
                the *_mm forms: a Differential Pairs Routing rule's gaps,
                every layer. Read back in ``diff_pair_descriptor``.
            dp_max_uncoupled_length_mils: a pair rule's longest uncoupled run.
            dp_impedance_driven, dp_min/max/preferred_impedance (ohms):
                a pair rule follows an impedance profile. Read back in
                ``impedance`` / ``impedance_not_applied``.
            height_min_mils / height_max_mils / height_preferred_mils: a
                Height rule's part height limits.
            vertical_gap_mils, show_distances, collision_check_mode
                (Altium's number): a Component Clearance rule.
            corner_min_setback_mils / corner_max_setback_mils: a Routing
                Corners rule's setbacks.
            antenna_tolerance_mils: a Net Antennae rule's tolerance.
            object_clearances_mils: a Clearance rule's table by object
                kind, ``{"Track-SMDPad": 4, "Text-*": 3.5}``; kinds Track,
                Arc, SMDPad, THPad, Via, Fill, Poly, Region, Text, ``*``.
            clearance_to_exposed_copper: a Silk To Solder Mask rule
                measures to exposed copper (True) or mask openings (False).
            fanout_style, fanout_direction, bga_fanout_direction,
                bga_via_mode (Altium's numbers) and fanout_via_grid_mils:
                a Fanout Control rule.
            width_impedance_driven, width_min_impedance /
                width_max_impedance / width_preferred_impedance (ohms) and
                check_connected_copper: a Width rule;
                matched_tolerance_mils, matched_mode ("group" or
                "within_pair"): a Matched Lengths rule.
                These settings are read back in ``settings``; any that did
                not take is in ``settings_not_applied``. A setting for a
                rule of another kind is refused.
            connect_style: Polygon Connect (kind 20) or Power Plane Connect
                (kind 6) rule: "relief", "direct" or "none". Confirmed from
                the rule's own descriptor (``connect_style_confirmed``).
            relief_width_mils / relief_width_mm, air_gap_mils / air_gap_mm,
                entries (2 or 4), relief_angle (45 or 90 degrees, polygon only),
                relief_expansion_mils (plane only): the relief's settings.
            min_hole_size_mils / max_hole_size_mils: HoleSize limits.
            min_length_mils / max_length_mils, min_signal_impedance_ohms /
                max_signal_impedance_ohms, max_flight_time_ns: Length,
                Impedance and Flight Time limits, read back in limits;
                one that did not hold is named in limits_note.
            testpoint: a Testpoint Style rule's settings by name:
                min/max/preferred_size_mils, min/max/preferred_hole_mils,
                grid_mils, grid_tolerance_mils, min_spacing_mils,
                body_clearance_mils, edge_clearance_mils, under_component,
                use_grid. Read back in ``settings``.

        Returns:
            Dict with name, rule_kind, and properties_updated count.
        """
        for given in (scope1, scope2):
            refusal = _scope_refusal(given, properties_updated=0) if given else None
            if refusal:
                return refusal
        params: dict[str, Any] = {"name": name}
        if priority is not None:
            if isinstance(priority, bool) or not isinstance(priority, int) or priority < 1:
                return {
                    "ok": False,
                    "reason": "priority counts from 1 (1 = first of its kind)",
                    "properties_updated": 0,
                }
            params["priority"] = str(priority)
        for key, value in [
            ("scope1", scope1),
            ("scope2", scope2),
            ("comment", comment),
            ("gap_mils", gap_mils),
            ("gap_mm", gap_mm),
            ("min_width_mils", min_width_mils),
            ("max_width_mils", max_width_mils),
            ("favored_width_mils", favored_width_mils),
            ("min_width_mm", min_width_mm),
            ("max_width_mm", max_width_mm),
            ("favored_width_mm", favored_width_mm),
            ("connect_style", connect_style),
            ("relief_width_mils", relief_width_mils),
            ("relief_width_mm", relief_width_mm),
            ("air_gap_mils", air_gap_mils),
            ("air_gap_mm", air_gap_mm),
            ("entries", entries),
            ("relief_angle", relief_angle),
            ("relief_expansion_mils", relief_expansion_mils),
            ("dp_min_gap_mils", dp_min_gap_mils),
            ("dp_max_gap_mils", dp_max_gap_mils),
            ("dp_preferred_gap_mils", dp_preferred_gap_mils),
            ("dp_min_gap_mm", dp_min_gap_mm),
            ("dp_max_gap_mm", dp_max_gap_mm),
            ("dp_preferred_gap_mm", dp_preferred_gap_mm),
            ("dp_max_uncoupled_length_mils", dp_max_uncoupled_length_mils),
            ("min_hole_size_mils", min_hole_size_mils),
            ("max_hole_size_mils", max_hole_size_mils),
            ("min_via_size_mils", min_via_size_mils),
            ("max_via_size_mils", max_via_size_mils),
            ("preferred_via_size_mils", preferred_via_size_mils),
            ("min_via_hole_mils", min_via_hole_mils),
            ("max_via_hole_mils", max_via_hole_mils),
            ("preferred_via_hole_mils", preferred_via_hole_mils),
            ("dp_min_impedance", dp_min_impedance),
            ("dp_max_impedance", dp_max_impedance),
            ("dp_preferred_impedance", dp_preferred_impedance),
            ("height_min_mils", height_min_mils),
            ("height_max_mils", height_max_mils),
            ("height_preferred_mils", height_preferred_mils),
            ("vertical_gap_mils", vertical_gap_mils),
            ("collision_check_mode", collision_check_mode),
            ("corner_min_setback_mils", corner_min_setback_mils),
            ("corner_max_setback_mils", corner_max_setback_mils),
            ("antenna_tolerance_mils", antenna_tolerance_mils),
            ("fanout_style", fanout_style),
            ("fanout_direction", fanout_direction),
            ("bga_fanout_direction", bga_fanout_direction),
            ("bga_via_mode", bga_via_mode),
            ("fanout_via_grid_mils", fanout_via_grid_mils),
            ("width_min_impedance", width_min_impedance),
            ("width_max_impedance", width_max_impedance),
            ("width_preferred_impedance", width_preferred_impedance),
            ("min_length_mils", min_length_mils),
            ("max_length_mils", max_length_mils),
            ("min_signal_impedance_ohms", min_signal_impedance_ohms),
            ("max_signal_impedance_ohms", max_signal_impedance_ohms),
            ("max_flight_time_ns", max_flight_time_ns),
            ("matched_tolerance_mils", matched_tolerance_mils),
        ]:
            if value is not None:
                params[key] = str(value)
        for key in (
            "dp_min_impedance",
            "dp_max_impedance",
            "dp_preferred_impedance",
            "width_min_impedance",
            "width_max_impedance",
            "width_preferred_impedance",
            "min_signal_impedance_ohms",
            "max_signal_impedance_ohms",
            "max_flight_time_ns",
        ):
            if key in params and float(params[key]) <= 0:
                unit = "ns" if key == "max_flight_time_ns" else "ohms"
                return {"ok": False, "reason": f"{key} is more than 0 {unit}"}
        if enabled is not None:
            params["enabled"] = "true" if enabled else "false"
        for key in (
            "height_min_mils",
            "height_max_mils",
            "height_preferred_mils",
            "vertical_gap_mils",
            "corner_min_setback_mils",
            "corner_max_setback_mils",
            "antenna_tolerance_mils",
            "fanout_via_grid_mils",
            "collision_check_mode",
            "fanout_style",
            "fanout_direction",
            "bga_fanout_direction",
            "bga_via_mode",
            "min_length_mils",
            "max_length_mils",
            "dp_max_uncoupled_length_mils",
        ):
            if key in params and float(params[key]) < 0:
                return {"ok": False, "reason": f"{key} is 0 or more"}
        if "matched_tolerance_mils" in params and float(params["matched_tolerance_mils"]) <= 0:
            return {"ok": False, "reason": "matched_tolerance_mils is more than 0"}
        # Altium stores the relief angle as one of two values; any other
        # number written there corrupts the rule.
        if relief_angle is not None:
            if isinstance(relief_angle, bool) or relief_angle not in RELIEF_ANGLES:
                return {"ok": False, "reason": "relief_angle is 45 or 90 (degrees)"}
            params["relief_angle"] = str(int(relief_angle))
        if object_clearances_mils is not None:
            spec, problem = clearance_table_spec(object_clearances_mils)
            if problem:
                return {"ok": False, "reason": problem}
            params["object_clearances"] = spec
        if matched_mode is not None:
            if matched_mode not in MATCH_MODES:
                return {
                    "ok": False,
                    "reason": "matched_mode is " + " or ".join(repr(m) for m in MATCH_MODES),
                }
            params["matched_mode"] = matched_mode
        for key, value in (
            ("width_impedance_driven", width_impedance_driven),
            ("check_connected_copper", check_connected_copper),
            ("clearance_to_exposed_copper", clearance_to_exposed_copper),
        ):
            if value is not None:
                params[key] = "true" if value else "false"
        if show_distances is not None:
            params["show_distances"] = "true" if show_distances else "false"
        if dp_impedance_driven is not None:
            params["dp_impedance_driven"] = "true" if dp_impedance_driven else "false"
        for key, value in (testpoint or {}).items():
            if key not in _TESTPOINT_SETTINGS:
                return {
                    "ok": False,
                    "reason": f"testpoint has no setting {key}; it takes "
                    + ", ".join(_TESTPOINT_SETTINGS),
                }
            if _TESTPOINT_SETTINGS[key]:
                if not isinstance(value, bool):
                    return {"ok": False, "reason": f"testpoint {key} is True or False"}
                params["testpoint_" + key] = "true" if value else "false"
            else:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                    return {"ok": False, "reason": f"testpoint {key} is a length of 0 or more"}
                params["testpoint_" + key] = repr(float(value))
        # Nothing to change: answered here, so the board is not marked
        # edited by a call that wrote nothing.
        if set(params) <= {"name"}:
            return {
                "ok": False,
                "reason": "give at least one rule property to change",
                "properties_updated": 0,
            }

        result = await _rule_edit(
            "pcb_set_rule_properties", params, "pcb.set_rule_properties", params
        )
        if (
            relief_angle is not None
            and isinstance(result, dict)
            and result.get("relief_angle_confirmed") is False
        ):
            result["ok"] = False
            result["reason"] = (
                f"relief_angle {int(relief_angle)} was written but the rule does not "
                "read it back; its descriptor is in connect_descriptor"
            )
        if isinstance(result, dict) and priority is None:
            # An edit that reorders rules changes which one applies.
            moved = [
                c
                for c in result.get("rule_changes") or []
                if isinstance(c, dict) and c.get("change") == "priority"
            ]
            if moved:
                result["priority_warning"] = (
                    "the edit changed the order of rules: "
                    + ", ".join(
                        f"{c.get('rule')} {c.get('before')} -> {c.get('after')}" for c in moved
                    )
                    + ". The rule that applies may have changed; check it "
                    "with pcb_find_dominant_rule."
                )
        return result
