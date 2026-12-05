# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The shared test stand-ins do what tests rely on."""

from __future__ import annotations

import asyncio

from tests.support import RecordingBridge, collect_tools, use_bridge


def test_use_bridge_reaches_every_module(monkeypatch):
    from eda_agent.bridge import get_bridge
    from eda_agent.tools import pcb
    from eda_agent.tools.project import documents

    bridge = use_bridge(monkeypatch, RecordingBridge({"x": lambda p: p["n"] * 2}))
    assert get_bridge() is bridge and pcb.get_bridge() is bridge
    assert documents.get_bridge() is bridge
    assert asyncio.run(bridge.send_command_async("x", {"n": 2})) == 4
    assert bridge.commands == ["x"]


def test_collect_tools_keeps_tools_by_name():
    from eda_agent.tools.board_checks import register_board_check_tools

    tools = collect_tools(register_board_check_tools)
    assert "pcb_check_routing" in tools and callable(tools["pcb_check_routing"])
