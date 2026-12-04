# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Every tool tool_guide names must exist.

The guide exists because capabilities were reported absent when they
were present. A guide that sends a caller to a renamed or deleted tool
reproduces that failure with more confidence behind it, which is worse
than having no guide.

So the names are checked against the live surface, not
against a list written next to them. The ``avoid`` entries are checked
too: they are the half a caller reaches for first, and an ``avoid`` that
names nothing real teaches a distinction that no longer exists.
"""

from __future__ import annotations

import asyncio

import pytest

from eda_agent.tools.guidance import _NOT_POSSIBLE, _RECIPES, DOCUMENT_KINDS, guidance_for


def _surface() -> set[str]:
    from eda_agent.tools import register_tools
    from eda_agent.tools.registry import ToolRegistry

    registry = ToolRegistry()
    register_tools(registry)
    # Members of a family tool count: tool_guide's reply says how to
    # reach each one (its ``reach``).
    return ({t.name for t in asyncio.run(registry.list_tools())}
            | set(getattr(registry, "hidden", {}) or {}))


SURFACE = _surface()


def _entries():
    """(label, tool_name) for every tool the guide names."""
    for r in _RECIPES:
        for name in r["use"]:
            yield f"recipe {r['task']!r} use", name
        for entry in r["avoid"]:
            yield f"recipe {r['task']!r} avoid", entry[0]
    for d in _NOT_POSSIBLE:
        for name in d["do_instead"]:
            yield f"not_possible {d['capability']!r}", name


def test_the_surface_was_actually_enumerated():
    """A registry that returned nothing would make every check vacuous."""
    assert len(SURFACE) > 50
    assert "tool_guide" in SURFACE


def test_every_named_tool_exists():
    missing = [f"{label} names {name!r}"
               for label, name in sorted(set(_entries()))
               if name not in SURFACE]
    assert not missing, (
        "the guide sends callers to tools that do not exist:\n  "
        + "\n  ".join(missing))


def test_the_guide_names_at_least_one_tool():
    """Guards the check above against walking nothing."""
    assert len(set(_entries())) >= 10


def _recipe_problems(recipe) -> list[str]:
    task = recipe["task"]
    out = []
    if recipe["document_kind"] not in DOCUMENT_KINDS:
        out.append(f"{task}: document_kind {recipe['document_kind']!r}")
    if not recipe["use"]:
        out.append(f"{task} names no tool to use")
    if not recipe["note"].strip():
        out.append(f"{task} has no note")
    for entry in recipe["avoid"]:
        if not (isinstance(entry, tuple) and len(entry) == 2):
            out.append(f"{task}: avoid entry {entry!r} is not (tool, why)")
            continue
        if not entry[1].strip():
            out.append(f"{task}: avoid {entry[0]} gives no reason")
    return out


def test_every_recipe_is_well_formed():
    problems = [p for recipe in _RECIPES for p in _recipe_problems(recipe)]
    assert not problems, "\n".join(problems)


def test_an_unknown_document_kind_is_refused_not_ignored():
    out = guidance_for(task="anything", document_kind="footprint")
    assert out["ok"] is False
    assert "document_kind must be one of" in out["reason"]


def test_a_miss_says_so_rather_than_looking_like_a_verdict():
    """An empty result must not read as "the server cannot do this"."""
    out = guidance_for(task="calibrate the coffee machine")
    assert out["ok"] is True
    assert out["matched"] == 0
    assert "tool_catalog" in out["note"]


def test_the_library_delete_trap_is_reachable_from_the_mistake():
    """The recorded failure was reaching for obj_delete in a library.

    Searching the words someone uses while making that mistake has to
    surface the recipe, otherwise the guide only helps a caller who
    already knows the answer.
    """
    out = guidance_for(task="delete silkscreen from a footprint",
                       document_kind="library")
    assert out["matched"] >= 1
    tools = [t for r in out["recipes"] for t in r["use"]]
    assert "lib_delete_footprint_primitives" in tools
    avoided = [a["tool"] for r in out["recipes"] for a in r["avoid"]]
    assert "obj_delete" in avoided


def test_a_recipe_never_lists_a_tool_as_both_use_and_avoid():
    """Telling a caller to use and not use the same tool answers nothing.

    This happened: one recipe covered libraries and boards together, so
    it recommended the library tool and warned against it in the same
    reply. Splitting by document kind is what fixed it, and this keeps
    the two apart.
    """
    for r in _RECIPES:
        avoided = {e[0] for e in r["avoid"]}
        overlap = avoided & set(r["use"])
        assert not overlap, (
            f"{r['task']!r} both recommends and warns against "
            f"{sorted(overlap)}")


@pytest.mark.parametrize("task,document_kind,expected_tool", [
    # The four capability questions that were answered wrongly in
    # practice. Each must reach the recipe that answers IT, not merely
    # some recipe sharing a verb.
    ("write MECHKIND on a board", "board", "pcb_set_mech_layer_kind"),
    ("rename board mechanical layers", "board", "pcb_set_mech_layers"),
    ("library scoped primitive delete", "library",
     "lib_delete_footprint_primitives"),
    ("delete a component parameter", "library", "obj_delete"),
])
def test_the_questions_that_were_answered_wrongly(task, document_kind,
                                                  expected_tool):
    """Ranking, not first-match.

    'delete a component parameter' hits the footprint-primitive recipe
    on the word 'delete' alone. Returning that one first was a confident
    wrong answer, which is worse than no answer, so the BEST match has
    to come first rather than the earliest in the table.
    """
    out = guidance_for(task=task, document_kind=document_kind)
    assert out["recipes"], f"{task!r} matched nothing"
    assert expected_tool in out["recipes"][0]["use"], (
        f"{task!r} ranked {out['recipes'][0]['task']!r} first, which does "
        f"not name {expected_tool}")


@pytest.mark.parametrize("task,expected", [
    ("rename a pcb designator from a script",
     "Rename a PCB designator directly from a script"),
    ("apply an eco without a click", "Apply an ECO without a human click"),
])
def test_the_best_dead_end_comes_first(task, expected):
    out = guidance_for(task=task)
    assert out["not_possible"], f"{task!r} matched no dead end"
    assert out["not_possible"][0]["capability"] == expected, (
        f"{task!r} ranked {out['not_possible'][0]['capability']!r} first")


def test_no_dead_end_bundles_two_unrelated_capabilities():
    """Bundling gives an entry an unearned keyword surface.

    "Place thieving copper, or tune track length" was one entry, and it
    won queries belonging to neither half. Splitting it is what let the
    test-point entry rank for its own subject.
    """
    for d in _NOT_POSSIBLE:
        cap = d["capability"]
        assert ", or " not in cap, (
            f"{cap!r} covers two capabilities; split it so each ranks on "
            f"its own words")


def _every_dead_end_says_why_case(entry):
    """An impossibility with no reason invites re-investigation, which
    is the whole thing this list exists to stop."""
    assert entry["why"].strip()
    assert len(entry["why"]) > 40, (
        f"{entry['capability']!r} gives too thin a reason to be trusted")


def test_every_dead_end_says_why():
    """An impossibility with no reason invites re-investigation, which: every case, one test.

    The cases that fail are all listed in the failure."""
    failed = []
    for _i, _v0 in enumerate(list(_NOT_POSSIBLE)):
        if hasattr(_v0, 'marks'):
            _v0 = _v0.values[0]
        entry = _v0
        try:
            _every_dead_end_says_why_case(entry=entry)
        except AssertionError as exc:
            failed.append(f"entry={entry!r}: {exc}")
    assert not failed, f"{len(failed)} case(s) failed:\n" + "\n".join(failed)
