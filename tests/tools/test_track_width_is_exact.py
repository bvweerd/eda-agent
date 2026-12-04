# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A track's width goes to the script to a fraction of a mil.

Sizes parsed with StrToIntDef came back as its DEFAULT for "47.244";
the script reads them as Doubles.
"""

from __future__ import annotations

import re

import pytest

from tests.support import REPO

SCRIPTS = REPO / "scripts" / "altium"


def _routine(name: str) -> str:
    code = (SCRIPTS / "PCB.pas").read_text(encoding="utf-8", errors="replace")
    start = re.search(rf"(?m)^Function {name}\(", code)
    end = re.search(r"(?m)^End;", code[start.start() :])
    return code[start.start() : start.start() + end.end()]


@pytest.mark.parametrize(
    "name,var,param",
    [
        ("PCB_PlaceTrack", "TWidth", "WidthStr"),
    ],
)
def test_the_script_reads_and_writes_fractions(name, var, param):
    body = _routine(name)
    assert re.search(rf"\b{var}\s*,?[^;]*:\s*Double;", body) or re.search(
        rf"\b{var}\b[^;:]*:\s*Double", body
    ), f"{var} is not a Double"
    assert f"StrToFloatDef({param}" in body
    assert f"StrToIntDef({param}" not in body
    assert f"MilsToCoordF({var})" in body
    assert f"IntToStr({var})" not in body
