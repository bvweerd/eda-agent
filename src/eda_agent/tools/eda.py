# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The netlist review over a normalized snapshot of the open design.

review_design reads a :class:`DesignSnapshot` from Altium and runs the
review logic on it. Failures report ``{"ok": False, "reason": ...}``.
"""

from __future__ import annotations

from typing import Any

from ..core.backends import AltiumBackend, BackendUnavailableError
from ..core.review_engine import review_snapshot


async def _snapshot():
    """The snapshot of the open design, or None and the reason."""
    try:
        snap = await AltiumBackend().snapshot()
    except BackendUnavailableError as e:
        return None, str(e)
    except Exception as e:  # noqa: BLE001 - keep a raw traceback out of the response
        return None, f"snapshot failed: {e}"
    return snap, None


def register_eda_tools(mcp) -> None:

    @mcp.tool()
    async def review_design() -> dict[str, Any]:
        """Design review of the open board.

        A netlist-level review: board stats and net classes, annotation hygiene
        (unannotated, duplicate references, missing values), and connectivity
        (single-pin nets, shorted pins/components, unconnected parts and pads,
        missing decoupling).

        Geometric DRC (clearances, courtyards) is ``pcb_run_drc``.
        """
        snap, reason = await _snapshot()
        if snap is None:
            return {"ok": False, "reason": reason}
        return review_snapshot(snap)
