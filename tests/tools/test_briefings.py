# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""What to know before working on one kind of document: tool_guide's
briefing for a document_kind given with no task.

The server instructions keep only what applies to every document; each
kind's own rules are here, so the instructions have room under what a
client keeps.
"""

from __future__ import annotations

from eda_agent.briefings import KINDS, briefing
from eda_agent.server import build_server_instructions
from eda_agent.tools.guidance import DOCUMENT_KINDS, guidance_for
from tests.support import registered_tool_names
from tests.tools.test_server_instructions import _tools_named


def test_every_kind_has_a_briefing_and_tool_guide_takes_it():
    for kind in KINDS:
        assert briefing(kind).strip(), kind
        assert kind in DOCUMENT_KINDS


def test_library_gives_both_libraries():
    both = briefing("library")
    assert briefing("pcblib") in both and briefing("schlib") in both


def test_every_tool_a_briefing_names_exists():
    surface = registered_tool_names()
    missing = {kind: sorted(_tools_named(briefing(kind)) - surface) for kind in KINDS}
    missing = {k: v for k, v in missing.items() if v}
    assert not missing, f"briefings name tools that are not registered: {missing}"


def test_a_kind_with_no_task_returns_its_briefing_and_recipe_titles():
    got = guidance_for("", "board")
    assert got["briefing"] == briefing("board")
    assert got["recipe_titles"] and all(isinstance(t, str) for t in got["recipe_titles"])
    assert "recipes" not in got


def test_a_task_still_gets_recipes_in_full():
    got = guidance_for("delete silkscreen from a footprint", "pcblib")
    assert got["recipes"] and "briefing" not in got


def test_a_library_recipe_answers_either_library():
    titles = guidance_for("", "pcblib")["recipe_titles"]
    assert "Delete primitives inside a footprint" in titles
    assert set(titles) <= set(guidance_for("", "library")["recipe_titles"])


def test_the_preamble_points_at_the_briefings():
    text = build_server_instructions("full")
    assert "document_kind and no task" in text
    for k in KINDS:
        assert k in text
