# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Plan moving a via or a track segment while keeping it connected.

Moving a via moves every track end of its net that sits on it, on any
layer. Moving a track moves both its ends; at each end the other tracks
of its net on that layer stretch along, and a via of its net there moves
with it, taking the track ends on its other layers along too. The result
is a geometry map (``pcb_apply_geometry_map``'s format) and the gaps the
new copper would leave to other nets, measured before anything moves.

Arcs do not stretch: one ending on a moved point is reported and left
where it is. Only free copper moves (not a footprint's). Lengths are mils.
"""

from __future__ import annotations

import math
from typing import Any

from . import geom
from .model import LayoutBoard, Track, Via

TOL = 0.05


def _at(ax: float, ay: float, bx: float, by: float, tol: float = TOL) -> bool:
    return math.hypot(ax - bx, ay - by) <= tol


def _find_via(board: LayoutBoard, x: float, y: float) -> Via | None:
    best, best_d = None, math.inf
    for v in board.vias:
        if v.comp:
            continue
        d = math.hypot(v.x - x, v.y - y)
        if d <= v.diameter / 2 and d < best_d:
            best, best_d = v, d
    return best


def _find_track(board: LayoutBoard, key: list[float], layer: str) -> list[Track]:
    x1, y1, x2, y2 = key
    out = []
    for t in board.tracks:
        if t.comp or (layer and t.layer.lower() != layer.lower()):
            continue
        if (_at(t.x1, t.y1, x1, y1, 0.5) and _at(t.x2, t.y2, x2, y2, 0.5)) or (
            _at(t.x1, t.y1, x2, y2, 0.5) and _at(t.x2, t.y2, x1, y1, 0.5)
        ):
            out.append(t)
    return out


def plan_drag(
    board: LayoutBoard,
    dx: float,
    dy: float,
    via_at: list[float] | None = None,
    track: list[float] | None = None,
    layer: str = "",
    clearance: float | None = None,
) -> dict[str, Any]:
    """The geometry map that moves a via or a track and keeps it connected."""
    if (via_at is None) == (track is None):
        return {"ok": False, "reason": "give exactly one of via_at or track"}
    if clearance is None:
        from .rules import RuleSet

        rs = RuleSet.from_board(board)
        clearance = rs.default_clearance() or rs.max_clearance() or 8.0

    # Track index -> {end index (0 or 1): new point}; vias moved by identity.
    ends: dict[int, dict[int, tuple[float, float]]] = {}
    moved_vias: list[Via] = []
    index = {id(t): i for i, t in enumerate(board.tracks)}
    arcs_left: list[dict[str, Any]] = []

    def follow(net: str, x: float, y: float, layers: set | None, skip: set) -> None:
        """Track ends of ``net`` at (x, y) on ``layers`` (None: any) move by dx, dy."""
        for t in board.tracks:
            if t.net != net or t.comp or id(t) in skip:
                continue
            if layers is not None and t.layer not in layers:
                continue
            for e, (ex, ey) in enumerate(((t.x1, t.y1), (t.x2, t.y2))):
                if _at(ex, ey, x, y):
                    ends.setdefault(index[id(t)], {})[e] = (ex + dx, ey + dy)
        for a in board.arcs:
            if a.net != net or a.comp or (layers is not None and a.layer not in layers):
                continue
            for ang in (a.a1, a.a2):
                ex = a.cx + a.radius * math.cos(math.radians(ang))
                ey = a.cy + a.radius * math.sin(math.radians(ang))
                if _at(ex, ey, x, y):
                    arcs_left.append(
                        {"layer": a.layer, "net": a.net, "end": [round(ex, 3), round(ey, 3)]}
                    )

    def move_via(v: Via) -> None:
        if any(m is v for m in moved_vias):
            return
        moved_vias.append(v)
        follow(v.net, v.x, v.y, None, set())

    if via_at is not None:
        v = _find_via(board, float(via_at[0]), float(via_at[1]))
        if v is None:
            return {"ok": False, "reason": f"no free via covers {via_at}"}
        move_via(v)
        what = {"via": [v.x, v.y], "net": v.net}
    else:
        found = _find_track(board, [float(c) for c in track], layer)
        if len(found) != 1:
            return {
                "ok": False,
                "reason": ("no free track matches " if not found else f"{len(found)} tracks match ")
                + str(track)
                + (f" on {layer}" if layer else "")
                + (": give layer" if len(found) > 1 else ""),
            }
        t = found[0]
        i = index[id(t)]
        ends[i] = {0: (t.x1 + dx, t.y1 + dy), 1: (t.x2 + dx, t.y2 + dy)}
        for ex, ey in ((t.x1, t.y1), (t.x2, t.y2)):
            follow(t.net, ex, ey, {t.layer}, {id(t)})
            for v in board.vias:
                if v.net == t.net and not v.comp and _at(v.x, v.y, ex, ey, v.diameter / 2):
                    move_via(v)
        what = {"track": [t.x1, t.y1, t.x2, t.y2], "layer": t.layer, "net": t.net}

    tracks_map, new_tracks = [], []
    for i, moved in sorted(ends.items()):
        t = board.tracks[i]
        old = [t.x1, t.y1, t.x2, t.y2]
        new = list(old)
        for e, (nx, ny) in moved.items():
            new[2 * e], new[2 * e + 1] = nx, ny
        r = [round(c, 4) for c in new]
        tracks_map.append(
            {"layer": t.layer, "width": t.width, "key": [round(c, 4) for c in old], "new": r}
        )
        new_tracks.append((t, r))
    vias_map = [
        {"key": [round(v.x, 4), round(v.y, 4)], "new": [round(v.x + dx, 4), round(v.y + dy, 4)]}
        for v in moved_vias
    ]

    # The gaps the moved copper would leave, against copper that stays put.
    from .fanout import _clear, _obstacles

    moving = {id(t) for t, _ in new_tracks} | {id(v) for v in moved_vias}
    still = LayoutBoard(
        outline=board.outline,
        pads=board.pads,
        tracks=[t for t in board.tracks if id(t) not in moving],
        arcs=board.arcs,
        vias=[v for v in board.vias if id(v) not in moving],
        regions=board.regions,
    )
    obstacles = _obstacles(still)
    problems = []
    for t, r in new_tracks:
        if not _clear(geom.capsule(*r, t.width), t.layer, t.net, obstacles, clearance):
            problems.append({"track": r, "layer": t.layer, "net": t.net})
    for v in moved_vias:
        nx, ny = v.x + dx, v.y + dy
        if not _clear(geom.circle(nx, ny, v.diameter), None, v.net, obstacles, clearance):
            problems.append({"via": [round(nx, 4), round(ny, 4)], "net": v.net})

    return {
        "ok": True,
        "moved": what,
        "dx": dx,
        "dy": dy,
        "map": {"tracks": tracks_map, "vias": vias_map},
        "tracks_moved": len(tracks_map),
        "vias_moved": len(vias_map),
        "arcs_not_followed": arcs_left,
        "clearance": clearance,
        "clearance_problems": problems,
    }
