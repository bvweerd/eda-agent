# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A board iterator over components looks on every layer.

A rigid-flex board can place parts on an inner signal layer. An iterator
filtered to the top and bottom layers misses them: the layout replicator
then found no internal net for a channel whose parts sat on an inner layer,
and could take a shared net for an internal one.
"""

from __future__ import annotations

import re

from tests.support import REPO

_DIR = REPO / "scripts" / "altium"
_UNITS = sorted(p for p in _DIR.glob("*.pas") if p.name != "Altium_MCP.pas")


def _no_component_iterator_is_held_to_the_outer_layers_case(unit):
    text = unit.read_text(encoding="utf-8-sig")
    for m in re.finditer(r"AddFilter_ObjectSet\(MkSet\(eComponentObject\)\);", text):
        nxt = text[m.end() : m.end() + 200]
        assert "AddFilter_LayerSet(MkSet(eTopLayer, eBottomLayer))" not in nxt, (
            unit.name,
            text.count("\n", 0, m.start()) + 1,
        )


def test_no_component_iterator_is_held_to_the_outer_layers():
    """Every case below: every case, one test.

    The cases that fail are all listed in the failure."""
    failed = []
    for _i, _v0 in enumerate(list(_UNITS)):
        if hasattr(_v0, "marks"):
            _v0 = _v0.values[0]
        unit = _v0
        try:
            _no_component_iterator_is_held_to_the_outer_layers_case(unit=unit)
        except AssertionError as exc:
            failed.append(f"unit={unit!r}: {exc}")
    assert not failed, f"{len(failed)} case(s) failed:\n" + "\n".join(failed)


def test_the_replicator_classifies_nets_on_every_layer():
    text = (_DIR / "PCB.pas").read_text(encoding="utf-8-sig")
    body = text[text.index("Function PCB_ReplicateLayout(") :]
    body = body[: body.index("{ 5. Replicate")]
    at = body.index("AddFilter_ObjectSet(MkSet(eComponentObject));")
    assert "AddFilter_IPCB_LayerSet(LayerSet.AllLayers);" in body[at : at + 300]
