# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Bulk placement can name its board, so a focus change by another
session between a focus and a placement cannot land copper on the wrong
board (measured 2026-11-05: 17 tracks went onto another session's board)."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from eda_agent.tools import pcb

_PCB = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas"
_HANDLERS = ("PCB_PlaceTracks", "PCB_PlaceVias", "PCB_PlaceArcs", "PCB_PlacePads",
             "PCB_PlaceCustomPads")


class _Bridge:
    def __init__(self):
        self.sent = []

    async def send_command_async(self, command, params, **kw):
        self.sent.append((command, params))
        return {"placed": 1}


def _tools(monkeypatch):
    bridge = _Bridge()
    monkeypatch.setattr("eda_agent.bridge.altium_bridge._factory", lambda: bridge)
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
    return tools, bridge


BOARD = "C:\\Work\\Mine.PcbDoc"
CALLS = {
    "pcb_place_tracks": {"tracks": [{"x1": 0, "y1": 0, "x2": 10, "y2": 0}]},
    "pcb_place_vias": {"vias": [{"x": 0, "y": 0}]},
    "pcb_place_arcs": {"arcs": [{"x_center": 0, "y_center": 0, "radius": 10}]},
    "pcb_place_pads": {"pads": [{"x": 0, "y": 0}], "x_size": 20, "y_size": 20},
    "pcb_place_custom_pads": {"pads": [{"outline": [[0, 0], [10, 0], [10, 10], [0, 10]]}]},
}


def _the_board_is_sent_only_when_named_case(monkeypatch, name):
    tools, bridge = _tools(monkeypatch)
    asyncio.run(tools[name](**CALLS[name], board_path=BOARD))
    asyncio.run(tools[name](**CALLS[name]))
    assert bridge.sent[0][1].get("board_path") == BOARD
    assert "board_path" not in bridge.sent[1][1]


def test_the_board_is_sent_only_when_named():
    """Every case below: every case, one test.

    The cases that fail are all listed in the failure."""
    failed = []
    for _i, _v0 in enumerate(list(sorted(CALLS))):
        if hasattr(_v0, 'marks'):
            _v0 = _v0.values[0]
        name = _v0
        try:
            with pytest.MonkeyPatch.context() as monkeypatch:
                _the_board_is_sent_only_when_named_case(monkeypatch=monkeypatch, name=name)
        except AssertionError as exc:
            failed.append(f"name={name!r}: {exc}")
    assert not failed, f"{len(failed)} case(s) failed:\n" + "\n".join(failed)


def _each_handler_takes_its_board_by_that_path_case(handler):
    text = _PCB.read_text(encoding="utf-8", errors="replace")
    start = text.index(f"Function {handler}(")
    body = re.sub(r"\{[^}]*\}", "", text[start:text.index("\nEnd;", start)])
    # Through StackBoard, which resolves board_path: a direct call into
    # Main from these handlers stopped the whole PCB unit loading.
    assert "StackBoard(Params, RequestId" in body
    assert "GetPCBBoardAnywhere" not in body and "ResolvePCBBoard" not in body


def test_each_handler_takes_its_board_by_that_path():
    """Every case below: every case, one test.

    The cases that fail are all listed in the failure."""
    failed = []
    for _i, _v0 in enumerate(list(_HANDLERS)):
        if hasattr(_v0, 'marks'):
            _v0 = _v0.values[0]
        handler = _v0
        try:
            _each_handler_takes_its_board_by_that_path_case(handler=handler)
        except AssertionError as exc:
            failed.append(f"handler={handler!r}: {exc}")
    assert not failed, f"{len(failed)} case(s) failed:\n" + "\n".join(failed)
