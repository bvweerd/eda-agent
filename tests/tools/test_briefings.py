# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""What to know before working on one kind of document: tool_guide's
briefing for a document_kind given with no task.

The server instructions keep only what applies to every document; each
kind's own rules are here, so the instructions have room under what a
client keeps.
"""

from __future__ import annotations

import itertools

import pytest

from eda_agent.briefings import KINDS, briefing
from eda_agent.server import build_server_instructions
from eda_agent.tools.guidance import DOCUMENT_KINDS, guidance_for
from tests.tools.test_server_instructions import _SURFACES, _tools_named


def _every_kind_has_an_altium_briefing_and_tool_guide_takes_it_case(kind):
    assert briefing(kind, "altium").strip()
    assert kind in DOCUMENT_KINDS


def test_every_kind_has_an_altium_briefing_and_tool_guide_takes_it():
    """Every case below: every case, one test.

    The cases that fail are all listed in the failure."""
    failed = []
    for _i, _v0 in enumerate(list(KINDS)):
        if hasattr(_v0, 'marks'):
            _v0 = _v0.values[0]
        kind = _v0
        try:
            _every_kind_has_an_altium_briefing_and_tool_guide_takes_it_case(kind=kind)
        except AssertionError as exc:
            failed.append(f"kind={kind!r}: {exc}")
    assert not failed, f"{len(failed)} case(s) failed:\n" + "\n".join(failed)


def test_library_gives_both_libraries():
    both = briefing("library", "altium")
    assert briefing("pcblib", "altium") in both and briefing("schlib", "altium") in both


def _every_tool_a_briefing_names_exists_on_its_backend_case(kind, backend):
    for name in _tools_named(briefing(kind, backend)):
        assert name in _SURFACES[backend], (
            f"the {backend} {kind} briefing names {name!r}, which that backend "
            f"does not register")


def test_every_tool_a_briefing_names_exists_on_its_backend():
    """Every case below: every case, one test.

    The cases that fail are all listed in the failure."""
    failed = []
    for _i, (_v0, _v1) in enumerate(itertools.product(list(['altium', 'kicad', 'easyeda']), list(KINDS))):
        if hasattr(_v0, 'marks'):
            _v0 = _v0.values[0]
        if hasattr(_v1, 'marks'):
            _v1 = _v1.values[0]
        backend = _v0
        kind = _v1
        try:
            _every_tool_a_briefing_names_exists_on_its_backend_case(kind=kind, backend=backend)
        except AssertionError as exc:
            failed.append(f"backend={backend!r} kind={kind!r}: {exc}")
    assert not failed, f"{len(failed)} case(s) failed:\n" + "\n".join(failed)


def test_a_kind_with_no_task_returns_its_briefing_and_recipe_titles():
    got = guidance_for("", "board")
    assert got["briefing"] == briefing("board", "altium")
    assert got["recipe_titles"] and all(isinstance(t, str) for t in got["recipe_titles"])
    assert "recipes" not in got


def test_a_task_still_gets_recipes_in_full():
    got = guidance_for("delete silkscreen from a footprint", "pcblib")
    assert got["recipes"] and "briefing" not in got


def test_a_library_recipe_answers_either_library():
    titles = guidance_for("", "pcblib")["recipe_titles"]
    assert "Delete primitives inside a footprint" in titles
    assert set(titles) <= set(guidance_for("", "library")["recipe_titles"])


def test_the_briefing_follows_the_backend_asked_or_the_servers():
    assert "easyeda_emit_template" in guidance_for("", "schematic", "easyeda")["briefing"]
    assert "sch_draw_template" in guidance_for(
        "", "schematic", server_backend="altium")["briefing"]
    assert guidance_for("", "board", "kicad")["briefing"] == ""


@pytest.mark.parametrize("backend", ["altium", "both", "easyeda", "kicad"])
def test_the_preamble_points_at_the_briefings_only_where_there_are_some(backend):
    text = build_server_instructions("full", backend)
    kinds = [k for k in KINDS if briefing(k, backend)]
    assert ("document_kind and no task" in text) is bool(kinds)
    for k in kinds:
        assert k in text
