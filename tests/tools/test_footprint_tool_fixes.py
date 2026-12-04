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
from tests.tools.test_cross_validate import get_batch_field, next_batch_op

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


def test_standard_footprint_tracks_keep_fractional_mils(monkeypatch):
    from eda_agent.design.footprint_gen import generate_footprint

    bridge = _Recorder()
    tools = _library_tools(monkeypatch, bridge)
    kw = {
        "pitch": 59.055,
        "pad_w": 31.496,
        "pad_h": 39.37,
        "body_w": 78.74,
        "body_h": 49.213,
        "courtyard": 9.843,
    }
    asyncio.run(
        tools["lib_create_standard_footprint"](name="R_1206", family="chip", pin_count=2, **kw)
    )
    tracks = next(p for c, p in bridge.calls if c == "library.add_footprint_tracks")["tracks"]
    sent = [
        {k: float(get_batch_field(op, k)) for k in ("x1", "y1", "x2", "y2", "width")}
        for op in _ops(tracks)
    ]
    geom = generate_footprint("chip", 2, **kw)
    want = [{k: float(t[k]) for k in ("x1", "y1", "x2", "y2", "width")} for t in geom.all_tracks()]
    assert sent == want
    assert any(v["x1"] != round(v["x1"]) for v in sent), "every edge was rounded to a whole mil"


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


def test_build_pcb_reports_only_the_boxes():
    from eda_agent.core.kicad_footprint import build_footprint
    from eda_agent.core.kicad_pcb import build_pcb

    mod = build_footprint(
        "R",
        [
            {"number": "1", "x_mm": -0.8, "y_mm": 0, "w_mm": 0.9, "h_mm": 0.95},
            {"number": "2", "x_mm": 0.8, "y_mm": 0, "w_mm": 0.9, "h_mm": 0.95},
        ],
    )
    boxes: list[str] = []
    build_pcb(
        [{"refdes": "R1"}, {"refdes": "R2"}],
        [{"name": "A", "nodes": [{"refdes": "R1", "pin": "1"}, {"refdes": "R2", "pin": "1"}]}],
        mod_texts={"R1": mod},
        placeholders=boxes,
    )
    assert boxes == ["R2"]


def test_standard_footprint_courtyard_goes_on_the_courtyard_layer(monkeypatch):
    # #302: the courtyard went on Mechanical1 as plain tracks and the
    # renderer found no layer of the Courtyard kind.
    class Bridge(_Recorder):
        async def send_command_async(self, command, params=None, timeout=None):
            if command == "library.get_mech_layers":
                self.calls.append((command, dict(params or {})))
                return {
                    "layers": [
                        {"layer": "Mechanical15", "name": "Courtyard", "kind": "Courtyard Top"}
                    ]
                }
            return await super().send_command_async(command, params, timeout)

    bridge = Bridge()
    tools = _library_tools(monkeypatch, bridge)
    out = asyncio.run(
        tools["lib_create_standard_footprint"](
            name="SON",
            family="dual",
            pin_count=8,
            pitch=25.6,
            pad_w=30,
            pad_h=12,
            row_span=110,
            body_w=118,
            body_h=118,
        )
    )
    tracks = next(p for c, p in bridge.calls if c == "library.add_footprint_tracks")["tracks"]
    layers = [get_batch_field(op, "layer") for op in _ops(tracks)]
    assert layers.count("Mechanical15") == 4 and "Mechanical1" not in layers
    assert out["courtyard_layer"] == "Mechanical15"
