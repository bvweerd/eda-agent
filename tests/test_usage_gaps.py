# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""usage --gaps splits the wall clock into server time and time between calls."""

from __future__ import annotations

import json
from datetime import date

from eda_agent.diag import usage


def test_gaps_between_calls_and_idle(tmp_path):
    rows = [  # t is each call's end, ms its length
        {"t": 1000.0, "tool": "a", "session": "s", "ms": 2000, "out": 10},
        {"t": 1030.0, "tool": "b", "session": "s", "ms": 5000, "out": 9000},   # 25 s gap
        {"t": 1040.0, "tool": "c", "session": "s", "ms": 1000, "out": 5},      # 9 s gap
        {"t": 5000.0, "tool": "d", "session": "s", "ms": 1000, "out": 5},      # idle
        {"t": 1001.0, "tool": "x", "session": "other", "ms": 500, "out": 1},
    ]
    (tmp_path / f"{date.today().isoformat()}.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    g = usage.gaps(1, where=tmp_path)
    assert g["calls"] == 5
    assert g["in_server_s"] == 9.5
    assert g["between_calls_s"] == 34.0
    assert g["idle_s"] > 3000
    top = g["longest_gaps"][0]
    assert (top["after"], top["before"], top["gap_s"]) == ("a", "b", 25.0)
