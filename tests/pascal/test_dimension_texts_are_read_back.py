# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe
"""A dimension's text written through the generic layer is read back.

Altium keeps its own diameter sign as the prefix of a radial- or
linear-diameter dimension: the assignment is taken without a word and the
prefix does not change. PCBSetExtra returned 1 all the same, so
obj_modify answered matched 1 for a write that never happened. The three
text members are now read back, and a value Altium did not keep is
refused (-1), which the modify reports as failed.
"""

from __future__ import annotations

import re

from tests.pascal_source import load
from tests.support import REPO

_GEN = REPO / "scripts" / "altium" / "PCBGeneric.pas"
_TEXTS = ("TextFormat", "TextPrefix", "TextSuffix")


def _dimension_branch():
    body = load(_GEN, minimum=20)["PCBSetExtra"]
    start = body.index("Owner = 4 Then")
    return body[start : body.index("Owner = 5 Then", start)]


def _member(member):
    branch = _dimension_branch()
    m = re.search(rf"PropName = '{member}' Then\s*Begin(.*?)End\s*Else", branch, re.DOTALL)
    assert m, f"{member} is not written in a Begin ... End block of its own"
    return m.group(1)


def test_each_text_is_written_then_read_back():
    for member in _TEXTS:
        block = _member(member)
        write = block.index(f"Dim.{member} := Value;")
        check = block.index(f"If Dim.{member} <> Value Then")
        assert write < check, member


def test_a_value_altium_did_not_keep_is_refused():
    for member in _TEXTS:
        block = _member(member)
        after = block[block.index(f"If Dim.{member} <> Value Then") :]
        assert re.search(r"Result := -1;\s*Exit;", after), member


def test_the_numbers_are_still_written_as_before():
    branch = _dimension_branch()
    assert "If PropName = 'TextHeight' Then Dim.TextHeight := MilsToCoordF(F)" in branch
    assert "Else If PropName = 'ArrowSize' Then Dim.ArrowSize := MilsToCoordF(F)" in branch
