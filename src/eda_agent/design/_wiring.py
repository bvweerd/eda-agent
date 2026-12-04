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


def _bom_lookup(plan: DesignPlan) -> dict[str, tuple[str | None, str | None]]:
    """Map refdes -> (manufacturer, mpn) drawn from plan.bom for fallback.

    Built once per execution so the per-part lookup is O(1). Multiple BomLines
    can reference the same refdes only if there's a planner bug; first match
    wins.
    """
    lookup: dict[str, tuple[str | None, str | None]] = {}
    for line in plan.bom:
        for refdes in line.refdes_list:
            lookup.setdefault(refdes, (line.manufacturer, line.mpn))
    return lookup


def _part_parameters(
    part: Part,
    bom_lookup: dict[str, tuple[str | None, str | None]],
) -> dict[str, str]:
    """Build the parameter sub-object the Pascal handler will stamp.

    Resolution order for Manufacturer / MPN: Part fields win over BomLine
    fallback. Empty values are stripped so the Pascal side has nothing to
    skip and the IPC payload stays compact.
    """
    bom_mfr, bom_mpn = bom_lookup.get(part.refdes, (None, None))
    mfr = part.manufacturer or bom_mfr
    mpn = part.mpn or bom_mpn

    candidate: dict[str, str | None] = {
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
_POWER_RAIL_NAMES = frozenset(
    {
        "VCC",
        "VDD",
        "VEE",
        "VBAT",
        "VDDA",
        "VCCA",
        "AVDD",
        "AVCC",
        "AVEE",
        "VBUS",
        "VPP",
        "VDDIO",
        "VCCIO",
        "VREF",
        "VSYS",
        "VIO",
    }
)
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
    return "GND" in upper or upper in ("VSS", "VSSA", "EARTH", "PE")


def _is_power_net(net: Net) -> bool:
    """True if the net is a power rail -- by the is_power flag OR a recognised
    rail name. Conservative on names (explicit set + strict voltage token) so
    a signal net is never mistaken for a supply."""
    if net.is_power:
        return True
    upper = net.name.upper()
    return upper in _POWER_RAIL_NAMES or bool(_POWER_RAIL_RE.match(upper))
