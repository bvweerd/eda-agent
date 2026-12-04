# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The read-only board and netlist checks, on boards built here."""

from __future__ import annotations

import asyncio
import json

import pytest

from eda_agent.layout.board_checks import (
    check_orientation,
    check_routing,
    netlist_diff,
    nets_from_nodes,
    pour_report,
)
from eda_agent.layout.model import Component, LayoutBoard, Pad, PadCopper, Region, Track, Via
from tests.support import fake_mcp_into


def _pad(comp, name, x, y, net, size=20.0):
    return Pad(
        comp=comp,
        name=name,
        x=x,
        y=y,
        net=net,
        copper=[PadCopper(layer="TopLayer", shape="rect", w=size, h=size)],
    )


def _square(x, y, s):
    return [(x, y), (x + s, y), (x + s, y + s), (x, y + s)]


# --- routing ---------------------------------------------------------------


def test_off_angle_segment_is_reported():
    b = LayoutBoard(
        tracks=[Track("TopLayer", 0, 0, 100, 0, 8, "A"), Track("TopLayer", 0, 50, 100, 80, 8, "B")]
    )
    r = check_routing(b)
    assert r["off_angle_count"] == 1
    assert r["off_angle"][0]["net"] == "B"


def test_45_degree_segments_pass():
    b = LayoutBoard(
        tracks=[
            Track("TopLayer", 0, 0, 100, 100, 8, "A"),
            Track("TopLayer", 0, 0, 0, -100, 8, "A2"),
        ]
    )
    assert check_routing(b)["off_angle_count"] == 0


@pytest.mark.parametrize("end, kind", [((0, 100), "right_angle"), ((50, 50), "acute")])
def test_corners(end, kind):
    b = LayoutBoard(
        tracks=[Track("TopLayer", 100, 0, 0, 0, 8, "A"), Track("TopLayer", 0, 0, *end, 8, "A")]
    )
    corners = check_routing(b)["corners"]
    assert [c["kind"] for c in corners] == [kind]


def test_obtuse_corner_and_t_junction_are_not_reported():
    b = LayoutBoard(
        tracks=[
            Track("TopLayer", 100, 0, 0, 0, 8, "A"),
            Track("TopLayer", 0, 0, -100, 100, 8, "A"),
            Track("TopLayer", 500, 0, 600, 0, 8, "B"),
            Track("TopLayer", 600, 0, 700, 0, 8, "B"),
            Track("TopLayer", 600, 0, 600, 100, 8, "B"),
        ]
    )
    assert check_routing(b)["corners"] == []


def test_corner_inside_a_via_or_pad_is_left_out():
    legs = [Track("TopLayer", 100, 0, 0, 0, 8, "A"), Track("TopLayer", 0, 0, 0, 100, 8, "A")]
    assert (
        check_routing(LayoutBoard(tracks=legs, vias=[Via(0, 0, 24, 12, net="A")]))["corners"] == []
    )
    assert (
        check_routing(LayoutBoard(tracks=legs, pads=[_pad("U1", "1", 0, 0, "A")]))["corners"] == []
    )


def test_footprint_tracks_are_not_routing():
    b = LayoutBoard(tracks=[Track("TopLayer", 0, 0, 100, 30, 8, "A", comp="U1")])
    assert check_routing(b)["checked_tracks"] == 0


# --- pours -----------------------------------------------------------------


def _pour(name, net, pieces, boundary=True):
    regions = [Region("TopLayer", p, [], net, "pour", source=f"polygon:{name}") for p in pieces]
    if boundary:
        regions.append(
            Region(
                "TopLayer", _square(0, 0, 1000), [], net, "pour_boundary", source=f"polygon:{name}"
            )
        )
    return regions


def test_pour_island_and_sliver():
    b = LayoutBoard(
        pads=[_pad("U1", "1", 100, 100, "GND")],
        regions=_pour(
            "GND_TOP",
            "GND",
            [
                _square(0, 0, 300),  # holds the pad
                _square(600, 600, 200),  # touches nothing
                [(800, 0), (900, 0), (900, 2), (800, 2)],
            ],
        ),
    )
    row = pour_report(b)["pours"][0]
    assert row["pieces"] == 3
    assert set(row["problems"]) == {"islands", "slivers"}
    assert len(row["islands"]) == 2  # the empty square and the strip
    assert row["slivers"][0]["mean_width_mils"] < 8


def test_pour_without_net_or_copper():
    b = LayoutBoard(regions=_pour("EMPTY", "", []))
    assert pour_report(b)["pours"][0]["problems"] == ["no_net", "no_copper"]


def test_hatched_pour_skips_island_test():
    b = LayoutBoard(regions=_pour("H", "GND", [_square(600, 600, 200)]))
    row = pour_report(b, hatch={"H": "90Degree"})["pours"][0]
    assert row["problems"] == [] and row["pieces"] == 1


def test_piece_touching_a_via_is_no_island():
    b = LayoutBoard(
        vias=[Via(700, 700, 24, 12, net="GND")], regions=_pour("G", "GND", [_square(600, 600, 200)])
    )
    assert pour_report(b)["pours"][0]["problems"] == []


# --- orientation -----------------------------------------------------------


def test_reversed_resistor_is_suggested_a_half_turn():
    # R1's pad 1 (net A) faces B's part and pad 2 (net B) faces A's.
    b = LayoutBoard(
        components=[
            Component("R1", x=0, y=0),
            Component("U1", x=-500, y=0),
            Component("U2", x=500, y=0),
        ],
        pads=[
            _pad("R1", "1", 30, 0, "A"),
            _pad("R1", "2", -30, 0, "B"),
            _pad("U1", "1", -500, 0, "A"),
            _pad("U2", "1", 500, 0, "B"),
        ],
    )
    s = check_orientation(b, min_saving_pct=10.0)["suggestions"]
    assert [x["designator"] for x in s] == ["R1"]
    assert s[0]["turn_by"] == 180.0 and s[0]["saving_mils"] == pytest.approx(120.0)


def test_well_placed_part_and_skew_report():
    b = LayoutBoard(
        components=[
            Component("R1", x=0, y=0, rotation=30.0),
            Component("U1", x=-500, y=0),
            Component("U2", x=500, y=0),
        ],
        pads=[
            _pad("R1", "1", -30, 0, "A"),
            _pad("R1", "2", 30, 0, "B"),
            _pad("U1", "1", -500, 0, "A"),
            _pad("U2", "1", 500, 0, "B"),
        ],
    )
    r = check_orientation(b)
    assert r["suggestions"] == []
    assert r["off_90"] == [{"designator": "R1", "rotation": 30.0}]


# --- netlist diff ----------------------------------------------------------


def test_netlist_diff_names_every_kind_of_change():
    before = {
        "A": ["R1.1", "U1.1"],
        "B": ["R1.2", "U1.2"],
        "OLD": ["C1.1", "U1.3"],
        "GONE": ["C2.1"],
    }
    after = {
        "A": ["R1.1", "U1.1", "U1.2"],
        "B": ["R1.2"],
        "NEW": ["C1.1", "U1.3"],
        "ADDED": ["C3.1"],
    }
    d = netlist_diff(before, after)
    assert not d["same"]
    assert d["renamed"] == [{"from": "OLD", "to": "NEW"}]
    assert d["moved"] == [{"pin": "U1.2", "from": "B", "to": "A"}]
    assert {c["net"] for c in d["changed"]} == {"A", "B"}
    assert d["added"] == ["ADDED"] and d["removed"] == ["GONE"]
    assert d["connected"] == ["C3.1"] and d["disconnected"] == ["C2.1"]


def test_same_netlist():
    n = nets_from_nodes([("R1", "1", "", "A"), ("U1", "3", "IN", "A")])
    assert n == {"A": ["R1.1", "U1.3"]}
    assert netlist_diff(n, n)["same"]


# --- the netlist tool keeps a baseline -------------------------------------


class _Bridge:
    def __init__(self):
        self.pins = [
            {"component": "R1", "pin": "1", "net": "A"},
            {"component": "U1", "pin": "1", "net": "A"},
        ]

    async def send_command_async(self, command, params=None, timeout=None):
        if command == "project.get_focused":
            return {"project_path": r"C:\p\Board.PrjPcb"}
        assert command == "project.get_nets"
        return {"pins": list(self.pins)}


def test_compare_netlist_saves_then_compares(monkeypatch, tmp_path):
    from eda_agent.tools import board_checks as mod

    bridge = _Bridge()
    monkeypatch.setattr("eda_agent.bridge.altium_bridge._factory", lambda: bridge)
    monkeypatch.setattr(mod, "_baseline_path", lambda project: tmp_path / "b.json")
    tools = {}

    _Mcp = fake_mcp_into(tools)

    mod.register_board_check_tools(_Mcp())
    first = asyncio.run(tools["proj_compare_netlist"]())
    assert first["saved"] and "same" not in first
    bridge.pins.append({"component": "C1", "pin": "2", "net": "A"})
    second = asyncio.run(tools["proj_compare_netlist"]())
    assert second["saved"] is False
    assert second["changed"] == [{"net": "A", "gained": ["C1.2"], "lost": []}]
    assert json.loads((tmp_path / "b.json").read_text())["nets"] == {"A": ["R1.1", "U1.1"]}


def test_board_tools_want_one_source():
    from eda_agent.tools import board_checks as mod

    board, reply = asyncio.run(mod._board("", ""))
    assert board is None and reply["ok"] is False
