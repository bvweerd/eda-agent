# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""An EasyEDA tool waiting on the editor does not stop the server.

_call blocks on the editor's socket. The tools run in worker threads, so
while one waits the event loop still answers everything else; and a
review's read cache belongs to the thread running that review.
"""

from __future__ import annotations

from tests.support import patch_tool_name

import asyncio
import threading
import time

from eda_agent.tools import easyeda as ez


class _Mcp:
    def __init__(self):
        self.tools = {}

    def tool(self, *args, **kwargs):
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn
        return register


def test_a_slow_editor_reply_leaves_the_loop_free(monkeypatch):
    def slow_call(command, params=None, timeout=30.0):
        time.sleep(0.5)
        return {"ok": True, "document": "pcb"}

    patch_tool_name(monkeypatch, ez, "_call", slow_call)
    mcp = _Mcp()
    ez.register_easyeda_tools(mcp)

    async def main():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1

        t = asyncio.create_task(ticker())
        await mcp.tools["easyeda_ping"]()
        t.cancel()
        return ticks

    # Blocked, the ticker would not run at all during the half second.
    assert asyncio.run(main()) >= 10


def test_the_registered_tool_keeps_its_name_and_signature():
    import inspect
    mcp = _Mcp()
    ez.register_easyeda_tools(mcp)
    fn = mcp.tools["easyeda_ping"]
    assert fn.__name__ == "easyeda_ping"
    assert inspect.iscoroutinefunction(fn)
    assert fn.__doc__ and "EasyEDA editor connected" in fn.__doc__


def test_a_review_cache_is_not_seen_from_another_thread():
    seen = {}
    ez._set_read_cache({"pcb.lines": {"ok": True}})
    try:
        t = threading.Thread(target=lambda: seen.update(other=ez._read_cache()))
        t.start()
        t.join()
        assert ez._read_cache() == {"pcb.lines": {"ok": True}}
        assert seen["other"] is None
    finally:
        ez._set_read_cache(None)
