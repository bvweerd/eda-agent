# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Shared stand-ins for tool tests: collect tools, fake the bridge.

Before this, some 280 test files each wrote their own fake MCP server and
some 270 their own fake bridge, and replaced ``get_bridge`` on whichever
module the tool lived in, so moving a tool to another file broke tests
that had nothing to do with the move.

    from tests.support import collect_tools, RecordingBridge, use_bridge

    tools = collect_tools(register_pcb_tools)
    bridge = use_bridge(monkeypatch, RecordingBridge({"pcb.get_nets": {...}}))
    await tools["pcb_get_nets"]()
    assert bridge.commands == ["pcb.get_nets"]
"""

from __future__ import annotations

from typing import Any, Callable, Optional


class _Recorder:
    """Stands in for the MCP server: keeps each decorated tool by name."""

    def __init__(self) -> None:
        self.tools: dict[str, Callable] = {}

    def tool(self, *args, **kwargs):
        def keep(fn):
            self.tools[kwargs.get("name") or fn.__name__] = fn
            return fn
        if args and callable(args[0]) and not kwargs:
            return keep(args[0])
        return keep

    def __getattr__(self, name):
        # prompt(), resource() and the like: accepted, not kept.
        return lambda *a, **k: (lambda fn: fn)


def collect_tools(*registrars: Callable) -> dict[str, Callable]:
    """The tools the registrars define, by name, undecorated."""
    rec = _Recorder()
    for register in registrars:
        register(rec)
    return rec.tools


class RecordingBridge:
    """A bridge that answers from ``replies`` and keeps what it was sent.

    ``replies`` maps a command to its reply, or to a callable taking the
    params. A command not listed gets ``default``.
    """

    def __init__(self, replies: Optional[dict[str, Any]] = None,
                 default: Any = None) -> None:
        self.replies = dict(replies or {})
        self.default = {"success": True} if default is None else default
        self.sent: list[tuple[str, dict]] = []

    @property
    def commands(self) -> list[str]:
        return [c for c, _ in self.sent]

    def _answer(self, command: str, params: Optional[dict]) -> Any:
        self.sent.append((command, dict(params or {})))
        reply = self.replies.get(command, self.default)
        return reply(params or {}) if callable(reply) else reply

    async def send_command_async(self, command, params=None, timeout=None, **kw):
        return self._answer(command, params)

    def send_command(self, command, params=None, timeout=None, **kw):
        return self._answer(command, params)


def use_bridge(monkeypatch, bridge: Any) -> Any:
    """Every get_bridge() answers ``bridge`` for this test."""
    monkeypatch.setattr("eda_agent.bridge.altium_bridge._factory", lambda: bridge)
    return bridge
