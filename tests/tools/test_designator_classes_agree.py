# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The audit's designator classifier, pinned on the prefixes that matter.

The audit once tried a small multi-letter map and then fell back to the
FIRST LETTER, which classifies LED as an inductor, TVS as a transformer
and SW as a resistor. It now matches the whole letter prefix against one
table, and the cases that were wrong are pinned here.
"""

from __future__ import annotations

import pytest

from eda_agent.tools.audit import _component_class_from_designator


@pytest.mark.parametrize(
    "designator,expected",
    [
        ("A1", "ic"),
        ("CN1", "connector"),
        ("SW1", "connector"),
        ("S1", "connector"),
        ("LED1", "semi"),
        ("T1", "semi"),
        ("VR1", "semi"),
        ("TVS1", "semi"),
        ("Y1", "passive"),
        ("XTAL1", "passive"),
    ],
)
def test_the_previously_wrong_ones(designator, expected):
    assert _component_class_from_designator(designator) == expected


@pytest.mark.parametrize("designator", ["", "1", "?", "123", None])
def test_nothing_classifiable_is_other_rather_than_a_crash(designator):
    assert _component_class_from_designator(designator) == "other"


def test_a_multi_letter_prefix_beats_its_first_letter():
    """The property the first-letter fallback could not have.

    LED is a semiconductor although L alone is an inductor; TVS is a
    semiconductor although T alone is one too but S is a connector.
    """
    assert _component_class_from_designator("L1") == "passive"
    assert _component_class_from_designator("LED1") == "semi"
    assert _component_class_from_designator("S1") == "connector"
    assert _component_class_from_designator("TVS1") == "semi"


def test_case_and_suffix_do_not_matter():
    for des in ("ic1", "IC1", "Ic12", "IC_3", "IC99A"):
        assert _component_class_from_designator(des) == "ic", des
