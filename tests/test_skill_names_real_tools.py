# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Every tool a skill names must exist.

A skill is static markdown the client loads as written, so a renamed or
retired tool goes on being prescribed until something checks it. This
started as two real defects in the autodesign skill: a liveness check
through `app_get_status`, which reads the process table rather than the
bridge, and a checkpoint prescribed where none existed.
"""

from __future__ import annotations

import re

from tests.support import REPO, registered_tool_names

_SKILLS = sorted((REPO / "skills")
                 .rglob("*.md"))

#: Prefixes that denote a tool rather than an ordinary underscored word.
_PREFIXES = ("design_", "app_", "proj_", "sch_", "pcb_", "lib_", "obj_",
             "audit_", "route_", "sim_", "part_")


def _named(text: str) -> set:
    """Tool-shaped names in backticks, minus the pipeline stage names.

    Stages are written in backticks too and look exactly like tools:
    ``sch_to_pcb`` carries a real tool prefix and is not a tool. This
    guard reported it as a phantom on its first run, which is the third
    time that trap has been sprung in this codebase, so the exclusion
    is taken from the canonical STAGES list rather than a local list
    that could drift away from it.
    """
    from eda_agent.design.session import STAGES

    return {n for n in re.findall(r"`([a-z][a-z0-9_]+)`", text)
            if n.startswith(_PREFIXES) and n not in set(STAGES)}


def test_there_are_skills_to_check():
    assert _SKILLS, "no skill files found; these guards check nothing"


def test_every_tool_a_skill_names_exists():
    everywhere = registered_tool_names()
    assert len(everywhere) > 400, (
        "the registration walk is broken and this guard would pass by "
        "checking nothing")
    unknown = {path.name: sorted(_named(path.read_text(encoding="utf-8")) - everywhere)
               for path in _SKILLS}
    unknown = {k: v for k, v in unknown.items() if v}
    assert not unknown, f"skills name tools that are not registered: {unknown}"


def test_the_liveness_check_is_a_ping_not_a_status_read():
    """The specific defect, stated as the property.

    `app_get_status` returns `running` from the process table and
    `attached` from a local boolean. A skill that treats either as
    "the bridge works" sends the agent into a run against an editor
    that may never answer.
    """
    autodesign = [p for p in _SKILLS if p.name == "SKILL.md"
                  and p.parent.name == "autodesign"]
    assert autodesign, "the autodesign skill moved; update this guard"
    text = autodesign[0].read_text(encoding="utf-8")

    assert "app_ping" in text, (
        "the skill no longer tells the agent to ping; a status read is "
        "not a liveness check")
    before = text.split("app_ping")[0]
    assert "app_get_status" not in before, (
        "app_get_status is presented as the liveness check again")
