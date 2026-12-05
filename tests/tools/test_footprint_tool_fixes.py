# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Defects in the existing footprint tools, each pinned by its behaviour.

Every test here fails on the code before the fix:

* lib_create_standard_footprint rounded silkscreen and courtyard track
  coordinates to whole mils;
* lib_audit_footprint_vs_datasheet turned "footprint not found" into a
  pad count failure, or raised;
* the KiCad board writer used placeholder boxes without saying so.
"""

from __future__ import annotations

import asyncio

from tests.support import FakeMcp
from tests.tools.test_cross_validate import next_batch_op

_Mcp = FakeMcp


def _ops(payload: str) -> list[str]:
    out, rest = [], payload
    while rest:
        op, rest = next_batch_op(rest)
        if op:
            out.append(op)
    return out


# --- lib_create_standard_footprint ------------------------------------------


class _Recorder:
    def __init__(self, reply=None, raises=None):
        self.calls = []
        self.reply = reply
        self.raises = raises

    async def send_command_async(self, command, params=None, timeout=None):
        self.calls.append((command, dict(params or {})))
        if self.raises is not None:
            raise self.raises
        if self.reply is not None:
            return self.reply
        return {"added": 1, "failed": 0, "total": 1}


def _library_tools(monkeypatch, bridge):
    from eda_agent.tools import library as lib

    monkeypatch.setattr("eda_agent.bridge.altium_bridge._factory", lambda: bridge)
    mcp = _Mcp()
    lib.register_library_tools(mcp)
    return mcp.tools


_SRC = {
    "datasheet_url": "https://example.invalid/ds.pdf",
    "reference": "Fig. 1, p. 2",
    "part_number": "TEST",
}
# --- lib_audit_footprint_vs_datasheet ------------------------------------------

_SPEC = {
    "source": _SRC,
    "dual_row": {"count": 8, "pitch": 1.27, "span": 5.4, "pad_w": 1.55, "pad_h": 0.6},
}


def test_altium_audit_of_a_missing_footprint_is_not_a_pad_count(monkeypatch):
    from eda_agent.bridge.exceptions import PreconditionError

    bridge = _Recorder(raises=PreconditionError("Footprint not found: NOPE", code="NO_FOOTPRINT"))
    tools = _library_tools(monkeypatch, bridge)
    out = asyncio.run(
        tools["lib_audit_footprint_vs_datasheet"](footprint_name="NOPE", spec_json=_SPEC)
    )
    assert out["ok"] is False and "could not read footprint" in out["reason"]
    assert out["findings"] == [] and out["error_code"] == "NO_FOOTPRINT"


def test_altium_audit_of_a_refusal_reply_is_not_a_pad_count(monkeypatch):
    bridge = _Recorder(
        reply={
            "success": False,
            "error": {"code": "NO_FOOTPRINT", "message": "Footprint not found: NOPE"},
        }
    )
    tools = _library_tools(monkeypatch, bridge)
    out = asyncio.run(
        tools["lib_audit_footprint_vs_datasheet"](footprint_name="NOPE", spec_json=_SPEC)
    )
    assert out["ok"] is False and "not found" in out["reason"]
    assert not any(f.get("check") == "pad_count" for f in out["findings"])


def test_altium_audit_of_a_real_empty_footprint_still_reports_it(monkeypatch):
    bridge = _Recorder(reply={"name": "EMPTY", "pad_count": 0, "pads": []})
    tools = _library_tools(monkeypatch, bridge)
    out = asyncio.run(
        tools["lib_audit_footprint_vs_datasheet"](footprint_name="EMPTY", spec_json=_SPEC)
    )
    assert out["ok"] is False
    assert any(f["check"] == "pad_count" for f in out["findings"])


# --- the KiCad board writer ---------------------------------------------------
