# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Author KiCad symbol (.kicad_sym) library content.

The schematic-symbol counterpart to :mod:`kicad_footprint`: KiCad exposes no API
for creating symbols, but ``.kicad_sym`` files are text s-expressions, so
eda-agent generates them directly. This closes the symbol half of the
library-authoring gap versus Altium's ``lib_create_symbol``. Output validates by
rendering with ``kicad-cli sym export svg``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .kicad_footprint import _block_end, is_inside, is_plain_name


def extract_symbol(lib_id: str, search_dirs: list[str]) -> str | None:
    """Extract a symbol block ("Lib:Name") from a .kicad_sym library, renamed
    to its full lib_id for embedding in a schematic's lib_symbols. None if not
    found.

    The library half of the id becomes a FILENAME, so it has to be a
    plain name. Nothing upstream constrains it: ``DesignPlan.Part.lib_ref``
    is validated for length and nothing else, and it reaches here from a
    caller-supplied plan. Without this, an id could name a
    ``.kicad_sym`` anywhere on disk, and this function would report it as
    a symbol found in one of ``search_dirs``.

    The symbol name is not part of the path, so it is left alone. It is
    searched for inside the file's text.
    """
    if not lib_id or ":" not in lib_id:
        return None
    lib, name = lib_id.split(":", 1)
    if not is_plain_name(lib):
        return None
    for d in search_dirs:
        f = os.path.join(d, lib + ".kicad_sym")
        if not os.path.isfile(f) or not is_inside(d, f):
            continue
        try:
            txt = Path(f).read_text(encoding="utf-8")
        except OSError:
            continue
        key = f'(symbol "{name}"'
        i = txt.find(key)
        if i < 0:
            continue
        end = _block_end(txt, i)
        if end < 0:
            continue
        block = txt[i:end]
        # Top-level name becomes the full lib_id; sub-symbols keep the bare name.
        return block.replace(key, f'(symbol "{lib}:{name}"', 1)
    return None


def _esc(text: str) -> str:
    return str(text).replace("\\", "\\\\").replace('"', '\\"')


def _num(v: Any) -> str:
    f = float(v)
    return str(int(f)) if f == int(f) else str(f)


_PIN_TYPES = {
    "input",
    "output",
    "bidirectional",
    "tri_state",
    "passive",
    "free",
    "unspecified",
    "power_in",
    "power_out",
    "open_collector",
    "open_emitter",
    "no_connect",
}
