# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Match the parts of one channel to the parts of another.

The mapping ``pcb_copy_component_placement`` and ``pcb_replicate_layout``
take, worked out instead of typed. Each part starts with a label of its
footprint, comment and pad count; then, a few rounds over, each part's
label takes in, per pad, the labels and pad names of the parts its net
reaches within the same group (and whether the net leaves the group, as
GND does). Parts of the two groups with the same final label are the
same part of the circuit. Where several share a label (four identical
decoupling capacitors), the one placed like the source, relative to the
pairs already matched, is taken.
"""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from typing import Any

from .model import LayoutBoard

ROUNDS = 4


def _h(obj: Any) -> str:
    return hashlib.sha1(repr(obj).encode()).hexdigest()[:16]


def _labels(board: LayoutBoard, group: list[str]) -> dict[str, str]:
    members = set(group)
    comps = {c.ref: c for c in board.components if c.ref in members}
    pads = [p for p in board.pads if p.comp in members]
    net_all: dict[str, set[str]] = defaultdict(set)
    for p in board.pads:
        if p.net:
            net_all[p.net].add(p.comp)
    on_net: dict[str, list] = defaultdict(list)
    for p in pads:
        if p.net:
            on_net[p.net].append(p)
    by_comp: dict[str, list] = defaultdict(list)
    for p in pads:
        by_comp[p.comp].append(p)

    label = {ref: _h((c.footprint, c.comment, len(by_comp[ref]))) for ref, c in comps.items()}
    for _ in range(ROUNDS):
        nxt = {}
        for ref in comps:
            sig = []
            for p in by_comp[ref]:
                if not p.net:
                    sig.append((p.name, "nc"))
                    continue
                others = sorted(
                    (label[q.comp], q.name)
                    for q in on_net[p.net]
                    if not (q.comp == ref and q.name == p.name)
                )
                leaves = bool(net_all[p.net] - members)
                sig.append((p.name, tuple(others), leaves))
            nxt[ref] = _h((label[ref], tuple(sorted(sig))))
        label = nxt
    return label


def match_channels(board: LayoutBoard, source: list[str], dest: list[str]) -> dict[str, Any]:
    """{source designator: dest designator}, with what could not be matched."""
    comps = {c.ref: c for c in board.components}
    missing = sorted({r for r in [*source, *dest] if r not in comps})
    source = [r for r in source if r in comps]
    dest = [r for r in dest if r in comps and r not in set(source)]
    ls, ld = _labels(board, source), _labels(board, dest)
    groups_s: dict[str, list[str]] = defaultdict(list)
    groups_d: dict[str, list[str]] = defaultdict(list)
    for r in source:
        groups_s[ls[r]].append(r)
    for r in dest:
        groups_d[ld[r]].append(r)

    mapping: dict[str, str] = {}
    for lab, ss in groups_s.items():
        dd = groups_d.get(lab, [])
        if len(ss) == 1 and len(dd) == 1:
            mapping[ss[0]] = dd[0]

    # Ties: place by the transform the unique pairs give (a shift and a
    # turn taken from the first two pairs that are apart; a shift alone
    # from one pair).
    pairs = [(comps[s], comps[d]) for s, d in mapping.items()]
    angle, (ox, oy) = 0.0, (0.0, 0.0)
    if pairs:
        a, b = pairs[0]
        far = next(((s, d) for s, d in pairs[1:] if math.hypot(s.x - a.x, s.y - a.y) > 1.0), None)
        if far:
            s2, d2 = far
            angle = math.atan2(d2.y - b.y, d2.x - b.x) - math.atan2(s2.y - a.y, s2.x - a.x)
        ox, oy = a.x, a.y
        tx, ty = b.x, b.y
    else:
        tx, ty = 0.0, 0.0

    def where(ref: str) -> tuple[float, float]:
        c = comps[ref]
        dx, dy = c.x - ox, c.y - oy
        return (
            tx + dx * math.cos(angle) - dy * math.sin(angle),
            ty + dx * math.sin(angle) + dy * math.cos(angle),
        )

    ambiguous = []
    taken = set(mapping.values())
    for lab, ss in groups_s.items():
        open_s = [s for s in ss if s not in mapping]
        free = [d for d in groups_d.get(lab, []) if d not in taken]
        if not open_s or not free:
            continue
        if not pairs:
            ambiguous.append({"source": sorted(open_s), "candidates": sorted(free)})
            continue
        for s in sorted(open_s, key=lambda r: where(r)):
            if not free:
                break
            px, py = where(s)
            best = min(free, key=lambda d: math.hypot(comps[d].x - px, comps[d].y - py))
            mapping[s] = best
            taken.add(best)
            free.remove(best)

    unmatched = sorted(s for s in source if s not in mapping)
    return {
        "mapping": dict(sorted(mapping.items())),
        "matched": len(mapping),
        "unmatched_source": unmatched,
        "unmatched_dest": sorted(set(dest) - set(mapping.values())),
        "ambiguous": ambiguous,
        "missing": missing,
        "turn_deg": round(math.degrees(angle) % 360.0, 3),
    }
