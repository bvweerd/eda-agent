# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Matching one channel's parts to another's."""

from __future__ import annotations

from eda_agent.layout.channel_match import match_channels
from eda_agent.layout.model import Component, LayoutBoard, Pad


def _channel(board, ref, dx, names, order=None):
    """An op-amp stage: U (SOIC8), feedback R, input R, two identical caps
    on the supply. ``names`` gives the designators; ``order`` reorders the
    caps' places to check the tie-break by position."""
    u, rf, ri, c1, c2 = names
    n = f"{ref}_"
    board.components += [
        Component(u, "SOIC8", dx, 0, comment="OPA"),
        Component(rf, "0603", dx + 100, 50, comment="10k"),
        Component(ri, "0603", dx - 100, 50, comment="10k"),
        Component(c1, "0603", dx - 50, -100, comment="100n"),
        Component(c2, "0603", dx + 50, -100, comment="100n"),
    ]
    caps = [(c1, dx - 50), (c2, dx + 50)] if order is None else order
    board.pads += [
        Pad(u, "1", dx, 0, n + "OUT"),
        Pad(u, "2", dx, 0, n + "INN"),
        Pad(u, "3", dx, 0, n + "INP"),
        Pad(u, "4", dx, 0, "GND"),
        Pad(u, "8", dx, 0, "VCC"),
        Pad(rf, "1", dx + 100, 50, n + "OUT"),
        Pad(rf, "2", dx + 100, 50, n + "INN"),
        Pad(ri, "1", dx - 100, 50, n + "INN"),
        Pad(ri, "2", dx - 100, 50, n + "IN"),
    ]
    for c, x in caps:
        board.pads += [Pad(c, "1", x, -100, "VCC"), Pad(c, "2", x, -100, "GND")]


def test_two_channels_match_by_circuit_not_by_name():
    b = LayoutBoard()
    _channel(b, "A", 0, ["U1", "R1", "R2", "C1", "C2"])
    # Channel B numbered differently, with feedback and input R swapped in number.
    _channel(b, "B", 1000, ["U7", "R9", "R8", "C5", "C6"])
    r = match_channels(b, ["U1", "R1", "R2", "C1", "C2"], ["U7", "R8", "R9", "C5", "C6"])
    assert r["mapping"] == {"U1": "U7", "R1": "R9", "R2": "R8", "C1": "C5", "C2": "C6"}
    assert r["unmatched_source"] == [] and r["ambiguous"] == []
    assert r["turn_deg"] == 0.0


def test_identical_caps_are_matched_by_place():
    b = LayoutBoard()
    _channel(b, "A", 0, ["U1", "R1", "R2", "C1", "C2"])
    _channel(b, "B", 1000, ["U7", "R9", "R8", "C6", "C5"])  # C6 on the left now
    r = match_channels(b, ["U1", "R1", "R2", "C1", "C2"], ["U7", "R8", "R9", "C5", "C6"])
    assert r["mapping"]["C1"] == "C6" and r["mapping"]["C2"] == "C5"


def test_missing_and_unmatched_are_named():
    b = LayoutBoard()
    _channel(b, "A", 0, ["U1", "R1", "R2", "C1", "C2"])
    _channel(b, "B", 1000, ["U7", "R9", "R8", "C5", "C6"])
    r = match_channels(b, ["U1", "R1", "R2", "C1", "C2", "X9"], ["U7", "R8", "R9", "C5"])
    assert r["missing"] == ["X9"]
    assert r["unmatched_source"] == ["C2"]
