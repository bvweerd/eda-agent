# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Board and netlist checks, and a pad fan-out, built on existing reads.

The analysis is in ``layout/board_checks.py`` and ``layout/fanout.py``;
these tools read the board (a live read through ``read_live_board`` or a
saved LayoutBoard) or the compiled netlist, and hand it over. Only
``pcb_fanout_pads`` with ``apply`` changes a document, and it does so
through the same commands as ``pcb_place_vias`` and ``pcb_place_tracks``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path
from typing import Any

from ..bridge import get_bridge


async def _board(board_json_path: str, expect_file: str):
    """(board, source) or (None, error reply)."""
    if bool(board_json_path) == bool(expect_file):
        return None, {"ok": False, "reason": "give exactly one of board_json_path or expect_file"}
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
        result = await asyncio.to_thread(
            pour_report, board, hatch, min_area_sq_mils, min_width_mils, limit
        )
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
        result = await asyncio.to_thread(
            check_orientation, board, min_saving_mils, min_saving_pct, limit
        )
        return {"ok": True, "source": source, **result}

    @mcp.tool()
    async def proj_compare_netlist(
        project_path: str | None = None,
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
            path.write_text(
                json.dumps({"project": project, "at": stamp, "nets": now}), encoding="utf-8"
            )
            out["saved"] = True
            out.setdefault("baseline_at", stamp)
        else:
            out["saved"] = False
        return out

    @mcp.tool()
    async def pcb_fanout_pads(
        designators: list[str],
        expect_file: str,
        nets: list[str] | None = None,
        pads: list[str] | None = None,
        width_mils: float = 8.0,
        clearance_mils: float | None = None,
        via_diameter_mils: float = 24.0,
        via_hole_mils: float = 12.0,
        max_distance_mils: float = 80.0,
        apply: bool = False,
    ) -> dict[str, Any]:
        """Fan out surface pads: a short track from each pad to a through via
        beside it, e.g. to take an IC's ground and power pads down to their
        planes, or to free a pad for routing on another layer.

        Each via goes outward from its component first (then the other 45
        degree directions), at the nearest spot that keeps ``clearance_mils``
        from other nets' copper on every layer and stays on the board,
        within ``max_distance_mils`` of the pad centre. Pads that already
        carry a track end or via of their net, and through-hole pads, are
        skipped. Pours are not obstacles: repour afterwards
        (``pcb_repour_polygons``).

        Without ``apply`` this only returns the plan. With it the vias are
        placed in one transaction and the tracks in a second (two undo
        steps); run ``pcb_run_drc`` or ``pcb_smart_drc`` afterwards.

        Args:
            designators: Components whose pads to fan out.
            expect_file: The focused board's .PcbDoc path; it is read live
                and is the board placed on.
            nets: Only pads on these nets, e.g. ["GND", "3V3"].
            pads: Only these pads, as "U1-5" or a pad name.
            width_mils: Track width.
            clearance_mils: Gap to other nets' copper. Default: the board's
                All-to-All clearance rule, else its largest clearance.
            via_diameter_mils, via_hole_mils: Via size; through, Top to
                Bottom.
            max_distance_mils: Farthest a via may be from its pad centre.
            apply: Place the plan.

        Returns:
            ``fanned`` [{pad, net, layer, via, track, distance,
            direction_deg}], ``skipped`` [{pad, net, why}],
            ``missing_components``, and with ``apply`` the ``vias_placed``
            and ``tracks_placed`` replies.
        """
        from ..layout.fanout import plan_fanout

        if not designators:
            return {"ok": False, "reason": "give the designators whose pads to fan out"}
        if not 0 < via_hole_mils < via_diameter_mils:
            return {
                "ok": False,
                "reason": "the via hole must be above 0 and smaller than the via diameter",
            }
        if width_mils <= 0 or max_distance_mils <= 0:
            return {"ok": False, "reason": "width_mils and max_distance_mils are above 0"}
        board, source = await _board("", expect_file)
        if board is None:
            return source
        plan = await asyncio.to_thread(
            plan_fanout,
            board,
            list(designators),
            nets,
            pads,
            width_mils,
            clearance_mils,
            via_diameter_mils,
            via_hole_mils,
            max_distance_mils,
        )
        out: dict[str, Any] = {"ok": True, "applied": False, **plan}
        if not apply or not plan["fanned"]:
            return out

        def num(v: float) -> str:
            return f"{v:.4f}".rstrip("0").rstrip(".")

        bridge = get_bridge()
        vias = "|".join(
            ",".join(
                [
                    num(f["via"][0]),
                    num(f["via"][1]),
                    num(via_diameter_mils),
                    num(via_hole_mils),
                    "TopLayer",
                    "BottomLayer",
                    f["net"],
                ]
            )
            for f in plan["fanned"]
        )
        out["vias_placed"] = await bridge.send_command_async(
            "pcb.place_vias", {"vias": vias, "board_path": expect_file}
        )
        tracks = "|".join(
            ",".join([*(num(v) for v in f["track"]), num(width_mils), f["layer"], f["net"]])
            for f in plan["fanned"]
        )
        out["tracks_placed"] = await bridge.send_command_async(
            "pcb.place_tracks", {"tracks": tracks, "board_path": expect_file}
        )
        out["applied"] = True
        return out

    @mcp.tool()
    async def pcb_drag_copper(
        expect_file: str,
        dx: float,
        dy: float,
        via_at: list[float] | None = None,
        track: list[float] | None = None,
        layer: str = "",
        clearance_mils: float | None = None,
        apply: bool = False,
    ) -> dict[str, Any]:
        """Move a via or a track segment by (dx, dy) mils and keep it
        connected: track ends that meet it follow (they stretch), and a via
        at an end of a moved track moves with it, its tracks on the other
        layers following too.

        Free copper only (not a footprint's). Arcs do not stretch: one
        ending on a moved point is listed in ``arcs_not_followed``. Without
        ``apply`` it returns the plan and the clearance problems the new
        position would have; with it the moves go through
        ``pcb_apply_geometry_map`` in one transaction (pours are not
        repoured: run ``pcb_repour_polygons``).

        Args:
            expect_file: The focused board's .PcbDoc path, read live and
                changed.
            dx, dy: The move, in mils.
            via_at: [x, y] of the via to move (any point on it), or
            track: [x1, y1, x2, y2] of the track to move (either order).
            layer: The track's layer, when two tracks share those ends.
            clearance_mils: The gap checked against other nets. Default:
                the board's All-to-All clearance rule.
            apply: Make the move.

        Returns:
            ``moved``, ``map`` (the geometry map), ``tracks_moved``,
            ``vias_moved``, ``arcs_not_followed``, ``clearance_problems``,
            and with ``apply`` the geometry map's ``result``.
        """
        from ..layout.drag import plan_drag

        board, source = await _board("", expect_file)
        if board is None:
            return source
        plan = await asyncio.to_thread(
            plan_drag, board, float(dx), float(dy), via_at, track, layer, clearance_mils
        )
        if not plan.get("ok") or not apply:
            return {**plan, "applied": False}
        from ..config import get_config
        from .pcb import apply_geometry_map

        path = get_config().workspace_dir / "drag_copper_map.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(plan["map"]), encoding="utf-8")
        result = await apply_geometry_map(str(path), expect_file, kinds="track,via", repour=False)
        return {**plan, "applied": True, "result": result}

    @mcp.tool()
    async def pcb_match_channel(
        source: list[str],
        dest: list[str],
        board_json_path: str = "",
        expect_file: str = "",
    ) -> dict[str, Any]:
        """Work out which part of one channel is which part of another: the
        ``mapping`` that ``pcb_copy_component_placement`` (placement) and
        ``pcb_replicate_layout`` (routing) take. Changes nothing.

        Parts are matched by footprint, comment and how they connect to the
        other parts of their own group, so two channels of one circuit match
        whatever their designators. Where several parts are alike (four
        identical capacitors on one rail), the one placed like the source,
        relative to the parts already matched, is taken; with no unique part
        to start from they are listed in ``ambiguous``. Check the mapping
        before using it.

        Args:
            source: Designators of the laid-out channel.
            dest: Designators of the channel to lay out like it (for
                instance from ``proj_get_channels`` and the room's parts).
            board_json_path: A saved LayoutBoard, or
            expect_file: the focused board's file path, read live.

        Returns:
            ``mapping`` {source: dest}, ``matched``, ``unmatched_source``,
            ``unmatched_dest``, ``ambiguous``, ``missing`` (designators not
            on the board) and ``turn_deg`` (the destination's turn against
            the source, from the matched pairs).
        """
        from ..layout.channel_match import match_channels

        if not source or not dest:
            return {"ok": False, "reason": "give the source and dest designators"}
        board, src = await _board(board_json_path, expect_file)
        if board is None:
            return src
        result = await asyncio.to_thread(match_channels, board, list(source), list(dest))
        return {"ok": True, "source": src, **result}
