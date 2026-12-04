# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Pure-Python helpers shared by executor.py and pipeline.py.

The legacy ``executor.py`` and the new canvas-based ``pipeline.py``
both need: BOM/parameter resolution, net-representation rules (port vs
wire vs label), ground-style heuristics, junction detection, and the
project-stem-namespaced sheet path. Keeping two copies risks drift.

This module is the single source of truth; both callers import from
here. The helpers are name-mangled with a leading underscore for the
legacy executor's expectations; the pipeline imports them under the
same names so a future un-mangling pass can flip both at once.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from eda_agent.design.plan import DesignPlan, Net, Part


def _sheet_path(project_path: Path, sheet_name: str) -> Path:
    """Default SchDoc path for a plan-declared sheet.

    Namespaced by the project stem so two projects in the same workspace can
    both declare a sheet called 'main' without colliding on disk. Without the
    namespace, calling design.execute_plan twice with two different .PrjPcb
    paths but the same plan.sheets[].name silently writes the second design
    onto the first one's SchDoc, mixing parts from two unrelated projects.
    """
    return project_path.parent / f"{project_path.stem}__{sheet_name}.SchDoc"


def _bom_lookup(plan: DesignPlan) -> dict[str, tuple[Optional[str], Optional[str]]]:
    """Map refdes -> (manufacturer, mpn) drawn from plan.bom for fallback.

    Built once per execution so the per-part lookup is O(1). Multiple BomLines
    can reference the same refdes only if there's a planner bug; first match
    wins.
    """
    lookup: dict[str, tuple[Optional[str], Optional[str]]] = {}
    for line in plan.bom:
        for refdes in line.refdes_list:
            lookup.setdefault(refdes, (line.manufacturer, line.mpn))
    return lookup


def _part_parameters(
    part: Part,
    bom_lookup: dict[str, tuple[Optional[str], Optional[str]]],
) -> dict[str, str]:
    """Build the parameter sub-object the Pascal handler will stamp.

    Resolution order for Manufacturer / MPN: Part fields win over BomLine
    fallback. Empty values are stripped so the Pascal side has nothing to
    skip and the IPC payload stays compact.
    """
    bom_mfr, bom_mpn = bom_lookup.get(part.refdes, (None, None))
    mfr = part.manufacturer or bom_mfr
    mpn = part.mpn or bom_mpn

    candidate: dict[str, Optional[str]] = {
        "Value": part.value,
        "Manufacturer": mfr,
        "Manufacturer Part Number": mpn,
        "Footprint": part.footprint,
    }
    return {k: v for k, v in candidate.items() if v}


# Explicit power-rail net names (uppercased) recognised when the planner names
# a rail conventionally but omits is_power. Kept to unambiguous supply rails so
# a signal that merely contains a voltage (e.g. "ADC_2V5_REF") is NOT pulled
# onto a port glyph.
_POWER_RAIL_NAMES = frozenset({
    "VCC", "VDD", "VEE", "VBAT", "VDDA", "VCCA", "AVDD", "AVCC", "AVEE",
    "VBUS", "VPP", "VDDIO", "VCCIO", "VREF", "VSYS", "VIO",
})
# Bare voltage-rail tokens: V5, V12, V3V3, P3V3, V1V8 (a letter-led name the
# plan schema allows, all-digits-after). Anchored so suffixes like "_SENSE"
# break the match.
_POWER_RAIL_RE = re.compile(r"^[VP][0-9]+([VP][0-9]+)?$")


def _is_ground_net(net: Net) -> bool:
    """True if the net is ground -- by the is_ground flag OR an unambiguous
    ground name (GND family, VSS, EARTH/PE). Mirrors the name heuristic the
    port emitter already uses so representation and styling agree."""
    if net.is_ground:
        return True
    upper = net.name.upper()
    return ("GND" in upper or upper in ("VSS", "VSSA", "EARTH", "PE"))


def _is_power_net(net: Net) -> bool:
    """True if the net is a power rail -- by the is_power flag OR a recognised
    rail name. Conservative on names (explicit set + strict voltage token) so
    a signal net is never mistaken for a supply."""
    if net.is_power:
        return True
    upper = net.name.upper()
    return upper in _POWER_RAIL_NAMES or bool(_POWER_RAIL_RE.match(upper))


def _net_representation(
    net: Net,
    refdes_to_zone: dict[str, Optional[str]],
) -> str:
    """Pick the visual representation for a net per discipline rule 3.

    Three-tier priority:
      1. power or ground (the ``is_power``/``is_ground`` flag OR a
         recognised rail name -- see ``_is_power_net`` / ``_is_ground_net``)
         -> ``'port'``: power-port glyph at every pin (cluster-consolidated
         by the caller). Name detection keeps a conventionally-named rail
         (``GND``, ``VCC``, ``V3V3``) off the wire/label path even when the
         planner forgets the flag.
      2. ``force_label=True`` -> ``'label_per_pin'``: planner-driven
         override for an intra-block net that would tangle as a wire.
      3. All pins share one zone (functional block) -> ``'wire'``: route
         pins together with wires; no label.
      4. Otherwise (pins span multiple zones, or some pins are unzoned
         while others are in a zone) -> ``'label_per_pin'``: one net
         label at each pin, no inter-pin wires.

    A net whose pins are ALL unzoned (every component has ``zone=None``)
    falls through to ``'wire'`` because they share the implicit "no zone"
    group. This keeps current behaviour for plans that don't define
    zones yet: the executor still wires them together. Once the planner
    assigns zones, the rule kicks in.

    ``force_wires=True`` beats everything, including the rail-name
    heuristic, and is the planner's explicit way to demand a drawn wire.
    """
    if getattr(net, "force_wires", False):
        return "wire"
    if _is_power_net(net) or _is_ground_net(net):
        return "port"
    if net.force_label:
        return "label_per_pin"
    zones = {refdes_to_zone.get(p.refdes) for p in net.pins}
    if len(zones) == 1:
        return "wire"
    return "label_per_pin"
