# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""PCB nets: listing, binding, cleaning, display.

Part of the pcb tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any

from ...bridge import get_bridge
from ...bridge.payload import payload_safe
from . import _FREE_NETS_TIMEOUT, _FREE_NETS_TITLE, _answer_free_nets_prompt, _encode_bindings_param


def register(mcp):
    """Register these 12 pcb tools."""

    @mcp.tool()
    async def pcb_get_nets() -> dict[str, Any]:
        """Get all unique net names from the active PCB board.

        Returns:
            Dictionary with "nets" array of net name strings and "count"
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_nets", {})
        return result

    @mcp.tool()
    async def pcb_delete_net(
        nets: list[str] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Delete nets from the active PCB.

        By default only empty nets go, e.g. strays left after deleting
        components. A net with connections is skipped unless
        ``force=True``, which orphans its pads and tracks.

        Args:
            nets: Specific net names to delete. Omit (or pass an empty
                list) to sweep ALL empty nets on the board.
            force: Also delete nets that still have connected primitives
                (orphans them). Default False.

        A net name with a comma is refused, since the list travels comma
        separated and ``VCC,GND`` would delete VCC and GND.

        Returns:
            Dict with ``deleted`` (count removed), ``skipped_connected``
            (count), and ``skipped_nets`` (names skipped because still
            connected). Or ``{"ok": False, "reason": ...}`` if a name
            contains a comma, in which case nothing is sent.
        """
        wanted = [str(n).strip() for n in (nets or []) if str(n).strip()]
        unsendable = [n for n in wanted if "," in n]
        if unsendable:
            return {
                "ok": False,
                "reason": (
                    f"these net names contain a comma and cannot be sent: "
                    f"{unsendable}. The list travels as one "
                    "comma-separated field, so each would arrive as two "
                    "names, and a fragment can match a real net: "
                    "'VCC,GND' becomes 'VCC' and 'GND'. Delete them "
                    "individually through the Altium UI."
                ),
            }
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.delete_nets",
            {
                "nets": ",".join(payload_safe(n) for n in wanted),
                "force": "true" if force else "false",
            },
        )

    @mcp.tool()
    async def pcb_create_nets_from_list(nets: list[str]) -> dict[str, Any]:
        """Create net objects on the active PCB for names not already there.

        Part of the scripted netlist transfer (see pcb_build_from_project,
        which runs it). Names already on the board are counted, not
        duplicated.

        Args:
            nets: Net names to ensure exist (e.g. from the compiled
                netlist). Duplicates and empty strings are ignored.

        Returns:
            Dict with ``created`` and ``existing`` counts.
        """
        names: list[str] = []
        seen: set[str] = set()
        for n in nets:
            s = str(n).strip()
            if s and s not in seen:
                seen.add(s)
                names.append(s)
        if not names:
            return {"error": "No valid net names", "created": 0}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.create_nets_from_list", {"nets": "|".join(names)}
        )

    @mcp.tool()
    async def pcb_bind_pad_nets(bindings: list[dict[str, Any]]) -> dict[str, Any]:
        """Assign component pads to existing board nets, batch in ONE call.

        Part of the scripted netlist transfer (see pcb_build_from_project).
        Each binding sets the net of a placed part's pad, matched by name.
        The net must already exist; a binding to a missing net fails.

        Keep rows for the same designator adjacent; it is faster.

        Args:
            bindings: List of dicts, each with ``designator`` (e.g. "U1"),
                ``pin`` (pad name, e.g. "3" or "A1"), ``net``.

        Returns:
            Dict with ``bound`` / ``failed`` counts plus
            ``missing_components`` / ``missing_pads`` / ``missing_nets``
            name lists (each capped at 50 entries). ``bound`` counts pads:
            every pad sharing the pin's name is bound (a shield's six "6"
            pads count six), so it can exceed the number of bindings.
        """
        encoded = _encode_bindings_param(bindings)
        if not encoded:
            keys = sorted({k for b in bindings or [] if isinstance(b, dict) for k in b})
            return {
                "error": "No valid bindings: each needs designator, pin and net"
                + (f" (given {', '.join(keys)})" if keys else ""),
                "bound": 0,
            }
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.bind_pad_nets", {"bindings": encoded})

    @mcp.tool()
    async def pcb_clean_net(net: str) -> dict[str, Any]:
        """Run Altium's own clean-up on one net's routing.

        It splits tracks where others meet them and removes nothing.
        Reports the net's track, arc and via count before and after.
        There is no script undo.

        Args:
            net: The net name.

        Returns:
            ``routing_before`` and ``routing_after``.
        """
        if not net.strip():
            return {"ok": False, "reason": "net is required"}
        return await get_bridge().send_command_async("pcb.clean_net", {"net": net.strip()})

    @mcp.tool()
    async def pcb_net_display(
        nets: list[str] | None = None,
        show_connections: bool | None = None,
        loop_removal: bool | None = None,
        use_net_color: bool | None = None,
        show_jumpers: bool | None = None,
        color: str = "",
        from_project: bool = False,
    ) -> dict[str, Any]:
        """Read, or set, whether nets show their connection lines,
        whether loop removal applies to them, their net colour and
        whether they draw in it, and whether their jumpers show.

        ``color`` with ``use_net_color=True`` draws nets in your colour;
        ``from_project=True`` gives each net its project colour
        (proj_net_color) so board and schematic highlight alike.

        Args:
            nets: Net names; with from_project and no nets, every net on
                the board.
            show_connections: Show (True) or hide (False) their
                connection lines; omit to leave as they are.
            loop_removal: Loop removal on or off; omit to leave.
            use_net_color: Draw the net in its own net colour on the
                board; omit to leave.
            show_jumpers: Show the net's jumpers; omit to leave.
            color: "#RRGGBB" to give the nets this colour; empty to leave.
            from_project: Give each net its project colour and draw it in
                it; a net the project gives no colour is listed in
                ``no_project_color`` and left as it is.

        Returns:
            ``board``, ``project`` (with from_project), ``nets``
            (``connections_shown``, ``loop_removal``, ``use_net_color``,
            ``color`` as "#RRGGBB", ``jumpers_shown`` and
            ``in_differential_pair``, read back), ``no_project_color`` and
            ``not_found``.
        """
        items = [n.strip() for n in (nets or []) if n and n.strip()]
        if not items and not from_project:
            return {"ok": False, "reason": "nets is required"}
        if color.strip() and from_project:
            return {"ok": False, "reason": "give color or from_project, not both"}
        if any("\t" in n for n in items):
            return {"ok": False, "reason": "a net name cannot hold a tab"}
        params: dict[str, Any] = {"nets": "\t".join(items)}
        for key, value in (
            ("show_connections", show_connections),
            ("loop_removal", loop_removal),
            ("use_net_color", use_net_color),
            ("show_jumpers", show_jumpers),
        ):
            if value is not None:
                params[key] = "true" if value else "false"
        if color.strip():
            hexpart = color.strip().lstrip("#")
            if len(hexpart) != 6 or any(c not in "0123456789abcdefABCDEF" for c in hexpart):
                return {"ok": False, "reason": "color is #RRGGBB"}
            r_, g_, b_ = (int(hexpart[i : i + 2], 16) for i in (0, 2, 4))
            params["color"] = str(r_ | (g_ << 8) | (b_ << 16))
        if from_project:
            params["from_project"] = "true"
        reply = await get_bridge().send_command_async("pcb.net_display", params)
        # Altium keeps colours as blue, green, red bytes.
        for entry in (reply.get("nets") if isinstance(reply, dict) else None) or []:
            if isinstance(entry, dict) and isinstance(entry.get("color"), int):
                bgr = entry["color"]
                entry["color"] = f"#{bgr & 0xFF:02X}{(bgr >> 8) & 0xFF:02X}{(bgr >> 16) & 0xFF:02X}"
        return reply

    @mcp.tool()
    async def pcb_lock_net_routing(
        nets: list[str],
        lock: bool,
        lock_components: bool = False,
    ) -> dict[str, Any]:
        """Lock or unlock track / arc / via primitives on a list of nets.

        Locked objects stay put when "Protect Locked Objects" is on in the
        PCB preferences.

        Args:
            nets: Net names to lock / unlock (e.g. ``["VCC", "GND",
                "CLK_24M"]``). Case-sensitive.
            lock: True to lock (sets Moveable=False), False to unlock.
            lock_components: Also lock any component with a pad on a
                matched net. Default False.

        Returns:
            Dict with:
              - ``locked``: True / False mirror of the input
              - ``matched_primitives``: track + arc + via objects whose
                net matched
              - ``updated_primitives``: how many actually changed state
              - ``matched_components``: components touched (only filled
                when ``lock_components=True``)
              - ``updated_components``: components whose Moveable flipped
        """
        if not nets:
            return {"ok": False, "reason": "nets list is empty"}
        # A '|' inside a net name splits into two names, and net-name
        # fragments ('VCC', 'GND') are the most likely of all fragments
        # to match real objects; this tool then flips their Moveable
        # state. Refuse rather than strip.
        bad = [n for n in nets if "|" in str(n)]
        if bad:
            return {
                "ok": False,
                "reason": f"net names {bad} contain '|', which is the "
                "wire-format separator; fragments could match other "
                "nets, so the call is refused",
            }
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.lock_net_routing",
            {
                "nets": "|".join(str(n) for n in nets),
                "lock": "true" if lock else "false",
                "lock_components": "true" if lock_components else "false",
            },
        )

    @mcp.tool()
    async def pcb_get_trace_lengths(
        net: str = "",
    ) -> dict[str, Any]:
        """Get total routed track length per net on the active PCB.

        Sums all track segment lengths for each net. Useful for length
        matching analysis and checking differential pair balance.

        Args:
            net: Optional net name filter. If provided, only returns the
                 length for that specific net. Empty = all nets.

        Returns:
            Dictionary with "trace_lengths" array (each with net name and
            length_mils) and "net_count"
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if net:
            params["net"] = net
        result = await bridge.send_command_async("pcb.get_trace_lengths", params)
        return result

    @mcp.tool()
    async def pcb_net_figures(nets: list[str] | None = None, limit: int = 500) -> dict[str, Any]:
        """Altium's own figures for each net: lengths, delays, vias and pads.

        ``routed_length_mils`` (the copper laid), ``signal_length_mils``
        (pad to pad, as Altium measures it for length matching),
        ``delay_total`` and ``signal_delay`` (Altium's propagation
        figures), ``vias``, ``pads`` and ``in_differential_pair``.

        Args:
            nets: Only these nets. Empty lists every net.
            limit: The most nets to list (default 500).
        """
        params = {"limit": str(int(limit))}
        if nets:
            params["nets"] = ",".join(n.strip() for n in nets if n.strip())
        return await get_bridge().send_command_async("pcb.net_figures", params, timeout=180.0)

    @mcp.tool()
    async def pcb_get_unrouted_nets(reanalyze: bool = True) -> dict[str, Any]:
        """Get list of nets with unrouted connections (ratsnest lines).

        Identifies nets that still have ratsnest lines, meaning they are
        not fully routed. Useful for checking routing completion status.

        Stored connection lines go out of date, so by default Altium
        re-derives them first. ``obj_query`` on ``eConnectionObject`` lists
        each line with its ends.

        Args:
            reanalyze: re-derive the ratsnest before counting (default
                True). False reads the stored lines as they are, faster
                on a large board.

        Returns:
            Dictionary with "unrouted_nets" array (each with net name and
            unrouted_connections count), "net_count", "total_unrouted" and
            "reanalyzed"
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.get_unrouted_nets", {"reanalyze": "true" if reanalyze else "false"}
        )
        return result

    @mcp.tool()
    async def pcb_connected_copper(
        object_type: str = "",
        filter: str = "",
        pad: str = "",
        limit: int = 20000,
        include_objects: bool = False,
        select: bool = False,
        clear_selection: bool = False,
    ) -> dict[str, Any]:
        """The copper joined to one seed object, found by geometry, not net name.

        Altium's Tab-select grows from the editor's last clicked object and
        cannot be seeded from a script; this walk can. It finds copper of
        another net touching a net (a short), free copper with no net that
        touches it, and what a pour piece connects to. Each object found is
        searched round its bounding box; copper tracks, arcs, vias, pads,
        fills and copper regions join when they share a layer (or one spans
        every layer: a via, a through-hole pad) and Altium measures no gap.

        Args:
            object_type: The seed's object type (e.g. ``pad``, ``track``).
            filter: The generic filter for the seed (e.g.
                ``Component=U1|Name=3``); the first match is the seed.
            pad: Shorthand for a component pad, ``U1.3`` (designator, then
                the pad name after the first dot). Replaces object_type and
                filter.
            limit: The most objects the walk collects; ``capped`` says it
                stopped there. On a busy board a ground net of ~700 objects
                took about 30 s.
            include_objects: Add ``objects``: per object its ``kind``,
                ``layer``, ``net`` and bounding box in mils.
            select: Select every object found (the Selection Filter is
                bypassed for the run and put back afterwards). Otherwise the
                walk changes nothing.
            clear_selection: With select, deselect everything first.

        Returns:
            ``total``, counts per kind (``tracks``, ``arcs``, ``vias``,
            ``pads``, ``fills``, ``regions``), ``nets`` (sorted, unique;
            ``(no net)`` for copper with no net -- poured polygon pieces read
            no net, their net is on their polygon), ``ms``, ``capped``,
            ``selected`` with select, ``objects`` with include_objects.
            NOT_FOUND when the seed matches nothing, NOT_COPPER when it is not
            copper on a signal layer.
        """
        shorthand = pad.strip()
        if shorthand:
            designator, dot, name = shorthand.partition(".")
            designator, name = designator.strip(), name.strip()
            if not dot or not designator or not name or any(c in shorthand for c in "|="):
                return {"ok": False, "reason": "pad is designator.pad, e.g. U1.3"}
            object_type = "pad"
            filter = f"Component={designator}|Name={name}"
        object_type = object_type.strip()
        if not object_type:
            return {"ok": False, "reason": "give object_type and filter, or pad"}
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            return {"ok": False, "reason": "limit must be a whole number of at least 1"}
        ask = {"object_type": object_type, "filter": filter.strip(), "max": str(limit)}
        if include_objects:
            ask["include_objects"] = "true"
        if select:
            ask["select"] = "true"
            if clear_selection:
                ask["clear_selection"] = "true"
        return await get_bridge().send_command_async("pcb.connected_copper", ask)

    @mcp.tool()
    async def pcb_update_free_primitive_nets() -> dict[str, Any]:
        """Design > Netlist > Update Free Primitives From Component Pads.

        Free tracks, arcs, vias, fills and regions with no net that touch a
        component pad take that pad's net, and copper touching them follows,
        as Altium decides. Altium asks "Update free-primitives nets from
        component-pad nets?" in a Confirm box; this tool presses Yes on that
        box, and on nothing else. Without UI Automation it refuses before
        sending anything: a direct bridge call (not through this tool)
        blocks the bridge until someone answers the Confirm box in Altium.

        Returns:
            What the bridge replied: ``no_net_before`` and ``no_net_after``
            (free copper with no net), ``changed_count`` and ``changed``
            (each object that gained a net, at most 200: ``kind``,
            ``layer``, ``net`` and its box ``x1``, ``y1``, ``x2``, ``y2``
            in mils), plus ``prompt_answered``.
        """
        import asyncio as _asyncio
        import threading as _threading

        from ...bridge.exceptions import AltiumTimeoutError
        from ...ui import uia, windows

        if not (windows.available() and uia.available()):
            return {
                "success": False,
                "prompt_answered": False,
                "reason": (
                    "UI Automation is not available here, and Altium asks for "
                    "confirmation in a modal box that would block the bridge "
                    "until a person answers it, so nothing was sent"
                ),
            }
        if not windows.automation_enabled():
            return {
                "success": False,
                "prompt_answered": False,
                "reason": (
                    f"UI automation is disabled by {windows.UI_AUTOMATION_ENV}, "
                    f"and Altium asks for confirmation in a modal box that would "
                    f"block the bridge until a person answers it, so nothing "
                    f"was sent"
                ),
            }
        bridge = get_bridge()
        status = bridge.get_altium_status()
        pid = status.get("pid")
        if not pid:
            return {
                "success": False,
                "prompt_answered": False,
                "reason": (
                    (
                        status.get("reason")
                        or "no single Altium process to answer the Confirm box in"
                    )
                    + ", so nothing was sent"
                ),
            }

        done = _threading.Event()
        state: dict[str, Any] = {"answered": False, "left": [], "reason": None}
        loop = _asyncio.get_running_loop()
        watcher = loop.run_in_executor(None, _answer_free_nets_prompt, pid, done, state)
        try:
            try:
                reply = await bridge.send_command_async(
                    "pcb.update_free_primitive_nets", {}, timeout=_FREE_NETS_TIMEOUT
                )
            except AltiumTimeoutError as exc:
                # The bridge's own dialog check can see the box before it is
                # answered and give up on the reply. If that box is ours,
                # still answer it so the bridge is free again.
                found = (getattr(exc, "details", None) or {}).get("dialogs") or {}
                listed = found.get("dialogs", []) if isinstance(found, dict) else []
                if not any(
                    (d.get("title") or "").strip() == _FREE_NETS_TITLE
                    for d in listed
                    if isinstance(d, dict)
                ):
                    raise
                for _ in range(100):
                    if state["answered"] or watcher.done():
                        break
                    await _asyncio.sleep(0.1)
                return {
                    "success": False,
                    "prompt_answered": bool(state["answered"]),
                    "reason": (
                        "the bridge stopped waiting for the reply while "
                        "the Confirm box was up. "
                        + (
                            "Yes was pressed afterwards, so the update "
                            "ran: read the nets back to see what changed"
                            if state["answered"]
                            else "The box could not be answered: "
                            + str(state["reason"] or "it was not found")
                        )
                    ),
                }
        finally:
            done.set()
            await watcher
        out = dict(reply) if isinstance(reply, dict) else {"reply": reply}
        out["prompt_answered"] = bool(state["answered"])
        if not state["answered"]:
            out["prompt_note"] = state["reason"] or "no Confirm box for the update was seen"
        return out
