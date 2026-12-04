# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The pieces of a script error box, for the crash-recovery tests."""

REQ = "deadbeefcafe"
HALTED = "Altium_API.PrjScr - Altium Designer Develop"
WORKING = "RoundLED.PcbDoc - Altium Designer Develop"


class _Process:
    pid = 4242
    exe_path = "X2.EXE"


class _Frame:
    hwnd = 7

    def __init__(self, title):
        self.title = title


def _box(buttons=("OK",), title="Error"):
    return {
        "title": title,
        "kind": "error",
        "message": [],
        "ocr_text": ["x"],
        "hwnd": 99,
        "buttons": [{"caption": b, "enabled": True} for b in buttons],
    }


def _probe(box):
    return {
        "blocked": True,
        "dialog_count": 1,
        "dialogs": [box],
        "summary": f"Altium is BLOCKED by a modal. error: {box['title']!r}",
    }
