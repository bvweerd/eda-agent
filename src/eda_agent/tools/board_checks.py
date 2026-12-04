# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Read-only board and netlist checks built on reads that already exist.

The analysis is in ``layout/board_checks.py``; these tools read the board
(a live read through ``read_live_board`` or a saved LayoutBoard) or the
compiled netlist, and hand it over. Nothing here changes a document.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path
from typing import Any, Optional

from ..bridge import get_bridge


async def _board(board_json_path: str, expect_file: str):
    """(board, source) or (None, error reply)."""
    if bool(board_json_path) == bool(expect_file):
        return None, {"ok": False, "reason": "give exactly one of "
                      "board_json_path or expect_file"}
    if board_json_path:
        from ..layout.model import LayoutBoard
        if not Path(board_json_path).is_file():
            return None, {"ok": False, "error": f"no such file: {board_json_path}"}
        return await asyncio.to_thread(LayoutBoard.load, Path(board_json_path)), "file"
    from ..layout.read_altium import WrongBoard, read_live_board
    try:
        return await asyncio.to_thread(read_live_board, expect_file), "live"
    except WrongBoard as exc:
        return None, {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - reported to the caller
        return None, {"ok": False, "error": f"board read failed: {exc}"}


def _baseline_path(project: str) -> Path:
    from ..config import get_config
    key = hashlib.sha1(project.lower().replace("\\", "/").encode()).hexdigest()[:16]
    return get_config().workspace_dir / "netlist_baselines" / f"{key}.json"


def register_board_check_tools(mcp):
    """Register the read-only board and netlist checks."""

    @mcp.tool()
    async def pcb_check_routing(
        board_json_path: str = "",
        expect_file: str = "",
        angle_tol_deg: float = 0.5,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Check routed tracks for segments off 0/45/90 degrees and for
        right-angle and acute corners.

        A corner is where exactly two tracks of one net meet on a layer;
        joints inside a pad or via are left out (the copper covers them),
        and so are footprint tracks. ``audit_find_acute_angles`` is the
        Altium-side acute test; this one also reports off-angle segments
        and right angles, and works on a saved board.

        Args:
            board_json_path: A saved LayoutBoard, or
            expect_file: the focused board's file path, read live.
            angle_tol_deg: Allowed deviation in degrees.
            limit: Most entries per list.

        Returns:
            ``off_angle`` [{net, layer, from, to, degrees_off}],
            ``corners`` [{net, layer, at, angle_deg, kind}] (kind
            ``acute`` or ``right_angle``), their counts, in mils.
        """
        from ..layout.board_checks import check_routing

        board, source = await _board(board_json_path, expect_file)
        if board is None:
            return source
        result = await asyncio.to_thread(check_routing, board, angle_tol_deg, limit)
        return {"ok": True, "source": source, **result}

    @mcp.tool()
    async def pcb_pour_report(
        board_json_path: str = "",
        expect_file: str = "",
        min_area_sq_mils: float = 400.0,
        min_width_mils: float = 8.0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """What every polygon pour poured: pours with no net or no copper,
        islands and slivers. Read only: repour first
        (``pcb_repour_polygons``) to check the copper the rules make now.

        An island is a poured piece that touches no pad, via, track or
        copper region of its own net on its layer. A sliver is a piece under
        ``min_area_sq_mils`` or with a mean width (twice area over
        perimeter) under ``min_width_mils``. Hatched pours get only their
        piece count, since their copper is tracks.

        Args:
            board_json_path: A saved LayoutBoard, or
            expect_file: the focused board's file path, read live (the
                hatch styles are then read too).
            min_area_sq_mils, min_width_mils: The sliver limits.
            limit: Most islands and slivers listed per pour.

        Returns:
            ``pours`` [{name, net, layer, hatch_style, pieces,
            copper_sq_mils, problems, islands, slivers}], ``count``,
            ``with_problems``.
        """
        from ..layout.board_checks import pour_report

        board, source = await _board(board_json_path, expect_file)
        if board is None:
            return source
        hatch: dict[str, str] = {}
        if expect_file:
            try:
                reply = await get_bridge().send_command_async("pcb.get_polygons", {})
                for p in (reply or {}).get("polygons") or []:
                    hatch[str(p.get("name", ""))] = str(p.get("hatch_style", ""))
            except Exception:  # noqa: BLE001 - without styles every pour is taken as solid
                hatch = {}
        result = await asyncio.to_thread(pour_report, board, hatch, min_area_sq_mils,
                                         min_width_mils, limit)
        return {"ok": True, "source": source, **result}

    @mcp.tool()
    async def pcb_check_orientation(
        board_json_path: str = "",
        expect_file: str = "",
        min_saving_mils: float = 20.0,
        min_saving_pct: float = 15.0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Advisory: two-pad parts (resistors, capacitors, diodes...) whose
        airlines get shorter turned 90, 180 or 270 degrees, and two-pad
        parts not at a multiple of 90 degrees.

        An airline here is the straight line from a pad to the nearest pad
        of its net on another part, so routing is not considered. Changes
        nothing: turn a part with ``pcb_move_components`` or
        ``pcb_place_components`` if the suggestion holds.

        Args:
            board_json_path: A saved LayoutBoard, or
            expect_file: the focused board's file path, read live.
            min_saving_mils, min_saving_pct: A turn is suggested only when
                it saves both this much and this share.
            limit: Most entries per list.

        Returns:
            ``suggestions`` [{designator, rotation, turn_by,
            suggested_rotation, airline_mils, after_mils, saving_mils}],
            ``off_90`` [{designator, rotation}], ``checked``.
        """
        from ..layout.board_checks import check_orientation

        board, source = await _board(board_json_path, expect_file)
        if board is None:
            return source
        result = await asyncio.to_thread(check_orientation, board, min_saving_mils,
                                         min_saving_pct, limit)
        return {"ok": True, "source": source, **result}

    @mcp.tool()
    async def proj_compare_netlist(
        project_path: Optional[str] = None,
        save: bool = False,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Compare the compiled netlist with a saved one: the safety net for
        editing sheets. Call it before an edit (the first call only saves)
        and again after: it lists renamed nets, pins that moved net, nets
        that gained or lost pins, and nets added or removed.

        Args:
            project_path: The project; the focused one when omitted.
            save: Save the current netlist as the new baseline (also after
                comparing). Without it, only the first call saves.
            limit: Most entries per list.

        Returns:
            ``saved`` (whether a baseline was written), ``baseline_at``,
            and when compared: ``same`` plus ``renamed``, ``moved``,
            ``changed`` [{net, gained, lost}], ``added``, ``removed``,
            ``connected``, ``disconnected``.
        """
        from ..layout.board_checks import netlist_diff, nets_from_nodes
        from .project import _netlist_nodes

        bridge = get_bridge()
        params: dict[str, Any] = {"limit": "0"}
        if project_path:
            params["project_path"] = project_path
        project = project_path or ""
        if not project:
            focused = await bridge.send_command_async("project.get_focused", {})
            project = str((focused or {}).get("project_path") or "")
        if not project:
            return {"ok": False, "reason": "no project is focused; give project_path"}
        data = await bridge.send_command_async("project.get_nets", params)
        nodes, _dropped = _netlist_nodes((data or {}).get("pins") or [])
        now = nets_from_nodes(nodes)

        path = _baseline_path(project)
        out: dict[str, Any] = {"ok": True, "project": project, "nets": len(now)}
        if path.is_file():
            saved = json.loads(path.read_text(encoding="utf-8"))
            out["baseline_at"] = saved.get("at")
            out.update(netlist_diff(saved.get("nets") or {}, now, limit))
        if save or not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            path.write_text(json.dumps({"project": project, "at": stamp, "nets": now}),
                            encoding="utf-8")
            out["saved"] = True
            out.setdefault("baseline_at", stamp)
        else:
            out["saved"] = False
        return out
