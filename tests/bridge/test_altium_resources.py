# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Calls stop before Altium runs out of window handles or memory."""

import pytest

from eda_agent.bridge import altium_resources as ar
from eda_agent.bridge.exceptions import AltiumError
from tests.support import FakeProcessManager


def _r(user=100, quota=10_000, private=1_000.0, ram=32_768.0):
    return ar.Resources(user_objects=user, quota=quota, private_mb=private, ram_mb=ram)


def test_room_to_spare_is_no_problem():
    assert ar.problem(_r()) is None


def test_near_the_handle_quota_is_refused():
    assert "window handles" in ar.problem(_r(user=9_001))
    assert ar.problem(_r(user=9_000)) is None


def test_half_the_machine_memory_is_refused():
    assert "GB of memory" in ar.problem(_r(private=16_385.0))
    assert ar.problem(_r(private=16_384.0)) is None


def test_saving_is_never_refused():
    assert ar.is_saving("application.save_all")
    assert ar.is_saving("pcb.save_copy_as")
    assert not ar.is_saving("pcb.get_board_info")


def test_a_reading_is_reused_and_the_pid_asked_only_when_it_expires(monkeypatch):
    asked = []
    monkeypatch.setattr(ar, "_cache", [])
    monkeypatch.setattr(ar, "read", lambda pid: _r(user=9_500))

    def pid_of():
        asked.append(1)
        return 42

    assert ar.limit_problem(pid_of, now=100.0)
    assert ar.limit_problem(pid_of, now=105.0)
    assert len(asked) == 1
    ar.limit_problem(pid_of, now=100.0 + ar.CACHE_SECONDS + 1)
    assert len(asked) == 2


def test_no_altium_process_is_no_problem(monkeypatch):
    monkeypatch.setattr(ar, "_cache", [])
    assert ar.limit_problem(lambda: None, now=1.0) is None


def test_the_bridge_refuses_near_the_limit_but_still_saves(monkeypatch):
    from eda_agent.bridge.altium_bridge import AltiumBridge

    monkeypatch.setattr(ar, "limit_problem", lambda pid_of: "near the limit")
    bridge = AltiumBridge.__new__(AltiumBridge)
    bridge.process_manager = FakeProcessManager()
    with pytest.raises(AltiumError) as err:
        bridge._refuse_near_limit("pcb.get_board_info")
    assert err.value.code == "ALTIUM_NEAR_LIMIT"
    bridge._refuse_near_limit("application.save_all")
