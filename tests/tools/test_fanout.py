# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Pad fan-out planning, and what the tool sends when it applies a plan."""

from __future__ import annotations

import asyncio
import math

from eda_agent.layout.fanout import plan_fanout
from eda_agent.layout.model import Component, LayoutBoard, Pad, PadCopper, Track, Via
from tests.support import fake_mcp_into


def _smd(comp, name, x, y, net, w=20.0, h=20.0, layer="TopLayer"):
    return Pad(
        comp=comp,
        name=name,
        x=x,
        y=y,
        net=net,
        copper=[PadCopper(layer=layer, shape="rect", w=w, h=h)],
    )


def _board(*pads, **kw):
    return LayoutBoard(
        outline=[(-1000, -1000), (1000, -1000), (1000, 1000), (-1000, 1000)],
        components=[Component("U1", x=0, y=0)],
        pads=list(pads),
        **kw,
    )


def test_via_goes_outward_from_the_part():
    plan = plan_fanout(_board(_smd("U1", "1", 100, 0, "GND")), ["U1"], clearance=6)
    (f,) = plan["fanned"]
    assert f["direction_deg"] == 0 and f["via"][0] > 100
    # Just outside the pad: the via does not overlap it.
    assert f["via"][0] - 12 >= 110 - 1e-6
    assert f["track"][:2] == [100, 0]


def test_blocked_direction_turns_to_the_next():
    blocker = Track("TopLayer", 130, -100, 130, 100, 10, "SIG")
    plan = plan_fanout(
        _board(_smd("U1", "1", 100, 0, "GND"), tracks=[blocker]), ["U1"], clearance=6
    )
    (f,) = plan["fanned"]
    assert f["direction_deg"] != 0
    vx, vy = f["via"]
    # The via keeps its gap from the other net's track.
    assert abs(vx - 130) - 12 - 5 >= 6 - 1e-6


def test_vias_of_one_plan_keep_clear_of_each_other():
    pads = [_smd("U1", str(i), 100, y, f"N{i}") for i, y in enumerate((0, 25, 50))]
    plan = plan_fanout(_board(*pads), ["U1"], clearance=6)
    vias = [f["via"] for f in plan["fanned"]]
    for i, a in enumerate(vias):
        for b in vias[i + 1 :]:
            assert math.hypot(a[0] - b[0], a[1] - b[1]) >= 24 + 6 - 1e-6


def test_filters_and_skips():
    board = _board(
        _smd("U1", "1", 100, 0, "GND"),
        _smd("U1", "2", -100, 0, "3V3"),
        Pad(
            comp="U1",
            name="3",
            x=0,
            y=100,
            net="GND",
            hole=30,
            copper=[PadCopper(layer="MultiLayer", shape="round", w=60, h=60)],
        ),
        _smd("U1", "4", 0, -100, "GND"),
        vias=[Via(0, -100, 24, 12, net="GND")],
    )
    plan = plan_fanout(board, ["U1"], nets=["GND"], clearance=6)
    assert [f["pad"] for f in plan["fanned"]] == ["U1-1"]
    why = {s["pad"]: s["why"] for s in plan["skipped"]}
    assert "through-hole" in why["U1-3"] and "already" in why["U1-4"]
    assert plan_fanout(board, ["U1"], pads=["U1-2"], clearance=6)["fanned"][0]["net"] == "3V3"


def test_no_room_is_reported():
    # A ring of other-net copper round the pad.
    walls = [
        Track("TopLayer", x1, y1, x2, y2, 10, "SIG")
        for x1, y1, x2, y2 in (
            (75, -25, 125, -25),
            (125, -25, 125, 25),
            (125, 25, 75, 25),
            (75, 25, 75, -25),
        )
    ]
    plan = plan_fanout(_board(_smd("U1", "1", 100, 0, "GND"), tracks=walls), ["U1"], clearance=6)
    assert plan["fanned"] == [] and "no spot" in plan["skipped"][0]["why"]


def test_stays_on_the_board():
    board = _board(_smd("U1", "1", 990, 0, "GND"))
    plan = plan_fanout(board, ["U1"], clearance=6)
    (f,) = plan["fanned"]
    assert f["via"][0] <= 1000 - 12 - 6 + 1e-6


def test_unknown_component_is_named():
    assert plan_fanout(_board(), ["U9"], clearance=6)["missing_components"] == ["U9"]


def test_apply_sends_vias_then_tracks(monkeypatch):
    from eda_agent.tools import board_checks as mod

    board = _board(_smd("U1", "1", 100, 0, "GND"))
    sent = []

    class _Bridge:
        async def send_command_async(self, command, params=None, timeout=None):
            sent.append((command, params))
            return {"placed": 1}

    async def fake_board(path, expect):
        return board, "live"

    monkeypatch.setattr("eda_agent.bridge.altium_bridge._factory", lambda: _Bridge())
    monkeypatch.setattr(mod, "_board", fake_board)
    tools = {}

    _Mcp = fake_mcp_into(tools)

    mod.register_board_check_tools(_Mcp())
    dry = asyncio.run(tools["pcb_fanout_pads"](["U1"], "C:/b.PcbDoc", clearance_mils=6))
    assert dry["applied"] is False and sent == []
    done = asyncio.run(
        tools["pcb_fanout_pads"](["U1"], "C:/b.PcbDoc", clearance_mils=6, apply=True)
    )
    assert done["applied"] is True
    assert [c for c, _ in sent] == ["pcb.place_vias", "pcb.place_tracks"]
    via = sent[0][1]["vias"].split(",")
    assert via[2:] == ["24", "12", "TopLayer", "BottomLayer", "GND"]
    track = sent[1][1]["tracks"].split(",")
    assert track[:2] == ["100", "0"] and track[4:] == ["8", "TopLayer", "GND"]
    assert sent[0][1]["board_path"] == "C:/b.PcbDoc"
