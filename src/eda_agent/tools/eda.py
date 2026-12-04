# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The main review flows over a normalized snapshot of the open design.

Each tool reads a :class:`DesignSnapshot` from Altium and runs the shared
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

        Geometric DRC (clearances, courtyards) is ``run_drc``.
        """
        snap, reason = await _snapshot()
        if snap is None:
            return {"ok": False, "reason": reason}
        return review_snapshot(snap)

    @mcp.tool()
    async def get_board_info() -> dict[str, Any]:
        """Object counts and net-class summary for the open board."""
        snap, reason = await _snapshot()
        if snap is None:
            return {"ok": False, "reason": reason}
        result = review_snapshot(snap)
        out = {"ok": True, "source": snap.source, "board": snap.board_name,
               "stats": result["stats"], "net_classes": result["net_classes"]}
        if (snap.raw_stats or {}).get("parts_from"):
            out["parts_from"] = snap.raw_stats["parts_from"]
        return out

    @mcp.tool()
    async def list_components() -> dict[str, Any]:
        """Every component on the open board (reference, value, footprint,
        kind)."""
        snap, reason = await _snapshot()
        if snap is None:
            return {"ok": False, "reason": reason}
        comps = [{"reference": p.refdes, "value": p.value,
                  "footprint": p.footprint, "kind": p.kind,
                  "dnp": p.dnp} for p in snap.parts]
        out = {"ok": True, "source": snap.source, "count": len(comps),
               "components": comps}
        if (snap.raw_stats or {}).get("parts_from"):
            out["parts_from"] = snap.raw_stats["parts_from"]
        return out

    @mcp.tool()
    async def run_drc() -> dict[str, Any]:
        """Run geometric design-rule check (DRC) on the open board.

        Altium's own DRC. Returns violation counts and a normalized list.
        """
        try:
            return await AltiumBackend().run_drc()
        except BackendUnavailableError as e:
            return {"ok": False, "reason": str(e)}
        except Exception as e:  # noqa: BLE001 - the error goes into the result
            return {"ok": False, "reason": f"DRC failed: {e}"}

    @mcp.tool()
    async def run_erc() -> dict[str, Any]:
        """Run the schematic Electrical Rules Check (ERC) on the open design.

        Altium's own ERC. Returns violation counts and a normalized list.
        """
        try:
            return await AltiumBackend().run_erc()
        except BackendUnavailableError as e:
            return {"ok": False, "reason": str(e)}
        except Exception as e:  # noqa: BLE001 - the error goes into the result
            return {"ok": False, "reason": f"ERC failed: {e}"}

    @mcp.tool()
    async def list_nets() -> dict[str, Any]:
        """Every net on the open board with pin count and class (power / ground
        / signal)."""
        snap, reason = await _snapshot()
        if snap is None:
            return {"ok": False, "reason": reason}
        nets = [{"name": n.name, "pin_count": len(n.pins),
                 "is_power": n.is_power, "is_ground": n.is_ground}
                for n in snap.nets]
        return {"ok": True, "source": snap.source, "count": len(nets),
                "nets": nets}
