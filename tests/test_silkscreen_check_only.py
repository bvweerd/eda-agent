# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""pcb_autoplace_silkscreen with check_only asks the script not to move."""

from __future__ import annotations

import asyncio
from pathlib import Path

from eda_agent.tools import pcb


def _tool(monkeypatch, sent):
    class _Bridge:
        async def send_command_async(self, command, params=None, timeout=None):
            sent.append((command, params))
            return {"success": True}

    monkeypatch.setattr("eda_agent.bridge.altium_bridge._factory", lambda: _Bridge())
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

        def __getattr__(self, name):
            return lambda *a, **k: (lambda fn: fn)

    pcb.register_pcb_tools(_Mcp())
    return tools["pcb_autoplace_silkscreen"]


def test_check_only_is_sent(monkeypatch):
    sent = []
    tool = _tool(monkeypatch, sent)
    asyncio.run(tool(silk_clearance_mils=4, mask_clearance_mils=2, check_only=True))
    assert sent[-1][1]["check_only"] == "true"
    asyncio.run(tool(silk_clearance_mils=4, mask_clearance_mils=2))
    assert "check_only" not in sent[-1][1]


def test_the_script_reads_check_only_and_restores():
    text = (Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas").read_text(
        encoding="utf-8", errors="replace")
    body = text[text.index("Function PCB_AutoplaceSilkscreen("):]
    body = body[:body.index("\nEnd;")]
    assert "ExtractJsonValue(Params, 'check_only')" in body
    check = body[body.index("If CheckOnly Then"):]
    check = check[:check.index("Continue;")]
    # Every anchor tried is undone before the next designator.
    assert "ChangeNameAutoposition(OrigAuto)" in check and "MoveToXY(OrigX, OrigY)" in check
