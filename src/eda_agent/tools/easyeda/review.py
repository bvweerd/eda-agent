# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""EasyEDA reviews and plans: the tools that run other tools by name.

Part of the easyeda tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any

from . import (
    _LIBRARY_AUDITS,
    _UNAVAILABLE_AUDITS,
    _call,
    _read_cache,
    _sch,
    _set_read_cache,
    _takes_no_required_argument,
    _unique_parts_from_netlist,
)


def register(mcp, tools):
    """Register these 5 easyeda tools. ``tools`` holds the other
    parts' tools by name, for the registries built from them."""
    easyeda_add_wire = tools["easyeda_add_wire"]
    easyeda_create_net_flag = tools["easyeda_create_net_flag"]
    easyeda_create_net_label = tools["easyeda_create_net_label"]
    easyeda_ping = tools["easyeda_ping"]
    easyeda_place_schematic_component = tools["easyeda_place_schematic_component"]
    easyeda_search_devices = tools["easyeda_search_devices"]

    #: The tools an emitted plan can name, mapped to the functions that
    #: run them. A separate table from the emitter on purpose: the
    #: emitter produces names as data, and something has to turn a name
    #: back into a call. A guard checks the two agree, because a name
    #: missing here fails halfway through a run, after the earlier steps
    #: have already changed the design.
    _RUNNABLE = {
        "easyeda_ping": easyeda_ping,
        "easyeda_search_devices": easyeda_search_devices,
        "easyeda_place_schematic_component": easyeda_place_schematic_component,
        "easyeda_add_wire": easyeda_add_wire,
        "easyeda_create_net_label": easyeda_create_net_label,
        "easyeda_create_net_flag": easyeda_create_net_flag,
    }

    @mcp.tool()
    async def easyeda_run_plan(
        calls: list[dict[str, Any]], confirm: bool = False,
    ) -> dict[str, Any]:
        """Run a sequence produced by the emit tools, in order.

        DESTRUCTIVE: it places parts and draws on the open document.
        Refused unless ``confirm`` is true.

        Takes the ``calls`` list from ``easyeda_emit_template`` or
        ``easyeda_emit_template_connections`` rather than a plan, so what runs is
        exactly what was reviewed. Passing a plan here instead would
        re-emit it, and a sequence that was read and a sequence that
        ran would be two different things.

        STOPS AT THE FIRST FAILURE. Continuing would leave a design that
        is part-built and looks built: the remaining steps would place
        parts around a hole where one is missing, and the result reads
        as a finished schematic with a mistake in it rather than as a
        run that stopped.

        Args:
            calls: the ordered ``{"tool": ..., "arguments": {...}}``
                entries from an emit tool.
            confirm: must be true for anything to happen.
        """
        if not confirm:
            return {"ok": False, "reason": (
                "run_plan places parts and draws on the open document. "
                "Pass confirm=True if that is intended.")}
        if not calls:
            return {"ok": False, "reason": "calls must not be empty"}

        unknown = sorted({
            str(c.get("tool", "")) for c in calls
            if str(c.get("tool", "")) not in _RUNNABLE
        })
        if unknown:
            # Checked before anything runs. Finding it halfway would
            # leave the design half-changed.
            return {"ok": False, "reason": (
                f"these steps name tools this runner cannot call: "
                f"{unknown}"), "ran": 0}

        # Which single-item steps have a bulk form, and what that form
        # calls its list. Both passes of a build are covered: placement
        # emits one step per part, connection one per wire, and a
        # design of any size pays a round trip for every one.
        coalescible = {
            "easyeda_place_schematic_component": (
                easyeda_place_schematic_components, "components"),
            "easyeda_add_wire": (easyeda_add_wires, "wires"),
        }

        results: list[dict[str, Any]] = []
        index = 0
        while index < len(calls):
            name = str(calls[index]["tool"])

            # A RUN of consecutive identical steps goes in one call.
            # Only consecutive ones: reordering steps around a wire or a
            # checkpoint would change what the plan does.
            run_end = index
            if name in coalescible:
                while (run_end < len(calls)
                       and str(calls[run_end]["tool"]) == name):
                    run_end += 1

            if run_end - index >= 2:
                bulk, key = coalescible[name]
                batch = [c.get("arguments") or {} for c in calls[index:run_end]]
                outcome = await bulk(**{key: batch})
                # Per-item results map back onto the original step
                # numbers. Reporting the batch as one step would turn
                # "step 12 failed, 11 applied" into "the batch failed",
                # which is what makes a half-built design hard to
                # recover from.
                items = outcome.get("results") or []
                for offset in range(run_end - index):
                    item = items[offset] if offset < len(items) else None
                    step_ok = bool(outcome.get("ok")) and bool(
                        item and item.get("ok"))
                    results.append({
                        "step": index + offset,
                        "tool": name,
                        "batched": True,
                        "result": item if item is not None else outcome,
                    })
                    if not step_ok:
                        return {
                            "ok": False,
                            "reason": (
                                f"step {index + offset} ({name}) failed "
                                f"inside a batched run of {run_end - index}, "
                                f"so the run stopped there"),
                            "ran": index + offset + 1,
                            "of": len(calls),
                            "results": results,
                        }
                index = run_end
                continue

            arguments = calls[index].get("arguments") or {}
            outcome = await _RUNNABLE[name](**arguments)
            results.append({"step": index, "tool": name, "result": outcome})
            if not outcome.get("ok"):
                return {
                    "ok": False,
                    "reason": (
                        f"step {index} ({name}) failed, so the run "
                        f"stopped there rather than building around it"),
                    "ran": index + 1,
                    "of": len(calls),
                    "results": results,
                }
            index += 1

        return {"ok": True, "ran": len(results), "of": len(calls),
                "results": results}

    @mcp.tool()
    async def easyeda_place_schematic_components(
        components: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Place many library parts on the schematic in one call.

        The bulk form of ``easyeda_place_schematic_component``, and what
        a plan of any size should use: placing forty parts one at a time
        is forty round trips over a socket.

        Each placement is reported individually. A batch that
        half-succeeds is the case worth designing for, because the parts
        that landed are on the sheet and a caller needs to know which so
        a retry does not place them twice.

        Args:
            components: a list of ``{"library_uuid": ..., "uuid": ...,
                "x": ..., "y": ..., "rotation": ...}``. Coordinates are
                in mils, as everywhere else here, and converted once on
                the way out.
        """
        if not components:
            return {"ok": False, "reason": "components must not be empty"}
        prepared = []
        for index, item in enumerate(components):
            if not isinstance(item, dict):
                return {"ok": False, "reason": f"entry {index} is not an object"}
            library_uuid = str(item.get("library_uuid") or "").strip()
            uuid = str(item.get("uuid") or "").strip()
            if not library_uuid or not uuid:
                return {"ok": False, "reason": (
                    f"entry {index} needs both library_uuid and uuid; there "
                    f"is no lookup by name, and picking a part would be "
                    f"invisible afterwards")}
            try:
                x = float(item["x"])
                y = float(item["y"])
            except (KeyError, TypeError, ValueError):
                return {"ok": False, "reason": (
                    f"entry {index} has no usable x and y")}
            prepared.append({
                "library_uuid": library_uuid, "uuid": uuid,
                "x": _sch(x), "y": _sch(y),
                "rotation": float(item.get("rotation") or 0.0),
                "mirror": bool(item.get("mirror")),
                "add_to_bom": item.get("add_to_bom", True) is not False,
                "add_to_pcb": item.get("add_to_pcb", True) is not False,
            })
        return _call("sch.place_components", {"components": prepared},
                     timeout=300.0)

    @mcp.tool()
    async def easyeda_add_wires(
        wires: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Draw many wires on the schematic in one call.

        The connections pass draws a wire per net segment, so a design
        of any size pays a round trip for each. This is that pass in one
        call.

        Coordinates are in mils and converted once here, the same as the
        single-wire tool.

        Stops at the first failure and reports the rest as skipped, so
        the sheet ends up in the state a sequence of single calls would
        leave it in.

        Args:
            wires: a list of ``{"points": [[x, y], ...], "net": ...}``.
                Each needs at least two points. The net may be empty,
                and then the editor infers one from what the wire
                touches.
        """
        if not wires:
            return {"ok": False, "reason": "wires must not be empty"}
        prepared = []
        for index, wire in enumerate(wires):
            if not isinstance(wire, dict):
                return {"ok": False, "reason": f"entry {index} is not an object"}
            points = wire.get("points")
            if not isinstance(points, list) or len(points) < 2:
                return {"ok": False, "reason": (
                    f"entry {index} needs at least 2 [x, y] points")}
            try:
                converted = [[_sch(float(p[0])), _sch(float(p[1]))]
                             for p in points]
            except (TypeError, ValueError, IndexError):
                return {"ok": False, "reason": (
                    f"entry {index} has a point that is not a pair of "
                    f"numbers")}
            prepared.append({"points": converted,
                             "net": str(wire.get("net") or "")})
        return _call("sch.add_wires", {"wires": prepared}, timeout=300.0)

    _AUDITS = {name[len("easyeda_audit_"):]: fn
               for name, fn in list({**tools, **locals()}.items())
               if name.startswith("easyeda_audit_") and callable(fn)
               and _takes_no_required_argument(fn)
               and name[len("easyeda_audit_"):] not in _LIBRARY_AUDITS
               and name[len("easyeda_audit_"):] not in _UNAVAILABLE_AUDITS}

    #: Captured the same way _AUDITS is, so a renamed tool breaks the
    #: build of this table rather than silently dropping a section.
    _registered_here = {**tools, **locals()}

    def _section_tool(name):
        tool = _registered_here.get(name)
        if tool is None:                               # pragma: no cover
            raise RuntimeError(
                f"the review snapshot names {name}, which is not "
                f"registered; the tool was renamed and the section "
                f"would have gone missing without saying so")
        return tool

    _SNAPSHOT_SECTIONS = {
        "project_info": _section_tool("easyeda_get_project_info"),
        "components": _section_tool("easyeda_get_components"),
        "schematic_components": _section_tool(
            "easyeda_get_schematic_components"),
        "netlist": _section_tool("easyeda_get_netlist"),
        "nets": _section_tool("easyeda_get_nets"),
        "net_classes": _section_tool("easyeda_get_net_classes"),
        "net_rules": _section_tool("easyeda_get_net_rules"),
        "layers": _section_tool("easyeda_get_layers"),
        "board_statistics": _section_tool("easyeda_get_board_statistics"),
        "unrouted": _section_tool("easyeda_get_unrouted_nets"),
        "unconnected_pins": _section_tool("easyeda_get_unconnected_pins"),
        "sch_pcb_compare": _section_tool("easyeda_compare_schematic_pcb"),
    }

    #: Slow enough to be opt-in, for the same reason Altium's are: each
    #: can take a minute, and a reviewer wanting the cheap picture
    #: should not pay for them.
    _SNAPSHOT_SLOW = {
        "drc": _section_tool("easyeda_run_drc"),
        "erc": _section_tool("easyeda_run_erc"),
    }

    @mcp.tool()
    async def easyeda_review_snapshot(
        sections: list[str] | None = None,
        run_drc: bool = False,
        run_erc: bool = False,
    ) -> dict[str, Any]:
        """Fetch the design data a review is JUDGED from, in one call.

        The counterpart to ``easyeda_review_board``, and the half a
        reviewer reads first. The audits say what is wrong; this says
        what the design IS: the netlist, the parts on both sides, the
        nets and their classes and rules, the layer stack, what is
        unrouted, which pins sit on no net, and whether the board
        matches the schematic.

        Judge connectivity from THIS, never from a render.
        ``easyeda_render_image`` is geometry only: a picture can show a
        wire that shares no net, and hide a net that is electrically
        correct.

        A section that cannot be read is listed under
        ``sections_failed`` rather than returned empty, because an
        empty list and a failed read mean opposite things and a
        reviewer acting on the first when it was really the second
        concludes the design is clean.

        Args:
            sections: which sections to fetch; omit for all the cheap
                ones. Unknown names are refused rather than ignored,
                since a typo would otherwise silently narrow a review.
            run_drc: also run the editor's DRC. Off by default because
                it can take a minute.
            run_erc: also run the editor's ERC, same reasoning.

        Returns:
            ``{ok, sections_fetched, sections_failed, sections}``. ``ok``
            is False when NOTHING could be read, which is not the same
            as a design with nothing to report.
        """
        wanted = list(sections) if sections else list(_SNAPSHOT_SECTIONS)
        available = dict(_SNAPSHOT_SECTIONS)
        if run_drc:
            wanted.append("drc")
        if run_erc:
            wanted.append("erc")
        available.update(_SNAPSHOT_SLOW)

        unknown = [s for s in wanted if s not in available]
        if unknown:
            return {"ok": False, "reason": (
                f"unknown section(s) {unknown}; choose from "
                f"{sorted(available)}")}

        fetched: dict[str, Any] = {}
        failed: list[dict[str, str]] = []

        # One cache for the whole snapshot: several sections read the
        # same component and net lists, and on a real board that is the
        # same few hundred rows fetched again and again. Restored in the
        # finally without exception, because a cache outliving this call
        # would hand a later reader an older board.
        outer_cache = _read_cache()
        _set_read_cache({})
        try:
            for name in wanted:
                try:
                    reply = await available[name]()
                except Exception as exc:  # noqa: BLE001 - the error goes into the result
                    failed.append({"section": name,
                                   "error": f"{type(exc).__name__}: {exc}"})
                    continue
                if isinstance(reply, dict) and reply.get("ok") is False:
                    failed.append({"section": name,
                                   "error": str(reply.get("reason")
                                                or reply.get("unavailable")
                                                or "refused")})
                    continue
                fetched[name] = reply
        finally:
            _set_read_cache(outer_cache)

        # How much each section actually CARRIED.
        #
        # "12 sections fetched" reads as data being present, and a
        # snapshot of a board whose every read came back empty says
        # exactly that. It is the same collapse easyeda_review_board had
        # at two levels already: fetched is not the same as populated,
        # and only one of them tells a reviewer anything.
        # Bookkeeping is not data. Counting every non-empty container
        # made board_statistics report 13 rows on an entirely empty
        # board, because its `unavailable` bucket had 13 entries: the
        # section that says "I could read nothing" was counted as the
        # section carrying the most. The same distinction the envelope
        # guard needed, and it did not carry over on its own.
        _NOT_DATA = {
            "unavailable", "sections_failed", "unreadable", "refused",
            "note", "reason", "failed", "command", "ok", "verified_live",
            "complete", "scope_warning",
        }
        rows: dict[str, int] = {}
        for name, section in fetched.items():
            if not isinstance(section, dict):
                continue
            for key, value in section.items():
                if key in _NOT_DATA:
                    continue
                if isinstance(value, list):
                    # The LARGEST collection, not the sum of them.
                    #
                    # Summing double counts any section that returns a
                    # derived list beside its primary one. Measured
                    # easyeda_get_nets returns its nets plus
                    # a single_pin_nets summary of 1, and the snapshot
                    # reported 71 nets. Two tools disagreeing about the
                    # same board is worse than either being wrong
                    # alone, because it gives a reader no way to decide
                    # which to believe.
                    #
                    # A max is self maintaining where a list of
                    # exempt key names is not: the next tool to add a
                    # summary field would inflate the count again and
                    # nobody would notice a number that is merely
                    # slightly too big.
                    rows[name] = max(rows.get(name, 0), len(value))
                elif isinstance(value, dict):
                    # A dict of SCALARS is one record, not a collection.
                    # board_statistics carries twelve counters that exist
                    # whatever the board holds, so counting its keys
                    # reported the section that measured nothing as the
                    # one carrying the most data. Only entries that are
                    # themselves records count, which is what the
                    # uid-keyed netlist looks like.
                    rows[name] = max(rows.get(name, 0), sum(
                        1 for item in value.values()
                        if isinstance(item, (dict, list)) and item))

        # Adding zero still creates the key, so a section that carried
        # nothing was landing in sections_with_data with a count of 0.
        # Dropped rather than reported as an empty entry: the list is
        # read as "these have data", and a name in it that does not is
        # the same wrong answer this whole change is fixing.
        rows = {name: count for name, count in rows.items() if count}

        out: dict[str, Any] = {
            "ok": bool(fetched),
            "sections_fetched": sorted(fetched),
            "sections_with_data": sorted(rows),
            "rows_by_section": rows,
            "sections_failed": failed,
            "sections": fetched,
        }
        if fetched and not rows:
            out["scope_warning"] = (
                "every section came back EMPTY. That is what an empty "
                "design looks like and also what reading the wrong "
                "document looks like, so this is not evidence the design "
                "is small or clean. Check which document is open.")

        # The parts, and the standing instruction to check them against
        # their datasheets. Data alone is not a review: the Altium
        # snapshot has carried this block from the start, and without it
        # a reviewer reads a netlist and never asks whether the part can
        # do what the schematic assumes.
        #
        # Built from the measured EasyEDA shape rather than handed to
        # the shared extractor. That extractor walks a list under
        # "components" and looks for "PartNumber"; the netlist here is
        # keyed by uid with a "props" sub-dict and spells it
        # "Partnumber". Passing it straight through returns an empty
        # parts list and a guidance block saying there is nothing to
        # check, which is the quiet way to drop the datasheet discipline
        # entirely.
        unique_parts = _unique_parts_from_netlist(fetched.get("netlist"))
        if unique_parts:
            out["unique_parts"] = unique_parts
            try:
                from ..datasheet_hints import build_guidance_block

                out["review_guidance"] = build_guidance_block(
                    unique_parts, context="design_review")
            except Exception:  # noqa: BLE001 - the guidance block is optional
                # Guidance is an addition to the snapshot, never a
                # reason to lose it.
                pass
        if not fetched:
            out["reason"] = (
                "not one section could be read, so this is not an empty "
                "design: nothing was fetched. See 'sections_failed'.")
        elif failed:
            out["note"] = (
                f"{len(fetched)} of {len(wanted)} sections were read; the "
                f"rest are under 'sections_failed' and are NOT empty "
                f"results")
        return out

    @mcp.tool()
    async def easyeda_review_board(
        include_clean: bool = False,
    ) -> dict[str, Any]:
        """Run every EasyEDA audit and rank what they found.

        The one-call review, matching what ``design_review_snapshot``
        does on the Altium side. Otherwise a reviewer makes eighteen
        separate calls and has to remember which exist.

        THE COUNT IS READ, NEVER GUESSED. Each audit reports
        ``violation_count``; an audit that answers without it is listed
        under ``unreadable`` rather than counted as zero. That
        distinction is the whole point: a summariser that quietly reads
        a missing count as zero says "clean" about a board it never
        checked, which is worse than not summarising at all.

        Audits that REFUSE (no board open, nothing to measure) are
        separated from audits that ran and found nothing, because
        those two mean opposite things.

        Args:
            include_clean: also list the audits that ran and found
                nothing. Off by default: a review reads better as the
                problems, with the clean ones counted.

        Returns:
            {ok, audits_run, total_violations, findings: [{audit,
             violation_count}] worst first, clean: [names] or count,
             refused: [{audit, reason}], unreadable: [{audit, keys}]}.
        """
        findings: list[dict[str, Any]] = []
        clean: list[str] = []
        refused: list[dict[str, Any]] = []
        unreadable: list[dict[str, Any]] = []
        examined: dict[str, int] = {}

        # Share the reads across the whole review: four audits read
        # pcb.lines, several read pcb.vias, and on a live board that is
        # the same 813 segments fetched again and again. Cleared in the
        # finally below without exception, because a cache that
        # outlived the review would hand a later audit an older board.
        outer_cache = _read_cache()
        _set_read_cache({})
        try:
            return await _review(_AUDITS, findings, clean, refused,
                                 unreadable, include_clean, examined)
        finally:
            _set_read_cache(outer_cache)

    async def _review(audits, findings, clean, refused, unreadable,
                      include_clean, examined):
        for name in sorted(audits):
            try:
                reply = await audits[name]()
            except Exception as exc:  # noqa: BLE001 - the error goes into the result
                # An audit that raises is a defect, but it must not
                # take the whole review down with it.
                unreadable.append({"audit": name,
                                   "error": f"{type(exc).__name__}: {exc}"})
                continue
            if not isinstance(reply, dict):
                unreadable.append({"audit": name,
                                   "error": f"answered {type(reply).__name__}"})
                continue
            if reply.get("ok") is False:
                refused.append({"audit": name,
                                "reason": reply.get("reason")
                                or reply.get("unavailable") or "refused"})
                continue
            count = reply.get("violation_count")
            if not isinstance(count, int):
                unreadable.append({"audit": name,
                                   "keys": sorted(reply)[:8]})
                continue
            # How much this audit actually LOOKED at.
            #
            # "0 violations" is only good news if something was
            # examined. An empty read produces a perfectly clean review
            # of nothing, and the two are indistinguishable in the
            # summary. Twelve of the audits already report their scope;
            # the names are listed EXPLICITLY rather than matched on a
            # suffix, because a loose match on _count would have folded
            # in violation_count and called a clean 813-segment board
            # 813 problems.
            # The full set, curated by hand from what the audits
            # actually return. The first version listed four names taken
            # from a partial survey and silently under-counted: seven
            # audits report their scope as components_checked or
            # components_counted and contributed nothing.
            #
            # Curated rather than pattern-matched, because the near
            # misses are worse than the omissions. `minimum_pads` is a
            # THRESHOLD, so including it would add a constant to every
            # review. `nets_skipped_for_pours` is coverage LOST, the
            # opposite of examined. `blank_part_numbers`,
            # `components_without_pads` and `unnetted_vias` are
            # findings. Any suffix rule that caught the real ones would
            # catch several of those too.
            #
            # `examined` is on the list because it is the name this
            # very reply uses for the same quantity. Leaving it off
            # meant an audit that reported its scope under the obvious
            # name contributed nothing, and its coverage disappeared
            # from the summary while its findings stayed.
            for key in ("checked", "components_checked",
                        "components_counted", "examined",
                        "fields_checked", "nets_checked", "nets_counted",
                        "pads_checked", "pads_counted", "pairs_checked",
                        "segments_counted", "text_checked",
                        "vias_checked", "vias_counted"):
                value = reply.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    examined[name] = examined.get(name, 0) + value

            if count:
                findings.append({"audit": name, "violation_count": count})
            else:
                clean.append(name)

        findings.sort(key=lambda f: f["violation_count"], reverse=True)

        # audits_run counts the audits that actually PRODUCED a count.
        # It used to report len(_AUDITS), which is the size of the
        # registry and not a measurement of anything. With no editor
        # connected every audit refuses, and the reply read
        # "audits_run: 23, total_violations: 0" with the refusals
        # tucked below: a reviewer skimming the headline is told the
        # board is clean when not one check ran. The detail was always
        # correct and the summary contradicted it, which is the worst
        # arrangement of the two.
        ran = len(findings) + len(clean)
        total_examined = sum(examined.values())
        # A review where MOST audits refused is not a partial review,
        # it is not a review. On a schematic only a handful of these
        # audits apply, because nearly all of them read the board, and
        # reporting success with zero violations tells a reviewer the
        # design passed when most checks never ran.
        #
        # The threshold is deliberately not a percentage anyone has to
        # remember: if more audits refused than ran, the answer is
        # dominated by what could not be checked.
        # "Could not run here" is not "failed".
        #
        # On a schematic most of these audits refuse because they read
        # the board. Calling that a failed review is as wrong as
        # calling it a clean one: the first says the design passed when
        # nothing was checked, the second says something is broken when
        # the schematic review ran correctly and the board is simply
        # not open.
        #
        # The extension's refusal names the document mismatch exactly,
        # which is what makes this separable rather than guesswork.
        def _wrong_document(entry) -> bool:
            reason = str((entry or {}).get("reason") or "").lower()
            return ("needs a pcb document" in reason
                    or "needs a schematic document" in reason)

        not_applicable = [r for r in refused if _wrong_document(r)]
        genuine = [r for r in refused if not _wrong_document(r)]
        refused_more_than_ran = len(genuine) > ran
        out: dict[str, Any] = {
            "ok": ran > 0 and not refused_more_than_ran,
            "audits_run": ran,
            "audits_refused": len(genuine),
            "audits_not_applicable": len(not_applicable),
            "audits_total": len(_AUDITS),
            "total_violations": sum(f["violation_count"] for f in findings),
            "findings": findings,
            "clean_count": len(clean),
            "examined": total_examined,
            "examined_by_audit": examined,
            # EACH COUNT NAMES THE LIST IT COUNTS. Publishing the
            # unsplit list under "refused" put "audits_refused": 0 next
            # to a "refused" list of nineteen entries, which reads as a
            # reporting bug and makes a reader distrust the numbers that
            # are right.
            "refused": genuine,
            "not_applicable": not_applicable,
            "unreadable": unreadable,
        }
        if ran and refused_more_than_ran:
            out["reason"] = (
                f"only {ran} of {len(_AUDITS)} audits could run and "
                f"{len(genuine)} failed outright. This is NOT a clean "
                f"result: most checks never happened")
        if _UNAVAILABLE_AUDITS:
            out["unavailable_audits"] = {
                "mirrored_text": (
                    "board text cannot be read: every route to it "
                    "either hangs or is absent from the API"),
            }
        if not_applicable:
            # Said plainly and in the headline, because the number is
            # large and alarming on its own. Twenty-one skipped checks
            # sounds like a broken review until you know they are the
            # board checks and the board is not open.
            out["scope"] = (
                f"{len(not_applicable)} of {len(_AUDITS)} audits do not "
                f"apply to the open document and were not run. This is "
                f"a review of what is open, not of the whole design: "
                f"open the other document and run it again for the "
                f"rest")
        if ran and not total_examined:
            out["scope_warning"] = (
                "every audit that ran examined NOTHING, so a violation "
                "count of zero says the reads came back empty rather "
                "than that the design is sound. Check that the right "
                "document is open.")
        if include_clean:
            out["clean"] = clean
        if ran == 0:
            out["reason"] = (
                f"not one of the {len(_AUDITS)} audits could read the "
                f"board, so this is NOT a clean result: nothing was "
                f"checked. See 'refused' and 'unreadable' for why.")
        elif refused or unreadable:
            out["note"] = (
                f"{ran} of {len(_AUDITS)} audits produced a count; the "
                f"rest are under 'refused' or 'unreadable' and were NOT "
                f"counted as clean, which is a different thing")
        return out
