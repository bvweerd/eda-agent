# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Board and netlist checks that read a LayoutBoard and change nothing.

- ``check_routing``: track segments off the 0/45/90 degree grid, and
  right-angle and acute corners where two tracks of a net meet.
- ``pour_report``: per pour, what it poured: no net, no copper, islands
  (pieces touching nothing of their own net) and slivers (pieces too
  small or too thin to be worth keeping).
- ``check_orientation``: two-pad parts whose airlines get shorter when
  the part is turned 90 or 180 degrees, and parts off a 90 degree angle.
- ``netlist_diff``: what changed between two compiled netlists, for a
  check before and after a schematic edit.

All lengths are mils. Pure functions, so they are tested on built boards.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from . import geom
from .model import LayoutBoard, Pad

#: Two ends closer than this are one joint.
JOIN_TOL = 0.05


def _r(v: float, nd: int = 2) -> float:
    return round(float(v), nd)


# ---------------------------------------------------------------------------
# Routing angles
# ---------------------------------------------------------------------------


def _off_grid(dx: float, dy: float) -> float:
    """Degrees from the nearest multiple of 45."""
    a = math.degrees(math.atan2(dy, dx)) % 45.0
    return min(a, 45.0 - a)


def _pad_holds(pads: list[Pad], x: float, y: float) -> bool:
    """Whether a joint lies inside a pad, where the corner is buried in it."""
    for p in pads:
        size = max((max(c.w, c.h) for c in p.copper), default=0.0)
        if size and math.hypot(p.x - x, p.y - y) <= size / 2:
            return True
    return False


def check_routing(board: LayoutBoard, angle_tol: float = 0.5, limit: int = 200) -> dict[str, Any]:
    """Off-angle segments and right-angle/acute corners of routed tracks.

    Only routing counts: tracks that belong to a footprint, keepouts and
    zero-length tracks are left out. A corner is a joint where exactly two
    tracks of one net on one layer meet; a joint with three or more is a
    T or a star, not a corner. A joint inside a pad or a via is left out,
    since the copper there covers the corner.
    """
    tracks = [
        t
        for t in board.tracks
        if not t.comp and not t.keepout and math.hypot(t.x2 - t.x1, t.y2 - t.y1) > JOIN_TOL
    ]
    off: list[dict[str, Any]] = []
    for t in tracks:
        dev = _off_grid(t.x2 - t.x1, t.y2 - t.y1)
        if dev > angle_tol:
            off.append(
                {
                    "net": t.net,
                    "layer": t.layer,
                    "from": [_r(t.x1), _r(t.y1)],
                    "to": [_r(t.x2), _r(t.y2)],
                    "degrees_off": _r(dev),
                }
            )

    ends: dict[tuple, list[tuple[float, float, float, float]]] = defaultdict(list)
    for t in tracks:
        for (x, y), (ox, oy) in (((t.x1, t.y1), (t.x2, t.y2)), ((t.x2, t.y2), (t.x1, t.y1))):
            key = (t.layer, t.net, round(x / JOIN_TOL), round(y / JOIN_TOL))
            ends[key].append((x, y, ox, oy))

    vias = [(v.x, v.y, v.diameter / 2) for v in board.vias]
    pads_by_net: dict[str, list[Pad]] = defaultdict(list)
    for p in board.pads:
        pads_by_net[p.net].append(p)

    corners: list[dict[str, Any]] = []
    for (layer, net, _kx, _ky), legs in ends.items():
        if len(legs) != 2:
            continue
        x, y = legs[0][0], legs[0][1]
        if any(math.hypot(vx - x, vy - y) <= r for vx, vy, r in vias):
            continue
        if _pad_holds(pads_by_net.get(net, []), x, y):
            continue
        a = math.atan2(legs[0][3] - y, legs[0][2] - x)
        b = math.atan2(legs[1][3] - y, legs[1][2] - x)
        angle = abs(math.degrees(a - b)) % 360.0
        angle = min(angle, 360.0 - angle)
        if angle < 90.0 - angle_tol:
            kind = "acute"
        elif angle <= 90.0 + angle_tol:
            kind = "right_angle"
        else:
            continue
        corners.append(
            {
                "net": net,
                "layer": layer,
                "at": [_r(x), _r(y)],
                "angle_deg": _r(angle, 1),
                "kind": kind,
            }
        )

    corners.sort(key=lambda c: c["angle_deg"])
    off.sort(key=lambda o: -o["degrees_off"])
    return {
        "checked_tracks": len(tracks),
        "off_angle_count": len(off),
        "acute_count": sum(c["kind"] == "acute" for c in corners),
        "right_angle_count": sum(c["kind"] == "right_angle" for c in corners),
        "off_angle": off[:limit],
        "corners": corners[:limit],
        "truncated": len(off) > limit or len(corners) > limit,
    }


# ---------------------------------------------------------------------------
# Pours
# ---------------------------------------------------------------------------


def _mean_width(outline, holes) -> float:
    """Twice the area over the perimeter: a strip's width, a disc's radius."""
    area = geom.ring_area(outline) - sum(geom.ring_area(h) for h in holes)
    perim = 0.0
    for ring in [outline, *holes]:
        n = len(ring)
        perim += sum(
            math.hypot(ring[(i + 1) % n][0] - ring[i][0], ring[(i + 1) % n][1] - ring[i][1])
            for i in range(n)
        )
    return 2 * area / perim if perim else 0.0


def _bbox_overlap(a, b) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _net_copper(board: LayoutBoard, layer: str, net: str) -> list[geom.Shape]:
    """Copper of one net on one layer that a poured piece can connect to."""
    shapes: list[geom.Shape] = []
    for p in board.pads:
        if p.net != net:
            continue
        # The copper on this layer; a through-hole pad reaches every
        # layer, so its first copper stands in where none is listed.
        c = next((c for c in p.copper if c.layer in (layer, "MultiLayer")), None)
        if c is None and p.hole and p.copper:
            c = p.copper[0]
        if c is not None:
            shapes.append(
                geom.pad_shape(
                    p.x, p.y, c.w, c.h, c.shape, p.rotation, c.corner_pct, (c.offset_x, c.offset_y)
                )
            )
    for v in board.vias:
        if v.net == net:
            shapes.append(geom.circle(v.x, v.y, v.layer_diameters.get(layer, v.diameter)))
    for t in board.tracks:
        if t.net == net and t.layer == layer and not t.keepout:
            shapes.append(geom.capsule(t.x1, t.y1, t.x2, t.y2, t.width))
    for r in board.regions:
        if r.net == net and r.layer == layer and r.kind == "copper" and len(r.outline) >= 3:
            shapes.append(geom.polygon(r.outline, r.holes))
    return shapes


def pour_report(
    board: LayoutBoard,
    hatch: dict[str, str] | None = None,
    min_area_sq_mils: float = 400.0,
    min_width_mils: float = 8.0,
    limit: int = 100,
) -> dict[str, Any]:
    """What each pour poured, and the problems in it.

    Pours are matched by name (the ``polygon:<name>`` source). ``hatch``
    maps a pour's name to its hatch style; a hatched pour's copper is
    tracks, so only its piece count is given and the island and sliver
    tests, which need solid pieces, are skipped for it.

    A piece is an island when it touches no pad, via, track or copper
    region of its own net on its layer: it is copper connected to
    nothing. A piece is a sliver when its area is under
    ``min_area_sq_mils`` or its mean width (twice the area over the
    perimeter) is under ``min_width_mils``.
    """
    hatch = hatch or {}
    pours: dict[str, dict[str, Any]] = {}
    for r in board.regions:
        if not r.source.startswith("polygon:"):
            continue
        name = r.source[len("polygon:") :]
        entry = pours.setdefault(
            name, {"name": name, "net": r.net, "layer": r.layer, "defined": False, "pieces": []}
        )
        if r.kind == "pour_boundary":
            entry["defined"] = True
            entry["net"] = r.net or entry["net"]
            entry["layer"] = r.layer or entry["layer"]
        elif r.kind == "pour":
            entry["pieces"].append(r)

    out: list[dict[str, Any]] = []
    for name, e in sorted(pours.items()):
        style = (hatch.get(name) or "").lower()
        solid = style in ("", "solid", "none")
        row: dict[str, Any] = {
            "name": name,
            "net": e["net"],
            "layer": e["layer"],
            "hatch_style": style or None,
            "pieces": len(e["pieces"]),
            "problems": [],
        }
        if not e["net"]:
            row["problems"].append("no_net")
        if not e["pieces"]:
            row["problems"].append("no_copper")
        if e["pieces"] and solid:
            area = sum(
                geom.ring_area(p.outline) - sum(geom.ring_area(h) for h in p.holes)
                for p in e["pieces"]
            )
            row["copper_sq_mils"] = _r(area, 0)
            own = _net_copper(board, e["layer"], e["net"]) if e["net"] else []
            islands, slivers = [], []
            for p in e["pieces"]:
                piece = geom.polygon(p.outline, p.holes)
                box = piece.bbox
                a = geom.ring_area(p.outline) - sum(geom.ring_area(h) for h in p.holes)
                w = _mean_width(p.outline, p.holes)
                at = [_r((box[0] + box[2]) / 2), _r((box[1] + box[3]) / 2)]
                if a < min_area_sq_mils or w < min_width_mils:
                    slivers.append({"at": at, "area_sq_mils": _r(a, 0), "mean_width_mils": _r(w)})
                if e["net"] and not any(
                    _bbox_overlap(box, s.bbox) and geom.clearance(piece, s) <= 0 for s in own
                ):
                    islands.append({"at": at, "area_sq_mils": _r(a, 0)})
            if islands:
                row["problems"].append("islands")
                row["islands"] = islands[:limit]
            if slivers:
                row["problems"].append("slivers")
                row["slivers"] = slivers[:limit]
        out.append(row)
    return {
        "pours": out,
        "count": len(out),
        "with_problems": sum(bool(r["problems"]) for r in out),
        "min_area_sq_mils": min_area_sq_mils,
        "min_width_mils": min_width_mils,
    }


# ---------------------------------------------------------------------------
# Two-pad part orientation
# ---------------------------------------------------------------------------


def _nearest(by_net: dict[str, list[Pad]], net: str, ref: str, x: float, y: float) -> float:
    best = math.inf
    for p in by_net.get(net, []):
        if p.comp != ref:
            best = min(best, math.hypot(p.x - x, p.y - y))
    return best


def check_orientation(
    board: LayoutBoard,
    min_saving_mils: float = 20.0,
    min_saving_pct: float = 15.0,
    limit: int = 100,
) -> dict[str, Any]:
    """Two-pad parts that would have shorter airlines turned 90 or 180 degrees.

    Advisory: an airline is the straight line from each pad to the nearest
    pad of its net on another part, so it ignores routing. A part is
    suggested only when turning it saves at least ``min_saving_mils`` and
    ``min_saving_pct`` percent. Parts at an angle that is not a multiple
    of 90 degrees are listed apart.
    """
    by_net: dict[str, list[Pad]] = defaultdict(list)
    by_comp: dict[str, list[Pad]] = defaultdict(list)
    for p in board.pads:
        if p.net:
            by_net[p.net].append(p)
        if p.comp:
            by_comp[p.comp].append(p)

    turns: list[dict[str, Any]] = []
    skewed: list[dict[str, Any]] = []
    checked = 0
    for c in board.components:
        pads = by_comp.get(c.ref, [])
        if len(pads) != 2:
            continue
        checked += 1
        rot = c.rotation % 360.0
        if min(rot % 90.0, 90.0 - rot % 90.0) > 0.5:
            skewed.append({"designator": c.ref, "rotation": _r(rot, 1)})
        a, b = pads
        if not a.net or not b.net:
            continue

        def cost(turn: float, a=a, b=b, c=c) -> float:
            total = 0.0
            for p in (a, b):
                dx, dy = p.x - c.x, p.y - c.y
                rad = math.radians(turn)
                x = c.x + dx * math.cos(rad) - dy * math.sin(rad)
                y = c.y + dx * math.sin(rad) + dy * math.cos(rad)
                total += _nearest(by_net, p.net, c.ref, x, y)
            return total

        now = cost(0.0)
        if not math.isfinite(now) or now <= 0:
            continue
        best_turn, best = 0.0, now
        for turn in (90.0, 180.0, 270.0):
            t = cost(turn)
            if t < best - 1e-6:
                best_turn, best = turn, t
        saving = now - best
        if best_turn and saving >= min_saving_mils and 100 * saving / now >= min_saving_pct:
            turns.append(
                {
                    "designator": c.ref,
                    "rotation": _r(rot, 1),
                    "turn_by": best_turn,
                    "suggested_rotation": _r((rot + best_turn) % 360.0, 1),
                    "airline_mils": _r(now, 1),
                    "after_mils": _r(best, 1),
                    "saving_mils": _r(saving, 1),
                }
            )
    turns.sort(key=lambda t: -t["saving_mils"])
    return {
        "checked": checked,
        "suggestions": turns[:limit],
        "suggestion_count": len(turns),
        "off_90": skewed[:limit],
        "off_90_count": len(skewed),
        "note": "Advisory: airlines are straight lines to the nearest pad "
        "of the net, not routed lengths.",
    }


# ---------------------------------------------------------------------------
# Netlist diff
# ---------------------------------------------------------------------------


def nets_from_nodes(nodes: Iterable[tuple[str, str, str, str]]) -> dict[str, list[str]]:
    """{net: sorted ["U1.3", ...]} from (component, pin, pin_name, net) rows."""
    nets: dict[str, set[str]] = defaultdict(set)
    for comp, pin, _name, net in nodes:
        nets[net].add(f"{comp}.{pin}")
    return {n: sorted(p) for n, p in sorted(nets.items())}


def netlist_diff(
    before: dict[str, list[str]], after: dict[str, list[str]], limit: int = 200
) -> dict[str, Any]:
    """What changed between two netlists.

    ``renamed``: a net whose pins are exactly another's before, under a new
    name. ``moved``: pins that are on another net now. ``gained``/``lost``:
    per net still present, the pins it gained or lost. ``added``/``removed``:
    nets only in one of the two (renames left out). Single pins that are on
    no net at all in one of the two show as ``connected``/``disconnected``.
    """
    pin_net_b = {p: n for n, pins in before.items() for p in pins}
    pin_net_a = {p: n for n, pins in after.items() for p in pins}
    only_b = set(before) - set(after)
    only_a = set(after) - set(before)
    by_pins_b = {tuple(before[n]): n for n in only_b}
    renamed = []
    for n in sorted(only_a):
        old = by_pins_b.get(tuple(after[n]))
        if old is not None:
            renamed.append({"from": old, "to": n})
    renamed_from = {r["from"] for r in renamed}
    renamed_to = {r["to"] for r in renamed}
    rename = {r["from"]: r["to"] for r in renamed}

    moved = []
    for p in sorted(set(pin_net_b) & set(pin_net_a)):
        nb, na = pin_net_b[p], pin_net_a[p]
        if rename.get(nb, nb) != na:
            moved.append({"pin": p, "from": nb, "to": na})
    disconnected = sorted(set(pin_net_b) - set(pin_net_a))
    connected = sorted(set(pin_net_a) - set(pin_net_b))

    changed = []
    for n in sorted(set(before) & set(after)):
        gained = sorted(set(after[n]) - set(before[n]))
        lost = sorted(set(before[n]) - set(after[n]))
        if gained or lost:
            changed.append({"net": n, "gained": gained, "lost": lost})
    added = sorted(only_a - renamed_to)
    removed = sorted(only_b - renamed_from)
    same = not (renamed or moved or disconnected or connected or changed or added or removed)
    return {
        "same": same,
        "nets_before": len(before),
        "nets_after": len(after),
        "renamed": renamed[:limit],
        "moved": moved[:limit],
        "changed": changed[:limit],
        "added": added[:limit],
        "removed": removed[:limit],
        "connected": connected[:limit],
        "disconnected": disconnected[:limit],
    }
