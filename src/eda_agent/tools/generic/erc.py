# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""ERC, net highlighting and processes.

Part of the generic tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any

from ...bridge import get_bridge
from . import (
    _mark_erc_page,
)


def register(mcp):
    """Register these 5 generic tools."""

    @mcp.tool()
    async def proj_run_erc(limit: int = 100,
                           include_suppressed: bool = False) -> dict[str, Any]:
        """Run Electrical Rules Check on the focused project.

        Compiles the project first (required), runs ERC, and returns
        what it found, the same list ``proj_get_erc_violations`` reads:
        what Altium reports. A violation a No ERC marker covers, or of a
        type set to No Report, is left out and counted in
        ``suppressed_count`` / ``not_reported_count``.

        Args:
            limit: How many violations to return; 0 returns all of them.
            include_suppressed: list those too, each with ``suppressed``
                and ``level``.

        Returns:
            ``violation_count`` and ``violations``: each with its kind,
            document, detail and the related objects, whose cross-probe
            string names the exact pin or net. ``truncated`` is true when
            the list stops short of ``violation_count``; read the rest
            with ``proj_get_erc_violations(offset=next_offset)``.
        """
        bridge = get_bridge()
        params = {"limit": str(max(0, int(limit))),
                  "include_suppressed": "true" if include_suppressed else "false"}
        result = await bridge.send_command_async("generic.run_erc", params)
        # A script from before 2026.10.21 answers the run with a message
        # only; read the list it left behind instead of returning nothing.
        if isinstance(result, dict) and "violation_count" not in result:
            result = await bridge.send_command_async(
                "generic.get_erc_violations", params)
        return _mark_erc_page(result)

    @mcp.tool()
    async def proj_get_erc_violations(
        limit: int = 100,
        offset: int = 0,
        include_suppressed: bool = False,
    ) -> dict[str, Any]:
        """Return the ERC violation list produced by the last
        ``proj_run_erc()`` invocation.

        A cheap re-read; ``proj_run_erc()`` does the slow check. Each
        violation lists its ``related_objects`` (``kind``, ``document``
        and the ``cross_probe`` string Altium uses to find that exact
        pin or net). Act only on a named object: a NoERC marker placed by
        guesswork hides a real disconnection. ``related_object_count``
        tells a violation with no objects from one whose objects could
        not be read.

        Args:
            limit: How many violations to return; 0 returns all of them.
            offset: Index of the first violation, to page through a long
                list without running ERC again.
            include_suppressed: also list violations a No ERC marker
                covers or whose type is set to No Report; left out and
                only counted by default, as Altium's Messages panel does.

        Returns:
            ``{"violation_count", "offset", "returned", "truncated",
            "next_offset" (when truncated), "violations": [{"index",
            "description", "detail", "related_object_count",
            "related_objects": [{"kind", "document", "cross_probe"}]}]}``
        """
        bridge = get_bridge()
        params = {"limit": str(max(0, int(limit))),
                  "offset": str(max(0, int(offset))),
                  "include_suppressed": "true" if include_suppressed else "false"}
        result = await bridge.send_command_async(
            "generic.get_erc_violations", params)
        return _mark_erc_page(result)

    @mcp.tool()
    async def proj_get_unconnected_pins(project_path: str = "") -> dict[str, Any]:
        """Find unconnected/floating pins in a project.

        Compiles the project first. A pin is floating when it has no net,
        a '?' net, or a net of its own that nothing names (no label, port,
        power port, sheet entry or off-sheet connector). Refused
        (NO_PROJECT_SHEETS) when the project has no schematic sheets, as
        happens when a library is in front and no project_path is given.

        Args:
            project_path: The .PrjPcb. Default: the focused project.

        Returns:
            "count", "project", "sheets_examined" and "unconnected_pins",
            each with designator, pin_number, pin_name and sheet path.
        """
        params = {"project_path": project_path} if project_path else {}
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.get_unconnected_pins", params, timeout=60.0
        )
        return result

    @mcp.tool()
    async def sch_place_no_erc(
        x: float,
        y: float,
        symbol: int | None = None,
        orientation: int | None = None,
        suppress_all: bool | None = None,
        active: bool | None = None,
        error_kinds: str = "",
        connection_pairs: str = "",
    ) -> dict[str, Any]:
        """Place a No ERC marker on a pin's connection end. By default it
        is active and suppresses every violation, as Altium's own does.

        Args:
            x, y: Location in mils.
            symbol: Altium's Symbol integer.
            orientation: Quarter turns, 0 to 3.
            suppress_all: False suppresses only ``error_kinds`` and
                ``connection_pairs`` (Altium's strings).
            active: False places it switched off.

        Returns:
            Every option read back. ``error_kinds`` and
            ``connection_pairs`` are left out while ``suppress_all`` reads
            back true: they suppress nothing more then, and they are some
            3 KB a marker.
        """
        if orientation is not None and orientation not in (0, 1, 2, 3):
            return {"ok": False, "reason": "orientation is 0, 1, 2 or 3"}
        args = {"x": str(x), "y": str(y), "error_kinds": error_kinds,
                "connection_pairs": connection_pairs}
        for key, value in (("symbol", symbol), ("orientation", orientation)):
            if value is not None:
                args[key] = str(int(value))
        for key, flag in (("suppress_all", suppress_all), ("active", active)):
            if flag is not None:
                args[key] = "true" if flag else "false"
        reply = await get_bridge().send_command_async("generic.place_no_erc", args)
        if isinstance(reply, dict) and reply.get("suppress_all") is True:
            reply = {k: v for k, v in reply.items()
                     if k not in ("error_kinds", "connection_pairs")}
        return reply

    @mcp.tool()
    async def sch_get_active_net(document_path: str = "", route: str = "auto",
                                 compile: bool = False) -> dict[str, Any]:
        """Read the compiled net of the net label, port, power port or wire selected on a sheet.

        The first selected object of those four kinds is looked up in the
        compiled netlist of the sheet's project, so a wire answers with
        its net too. Nothing is written.

        Args:
            document_path: The open .SchDoc. Empty reads the sheet in front.
            route: "auto" (default), "getnet" (one lookup by handle; no
                net labels) or "lines" (walks the sheet's nets).
            compile: Compile the project first (skipped while unchanged).

        Returns:
            ``net`` ("<none>" when nothing is selected, "" when the
            netlist has none for it: compile first), ``kind``, ``text``,
            ``x``, ``y`` (mils), ``sheet``, ``project``, ``route`` (the
            one that answered), ``compiled``, ``found``, ``ms``.
        """
        route = route.strip().lower() or "auto"
        if route not in ("auto", "getnet", "lines"):
            return {"ok": False, "reason": "route is auto, getnet or lines"}
        params = {"route": route}
        if document_path.strip():
            params["path"] = document_path.strip()
        if compile:
            params["compile"] = "true"
        return await get_bridge().send_command_async("generic.get_active_net", params)
