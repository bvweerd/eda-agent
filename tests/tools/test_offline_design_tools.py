# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The design tools registered on EasyEDA must never need Altium.

The tools that BUILD and check a plan are not Altium's, and on EasyEDA
a plan is drawn with easyeda_emit_template.

Which ones are safe is MEASURED here, not judged by name, because the
names do not tell you: a tool can read like pure computation over a plan
and still reach the bridge, catching the failure and returning a
degraded answer. On a backend with no Altium it would quietly report
less than it appears to, and nothing would say so.

A static scan cannot answer this either. Every one of these tools looks
bridge-free in its own source; the call is one or two modules down,
behind a late import.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest

from eda_agent.tools import OFFLINE_DESIGN_TOOLS
from tests.support import fake_mcp_into


class _Tripwire(Exception):
    pass


def _plan_json() -> str:
    import json

    return json.dumps({
        "spec": "a divider", "summary": "two resistors",
        "sheets": [{"name": "main"}],
        "parts": [
            {"refdes": "R1", "lib_ref": "RES", "value": "10k",
             "mpn": "M1", "footprint": "0603", "datasheet_url": "u"},
            {"refdes": "R2", "lib_ref": "RES", "value": "1k",
             "mpn": "M2", "footprint": "0603", "datasheet_url": "u"},
        ],
        "nets": [{"name": "MID", "pins": [{"refdes": "R1", "pin": "2"},
                                          {"refdes": "R2", "pin": "1"}]}],
    })


def _arguments_for(fn) -> dict:
    """Plausible values for every required parameter.

    Only required ones: the point is to reach the tool's body, not to
    exercise every branch.
    """
    out = {}
    for name, param in inspect.signature(fn).parameters.items():
        if param.default is not inspect.Parameter.empty:
            continue
        if "plan" in name:
            out[name] = _plan_json()
        elif "operations" in name:
            out[name] = []
        elif "path" in name:
            out[name] = "C:/nonexistent/x"
        else:
            out[name] = ""
    return out


@pytest.fixture
def design_tools(monkeypatch):
    """Every design tool, with the Altium bridge replaced by a tripwire."""

    hits: list[str] = []

    def _no_bridge(*args, **kwargs):
        hits.append("bridge")
        raise _Tripwire("touched the Altium bridge")

    monkeypatch.setattr("eda_agent.bridge.altium_bridge._factory", _no_bridge)
    monkeypatch.setattr("eda_agent.bridge.altium_bridge._factory", _no_bridge)

    captured: dict = {}

    _Mcp = fake_mcp_into(captured)

    from eda_agent.tools.design import register_design_tools

    register_design_tools(_Mcp())
    return captured, hits


@pytest.mark.parametrize("name", ["design_datasheet_checklist"])
def test_an_offline_review_tool_never_reaches_the_altium_bridge(
        name, monkeypatch):
    """The review half of the same rule.

    design_datasheet_checklist returns a constant rule table. The
    datasheet discipline is about how a part is verified, not about
    which editor is open, so withholding it from a backend taught
    nothing except that the rules were Altium's. They are not.
    """
    from eda_agent.tools import OFFLINE_REVIEW_TOOLS
    from eda_agent.tools.review import register_review_tools

    assert name in OFFLINE_REVIEW_TOOLS

    hits: list[str] = []

    def _no_bridge(*args, **kwargs):
        hits.append("bridge")
        raise _Tripwire("touched the Altium bridge")

    monkeypatch.setattr("eda_agent.bridge.altium_bridge._factory", _no_bridge)
    monkeypatch.setattr("eda_agent.bridge.altium_bridge._factory", _no_bridge)

    captured: dict = {}

    _Mcp = fake_mcp_into(captured)

    register_review_tools(_Mcp())
    result = asyncio.run(captured[name](**_arguments_for(captured[name])))

    assert not hits, (
        f"{name} is registered on the EasyEDA and KiCad backends and "
        f"reaches the Altium bridge")
    assert result.get("datasheet_rules"), (
        f"{name} answered without the rules it exists to return")


def test_the_offline_review_tool_is_actually_on_those_backends():
    """Registration, not just purity: the list is only worth having if
    the backends really get the tool."""
    from eda_agent.tools import register_backend

    for backend in ("easyeda", "kicad"):
        captured: dict = {}

        _Mcp = fake_mcp_into(captured)

        register_backend(_Mcp(), backend)
        assert "design_datasheet_checklist" in captured, (
            f"the {backend} backend does not register the datasheet "
            f"checklist, so OFFLINE_REVIEW_TOOLS is inert")


def _the_tool_never_reaches_the_altium_bridge_case(name, design_tools):
    """Registered on EasyEDA, so reaching for Altium is a defect.

    Not "does not raise": a tool that reaches the bridge and CATCHES the
    failure returns a result and looks fine. What is checked is whether
    the bridge was touched at all.
    """
    captured, hits = design_tools

    fn = captured.get(name)
    assert fn is not None, (
        f"{name} is registered on the EasyEDA backend but no longer "
        f"exists; it would drop off that backend silently")

    before = len(hits)
    try:
        asyncio.run(fn(**_arguments_for(fn)))
    except _Tripwire:
        pass
    except Exception:  # noqa: BLE001 - only whether the bridge was reached matters
        # A tool refusing the stand-in arguments is fine. The question
        # is only whether it went looking for Altium.
        pass

    assert len(hits) == before, (
        f"{name} is registered on the EasyEDA backend and reaches the "
        f"Altium bridge. On a machine with no Altium it answers with a "
        f"degraded result rather than an error, so nothing reports it.")


def test_the_tool_never_reaches_the_altium_bridge(design_tools):
    """Registered on EasyEDA, so reaching for Altium is a defect: every case, one test.

    The cases that fail are all listed in the failure."""
    failed = []
    for _i, _v0 in enumerate(list(OFFLINE_DESIGN_TOOLS)):
        if hasattr(_v0, 'marks'):
            _v0 = _v0.values[0]
        name = _v0
        try:
            _the_tool_never_reaches_the_altium_bridge_case(name=name, design_tools=design_tools)
        except AssertionError as exc:
            failed.append(f"name={name!r}: {exc}")
    assert not failed, f"{len(failed)} case(s) failed:\n" + "\n".join(failed)


#: Excluded from the sweep below because invoking it starts work that
#: outlives the test rather than answering: the job runs in the
#: background and the tool returns its id.
_NOT_PROBED = ("design_job_start",)


def _design_tool_names() -> list[str]:
    from eda_agent.tools.design import register_design_tools
    from eda_agent.tools.registry import ToolRegistry

    registry = ToolRegistry()
    register_design_tools(registry)
    return sorted(t.name for t in asyncio.run(registry.list_tools()))


def _offline_claimed() -> list[str]:
    """Design tools the published metadata calls offline."""
    from eda_agent.catalog.metadata import maturity_of

    return [n for n in _design_tool_names()
            if maturity_of(n) == "offline" and n not in _NOT_PROBED]


def _a_tool_published_as_offline_does_not_reach_the_bridge_case(
        name, design_tools, tmp_path):
    """The maturity in docs/TOOL_REFERENCE.md is a claim about the code.

    "offline" is what somebody filters on to find the tools that work
    with no Altium running. It is DERIVED: every design_ tool is offline
    unless it is named in _DESIGN_BRIDGE, so a new bridge-backed tool is
    published as offline by default and nothing says otherwise. Three
    were, including one whose own test file already described it as
    reaching the bridge.

    ARGUMENTS THAT GET PAST THE FRONT DOOR. A tool handed a path that
    does not exist refuses before it resolves anything, which measures
    nothing; that is a false clean, not a pass. The project below has
    the canvas snapshot the sheet-reading tools ask for first.
    """
    captured, hits = design_tools

    project = tmp_path / "p.PrjPcb"
    project.write_text("", encoding="utf-8")
    (tmp_path / "p.canvas.json").write_text(
        '{"plan": {}, "canvas": {"instances": [{"refdes": "R1", '
        '"lib_path": "LIB.SchLib", "lib_ref": "RES", "x": 1000, '
        '"y": 1000, "rotation": 0}]}}', encoding="utf-8")

    fn = captured[name]
    args = _arguments_for(fn)
    for arg_name in list(args):
        if "path" in arg_name:
            args[arg_name] = str(project)

    before = len(hits)
    try:
        asyncio.run(fn(**args))
    except _Tripwire:
        pass
    except Exception:  # noqa: BLE001 - only whether the bridge was reached matters
        pass

    assert len(hits) == before, (
        f"{name} is published as offline in docs/TOOL_REFERENCE.md and "
        f"reaches the Altium bridge. Add it to _DESIGN_BRIDGE in "
        f"catalog/metadata.py so it publishes as live_only.")


def test_a_tool_published_as_offline_does_not_reach_the_bridge(design_tools, tmp_path):
    """The maturity in docs/TOOL_REFERENCE.md is a claim about the code: every case, one test.

    The cases that fail are all listed in the failure."""
    _base_tmp = tmp_path
    failed = []
    for _i, _v0 in enumerate(list(_offline_claimed())):
        if hasattr(_v0, 'marks'):
            _v0 = _v0.values[0]
        name = _v0
        tmp_path = _base_tmp / f"case{_i}"
        tmp_path.mkdir()
        try:
            _a_tool_published_as_offline_does_not_reach_the_bridge_case(name=name, design_tools=design_tools, tmp_path=tmp_path)
        except AssertionError as exc:
            failed.append(f"name={name!r}: {exc}")
    assert not failed, f"{len(failed)} case(s) failed:\n" + "\n".join(failed)


def test_the_sweep_actually_reaches_a_tool_that_reads_the_sheet():
    """A sweep over a set that excludes the risky cases proves nothing
    if it also excludes every case worth checking."""
    from eda_agent.catalog.metadata import maturity_of

    for name in ("design_plan_from_sheet",):
        assert name in _design_tool_names()
        assert maturity_of(name) == "live_only", (
            f"{name} reaches the bridge; publishing it as offline tells "
            f"a caller it works with no Altium running")


def test_easyeda_draws_with_its_own_template_tools():
    """Altium's template drawer emits Altium bridge commands and must not
    be offered on EasyEDA; EasyEDA's own template tools are there, with
    the plan-building half of the design family."""
    from eda_agent.tools import register_backend
    from eda_agent.tools.registry import ToolRegistry

    registry = ToolRegistry()
    register_backend(registry, "easyeda", "full")

    assert "sch_draw_template" not in registry.names
    assert "design_plan_from_sheet" not in registry.names, (
        "design_plan_from_sheet reads a live Altium sheet")
    assert {"easyeda_emit_template", "easyeda_emit_template_connections",
            "design_validate_plan"} <= set(registry.names)
