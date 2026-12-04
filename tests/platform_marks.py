# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Markers for tests that only mean something on Windows.

The server drives Altium on Windows, and CI runs there. A test that
needs a Windows API (ctypes.windll, pywin32, the mbcs codec) or Windows
path rules (drive letters, backslashes, case-insensitive names) is
skipped elsewhere with the reason, rather than failing, so a run on
Linux or macOS reports only what is wrong on that platform.
"""

from __future__ import annotations

import sys

import pytest

ON_WINDOWS = sys.platform == "win32"


def windows_only(why: str):
    """Skip off Windows, saying what the test needs from it."""
    return pytest.mark.skipif(not ON_WINDOWS, reason=f"Windows only: {why}")
