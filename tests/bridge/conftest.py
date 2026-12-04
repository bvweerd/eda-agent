# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""``rig``: the real poll loop on an empty workspace, the Win32 side faked."""

import pytest

import eda_agent.bridge.altium_bridge as ab
from eda_agent.bridge import script_crash
from eda_agent.bridge.altium_bridge import AltiumBridge
from tests.bridge.crash_rig import HALTED, _Frame, _Process


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """A bridge on an empty workspace with the screen and restart faked."""
    import eda_agent.ui.windows as windows

    b = AltiumBridge()
    b.config.workspace_dir = tmp_path
    monkeypatch.setattr(b, "_note_fault", lambda *a, **k: None)
    monkeypatch.setenv("EDA_AGENT_POINTER_FILE", str(tmp_path / "no-pointer.txt"))
    monkeypatch.setattr(ab, "_DIALOG_PROBE_AFTER", 0.0)
    monkeypatch.setattr(ab, "_DIALOG_PROBE_EVERY", 0.05)
    monkeypatch.setattr(ab, "_MAX_HEARTBEAT_EXTENSIONS", 2)
    monkeypatch.setattr(script_crash, "REPLY_AFTER_OK_S", 0.2)
    monkeypatch.setattr(windows, "available", lambda: True)
    monkeypatch.setattr(b.process_manager, "get_altium_info", lambda: _Process())

    state = {"title": HALTED, "restarts": 0, "pressed": 0, "on_ok": None,
             "marker_during_restart": None}

    def capture(hwnd, path):
        path.write_bytes(b"png")
        return str(path)

    def press_ok(hwnd):
        state["pressed"] += 1
        if state["on_ok"]:
            state["on_ok"]()
        return ""

    def restart():
        state["restarts"] += 1
        state["marker_during_restart"] = (tmp_path / ab.MAINTENANCE_FILE).exists()
        return {"restarted": True, "output": "The bridge answers again"}

    monkeypatch.setattr(script_crash, "_capture", capture)
    monkeypatch.setattr(script_crash, "_press_ok", press_ok)
    monkeypatch.setattr(script_crash, "_main_frame", lambda pid: _Frame(state["title"]))
    monkeypatch.setattr(script_crash, "restart_loop", restart)
    from eda_agent.ui import dialog_report
    monkeypatch.setattr(dialog_report, "report", lambda pid: {"dialog_count": 0})
    ab._CALL.command = "pcb.place_arc"
    return b, tmp_path, state, monkeypatch
