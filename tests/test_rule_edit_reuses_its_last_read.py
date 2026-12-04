# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A run of rule edits reads the rules once between two edits, not twice.

logged_rule_edit reads every rule before and after an edit. The read that
closes one edit is the board the next one finds, so it stands in for the
next read before, but only while nothing else has reached Altium and not
for long.
"""

from __future__ import annotations

import asyncio
import time

from eda_agent.export import drc_rules


class _Bridge:
    def __init__(self):
        self.sent: list[str] = []
        self._last_command = None
        self.rules = [{"name": "Clearance", "descriptor": "Gap=10mil"}]

    async def send_command_async(self, command, params=None, timeout=None):
        self.sent.append(command)
        self._last_command = (command, time.time())
        if command == "pcb.get_design_rules":
            return {"rules": [dict(r) for r in self.rules], "board_path": ""}
        return {"success": True}


def _edit(bridge, gap):
    async def run():
        bridge.rules[0]["descriptor"] = f"Gap={gap}mil"
        await bridge.send_command_async("pcb.set_rule_properties")
        return {"success": True}

    return asyncio.run(drc_rules.logged_rule_edit(bridge, "t", {}, run))


def _reads(bridge):
    return bridge.sent.count("pcb.get_design_rules")


def test_back_to_back_edits_share_the_read_between_them(monkeypatch):
    monkeypatch.setattr(drc_rules, "log_change", lambda *a, **k: None)
    b = _Bridge()
    first = _edit(b, 12)
    second = _edit(b, 14)
    assert _reads(b) == 3
    assert first["rule_changes"] and second["rule_changes"]
    assert second["rule_changes"] != first["rule_changes"]


def test_any_other_command_in_between_reads_again(monkeypatch):
    monkeypatch.setattr(drc_rules, "log_change", lambda *a, **k: None)
    b = _Bridge()
    _edit(b, 12)
    asyncio.run(b.send_command_async("generic.query_objects"))
    _edit(b, 14)
    assert _reads(b) == 4


def test_an_old_read_is_not_reused(monkeypatch):
    monkeypatch.setattr(drc_rules, "log_change", lambda *a, **k: None)
    b = _Bridge()
    _edit(b, 12)
    monkeypatch.setattr(drc_rules, "_REUSE_SECONDS", -1.0)
    _edit(b, 14)
    assert _reads(b) == 4


def test_another_bridge_reads_its_own(monkeypatch):
    monkeypatch.setattr(drc_rules, "log_change", lambda *a, **k: None)
    _edit(_Bridge(), 12)
    other = _Bridge()
    _edit(other, 14)
    assert _reads(other) == 2
