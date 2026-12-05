# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The server warms CadQuery in a throwaway process, never in its own.

The first footprint with a STEP model waited 140 s on a cold CadQuery
import and passed the client's two-minute wait. The warm-up imports it
in a child process that exits, so no server holds the kernel for
nothing, and it does nothing where CadQuery is not installed.
"""

from __future__ import annotations

import inspect
import subprocess

from eda_agent.design import model_fit as models3d


def test_it_imports_in_a_child_process(monkeypatch):
    seen = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **k: seen.append(args))
    monkeypatch.setattr("importlib.util.find_spec", lambda name: object())
    models3d.warm_cadquery()
    assert seen and seen[0][1:] == ["-c", "import cadquery"]


def test_nothing_starts_without_cadquery(monkeypatch):
    seen = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **k: seen.append(args))
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    models3d.warm_cadquery()
    assert seen == []


def test_the_server_starts_it():
    from eda_agent import server

    assert "warm_cadquery()" in inspect.getsource(server)
