# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Plan a pad fan-out: a short track from each surface pad to a via beside it.

For each chosen pad the via goes outward from its component first (the
direction from the component's centre to the pad, rounded to 45 degrees),
then the other 45 degree directions, at the smallest distance where the
via and its track keep ``clearance`` from every other net's copper and
stay inside the board. Earlier vias of the plan count as copper for later
ones. Pads already carrying a track end or a via are left alone, and so
are through-hole pads, which reach every layer already.

Poured copper is not an obstacle: a pour clears itself around new copper
when it is poured again. Lengths are mils. The plan changes nothing; the
tool places it.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from . import geom
from .model import LayoutBoard, Pad


@dataclass
class _Obstacle:
    shape: geom.Shape
    net: str
    layers: frozenset | None  # None: every copper layer (a via, a hole)


def _pad_copper(p: Pad, layer: str | None = None):
    for c in p.copper:
        if layer is None or c.layer in (layer, "MultiLayer"):
            return c
    return None


def _pad_shape(p: Pad, layer: str | None = None) -> geom.Shape | None:
    c = _pad_copper(p, layer)
    if c is None:
        return None
    return geom.pad_shape(
        p.x, p.y, c.w, c.h, c.shape, p.rotation, c.corner_pct, (c.offset_x, c.offset_y)
    )


def _obstacles(board: LayoutBoard) -> list[_Obstacle]:
    out: list[_Obstacle] = []
    for p in board.pads:
        if p.hole:
            s = _pad_shape(p)
            if s is not None:
                out.append(_Obstacle(s, p.net, None))
            # The drill reaches every layer whatever the pad stack says.
            out.append(_Obstacle(geom.circle(p.x, p.y, p.hole), p.net, None))
        else:
            for c in p.copper:
                out.append(
                    _Obstacle(
                        geom.pad_shape(
                            p.x,
                            p.y,
                            c.w,
                            c.h,
                            c.shape,
                            p.rotation,
                            c.corner_pct,
                            (c.offset_x, c.offset_y),
                        ),
                        p.net,
                        frozenset({c.layer}),
                    )
                )
    for t in board.tracks:
        if not t.keepout:
            out.append(
                _Obstacle(
                    geom.capsule(t.x1, t.y1, t.x2, t.y2, t.width), t.net, frozenset({t.layer})
                )
            )
        else:
            out.append(
                _Obstacle(
                    geom.capsule(t.x1, t.y1, t.x2, t.y2, t.width),
                    "\0keepout",
                    None if t.layer == "KeepOutLayer" else frozenset({t.layer}),
                )
            )
    for a in board.arcs:
        net = "\0keepout" if a.keepout else a.net
        for seg in geom.arc_track(a.cx, a.cy, a.radius, a.a1, a.a2, a.width):
            out.append(
                _Obstacle(seg, net, None if a.layer == "KeepOutLayer" else frozenset({a.layer}))
            )
    for v in board.vias:
        out.append(_Obstacle(geom.circle(v.x, v.y, v.diameter), v.net, None))
    for r in board.regions:
        if len(r.outline) < 3 or r.kind in ("pour", "pour_boundary", "cutout"):
            continue
        net = "\0keepout" if r.kind == "keepout" else r.net
        out.append(
            _Obstacle(
                geom.polygon(r.outline, r.holes),
                net,
                None if r.layer == "KeepOutLayer" else frozenset({r.layer}),
            )
        )
    return out


def _connected(p: Pad, layer: str, board: LayoutBoard) -> bool:
    """Whether a track end or a via of the pad's net already sits on it."""
    s = _pad_shape(p, layer)
    if s is None:
        return False
    for t in board.tracks:
        if t.net == p.net and t.layer == layer:
            for x, y in ((t.x1, t.y1), (t.x2, t.y2)):
                if geom.clearance(geom.Shape("point", ((x, y),)), s) <= 0:
                    return True
    for v in board.vias:
        if v.net == p.net and geom.clearance(geom.circle(v.x, v.y, v.diameter), s) <= 0:
            return True
    return False


def _clear(
    shape: geom.Shape, layer: str | None, net: str, obstacles: Iterable[_Obstacle], gap: float
) -> bool:
    box = shape.bbox
    for o in obstacles:
        if o.net == net and net:
            continue
        if layer is not None and o.layers is not None and layer not in o.layers:
            continue
        ob = o.shape.bbox
        if (
            ob[0] > box[2] + gap
            or box[0] > ob[2] + gap
            or ob[1] > box[3] + gap
            or box[1] > ob[3] + gap
        ):
            continue
        if geom.clearance(shape, o.shape) < gap - 1e-6:
            return False
    return True


def plan_fanout(
    board: LayoutBoard,
    designators: list[str],
    nets: list[str] | None = None,
    pads: list[str] | None = None,
    width: float = 8.0,
    clearance: float | None = None,
    via_diameter: float = 24.0,
    via_hole: float = 12.0,
    max_distance: float = 80.0,
    step: float = 1.0,
) -> dict[str, Any]:
    """The vias and tracks that fan out the chosen pads; see the module."""
    if clearance is None:
        from .rules import RuleSet

        rs = RuleSet.from_board(board)
        clearance = rs.default_clearance() or rs.max_clearance() or 8.0
    want_comps = {d.upper() for d in designators}
    want_nets = {n.upper() for n in nets or []}
    want_pads = {p.upper() for p in pads or []}
    comps = {c.ref.upper(): c for c in board.components}
    missing = sorted(want_comps - set(comps))

    outline = geom.polygon(board.outline) if len(board.outline) >= 3 else None
    obstacles = _obstacles(board)
    via_r = via_diameter / 2
    fanned: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    chosen = [
        p
        for p in board.pads
        if p.comp.upper() in want_comps
        and p.net
        and (not want_nets or p.net.upper() in want_nets)
        and (
            not want_pads
            or p.name.upper() in want_pads
            or f"{p.comp}-{p.name}".upper() in want_pads
        )
    ]
    chosen.sort(key=lambda p: (p.net, p.comp, _natural(p.name)))

    for p in chosen:
        label = f"{p.comp}-{p.name}"
        if p.hole:
            skipped.append(
                {
                    "pad": label,
                    "net": p.net,
                    "why": "through-hole pad: it reaches every layer already",
                }
            )
            continue
        c = _pad_copper(p)
        if c is None:
            skipped.append({"pad": label, "net": p.net, "why": "the pad has no copper"})
            continue
        layer = c.layer
        if _connected(p, layer, board):
            skipped.append(
                {"pad": label, "net": p.net, "why": "a track or via of its net is on it already"}
            )
            continue
        comp = comps[p.comp.upper()]
        dx, dy = p.x - comp.x, p.y - comp.y
        base = math.degrees(math.atan2(dy, dx)) if math.hypot(dx, dy) > 1e-6 else 0.0
        base = round(base / 45.0) * 45.0
        directions = [base] + [base + s * k for k in (45, 90, 135) for s in (1, -1)] + [base + 180]
        # Start just outside the pad: a via in the pad wicks solder.
        reach = max(c.w, c.h) / 2
        pad_shape = _pad_shape(p, layer)
        found = None
        for ang in directions:
            ux, uy = math.cos(math.radians(ang)), math.sin(math.radians(ang))
            d = 0.0
            while d <= max_distance + 1e-9:
                vx, vy = p.x + ux * d, p.y + uy * d
                via = geom.circle(vx, vy, via_diameter)
                if d < reach + via_r and geom.clearance(via, pad_shape) < 0:
                    d += step
                    continue
                track = geom.capsule(p.x, p.y, vx, vy, width)
                if (
                    _clear(via, None, p.net, obstacles, clearance)
                    and _clear(track, layer, p.net, obstacles, clearance)
                    and (
                        outline is None
                        or (
                            geom.point_in_poly(vx, vy, outline)
                            and geom.shape_to_outline_clearance(via, outline) >= clearance
                        )
                    )
                ):
                    found = (vx, vy, d, ang % 360)
                    break
                d += step
            if found:
                break
        if not found:
            skipped.append(
                {
                    "pad": label,
                    "net": p.net,
                    "why": f"no spot within {max_distance:g} mil keeps "
                    f"{clearance:g} mil from other nets' copper",
                }
            )
            continue
        vx, vy, d, ang = found
        obstacles.append(_Obstacle(geom.circle(vx, vy, via_diameter), p.net, None))
        obstacles.append(
            _Obstacle(geom.capsule(p.x, p.y, vx, vy, width), p.net, frozenset({layer}))
        )
        fanned.append(
            {
                "pad": label,
                "net": p.net,
                "layer": layer,
                "via": [round(vx, 3), round(vy, 3)],
                "track": [round(p.x, 3), round(p.y, 3), round(vx, 3), round(vy, 3)],
                "distance": round(d, 2),
                "direction_deg": ang,
            }
        )
    return {
        "fanned": fanned,
        "skipped": skipped,
        "missing_components": missing,
        "width": width,
        "clearance": clearance,
        "via_diameter": via_diameter,
        "via_hole": via_hole,
    }


def _natural(name: str):
    import re

    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name)]
