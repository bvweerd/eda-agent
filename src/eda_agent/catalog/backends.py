# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Registering a backend's whole tool surface, for layers below the tools.

The design layer's guides name only tools the active backend has, which
it learns by registering that backend into a recorder. The registrar is
eda_agent.tools.register_backend; eda_agent.tools installs it here when
it is imported, so the design layer reaches it without importing the
tools (the server, and the test suite's conftest, import them first).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

_registrar: Callable[..., Any] | None = None


def install(registrar: Callable[..., Any]) -> None:
    """Called by eda_agent.tools with its register_backend."""
    global _registrar
    _registrar = registrar


def register_backend(server: Any, backend: str) -> Any:
    """Register ``backend``'s tools into ``server``.

    Raises RuntimeError when eda_agent.tools has not been imported, so a
    caller can fall back the way it falls back on any registration error.
    """
    if _registrar is None:
        raise RuntimeError("eda_agent.tools is not loaded: no registrar installed")
    return _registrar(server, backend)
