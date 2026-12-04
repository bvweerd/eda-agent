# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Dragging a via or track keeps it connected."""

from __future__ import annotations

import asyncio
import json

from eda_agent.layout.drag import plan_drag
from eda_agent.layout.model import Arc, LayoutBoard, Track, Via


def _board():
    # A: top track into via V at (100, 0), bottom track out of it.
    # B: a top track elsewhere, untouched.
    return LayoutBoard(
        tracks=[Track("TopLayer", 0, 0, 100, 0, 8, "A"),
                Track("BottomLayer", 100, 0, 100, 100, 8, "A"),
                Track("TopLayer", 0, 300, 100, 300, 8, "B")],
        vias=[Via(100, 0, 24, 12, net="A")])


def _new(plan, key):
    return next(t["new"] for t in plan["map"]["tracks"] if t["key"] == key)


def test_dragged_via_takes_its_track_ends_on_every_layer():
    plan = plan_drag(_board(), 10, 20, via_at=[105, 3], clearance=6)
    assert plan["vias_moved"] == 1 and plan["tracks_moved"] == 2
    assert plan["map"]["vias"] == [{"key": [100, 0], "new": [110, 20]}]
    assert _new(plan, [0, 0, 100, 0]) == [0, 0, 110, 20]
    assert _new(plan, [100, 0, 100, 100]) == [110, 20, 100, 100]


def test_dragged_track_stretches_neighbours_and_carries_the_via():
    b = _board()
    b.tracks.append(Track("TopLayer", -100, 0, 0, 0, 8, "A"))
    plan = plan_drag(b, 0, 30, track=[100, 0, 0, 0], clearance=6)
    assert _new(plan, [0, 0, 100, 0]) == [0, 30, 100, 30]
    assert _new(plan, [-100, 0, 0, 0]) == [-100, 0, 0, 30]
    assert plan["map"]["vias"] == [{"key": [100, 0], "new": [100, 30]}]
    assert _new(plan, [100, 0, 100, 100]) == [100, 30, 100, 100]
    assert all(t["key"] != [0, 300, 100, 300] for t in plan["map"]["tracks"])


def test_clearance_problem_is_reported():
    plan = plan_drag(_board(), 0, 280, via_at=[100, 0], clearance=6)
    assert any(p.get("via") for p in plan["clearance_problems"])


def test_arc_ends_are_reported_not_moved():
    b = _board()
    b.arcs.append(Arc("TopLayer", 100, 50, 50, 270, 0, 8, "A"))
    plan = plan_drag(b, 10, 0, via_at=[100, 0], clearance=6)
    assert plan["arcs_not_followed"] and plan["arcs_not_followed"][0]["net"] == "A"


def test_refusals():
    assert not plan_drag(_board(), 1, 1, clearance=6)["ok"]
    assert not plan_drag(_board(), 1, 1, via_at=[500, 500], clearance=6)["ok"]
    assert "no free track" in plan_drag(_board(), 1, 1, track=[1, 2, 3, 4], clearance=6)["reason"]


def test_apply_hands_the_map_to_the_geometry_map(monkeypatch, tmp_path):
    from eda_agent.tools import board_checks as mod
    from eda_agent.tools import pcb

    board = _board()
    seen = {}

    async def fake_board(path, expect):
        return board, "live"

    async def fake_apply(map_path, board_path, **kw):
        seen["map"] = json.loads(open(map_path, encoding="utf-8").read())
        seen["board"], seen["kw"] = board_path, kw
        return {"apply": {"applied": 3}}

    class _Config:
        workspace_dir = tmp_path

    monkeypatch.setattr(mod, "_board", fake_board)
    monkeypatch.setattr(pcb, "apply_geometry_map", fake_apply)
    monkeypatch.setattr("eda_agent.config.get_config", lambda: _Config())
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

    mod.register_board_check_tools(_Mcp())
    out = asyncio.run(tools["pcb_drag_copper"]("C:/b.PcbDoc", 10, 20, via_at=[100, 0],
                                               clearance_mils=6, apply=True))
    assert out["applied"] and seen["board"] == "C:/b.PcbDoc"
    assert seen["map"]["vias"] == [{"key": [100, 0], "new": [110, 20]}]
    assert seen["kw"] == {"kinds": "track,via", "repour": False}
