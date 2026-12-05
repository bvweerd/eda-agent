# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Structured schematic netlist for KiCad, via ``kicad-cli sch export netlist``.

KiCad's IPC API does not hand back a netlist, so the intended (schematic)
connectivity is obtained by exporting the KiCad XML netlist and parsing it into
plain components + nets. This is the schematic's view of connectivity, distinct
from the PCB-derived netlist the review engine reconstructs from copper.
"""

from __future__ import annotations

import os
import tempfile
from typing import Any

import defusedxml.ElementTree as safe_xml

from .kicad_export import run_cli


def parse_kicadxml_netlist(xml_path: str) -> dict[str, Any]:
    """Parse a KiCad XML netlist file into components and nets."""
    root = safe_xml.parse(xml_path).getroot()

    components: list[dict[str, Any]] = []
    comps = root.find("components")
    if comps is not None:
        for c in comps.findall("comp"):
            components.append(
                {
                    "reference": c.get("ref", ""),
                    "value": c.findtext("value") or "",
                    "footprint": c.findtext("footprint") or "",
                }
            )

    nets: list[dict[str, Any]] = []
    nsec = root.find("nets")
    if nsec is not None:
        for n in nsec.findall("net"):
            nodes = [
                {"reference": nd.get("ref", ""), "pin": nd.get("pin", "")}
                for nd in n.findall("node")
            ]
            nets.append(
                {
                    "name": n.get("name", ""),
                    "class": n.get("class", ""),
                    "code": n.get("code", ""),
                    "nodes": nodes,
                }
            )
    return {"components": components, "nets": nets}


async def get_schematic_netlist(cli_path: str, sch_path: str) -> dict[str, Any]:
    """Export the schematic's KiCad XML netlist and parse it."""
    fd, out = tempfile.mkstemp(suffix=".net.xml", prefix="eda_agent_")
    os.close(fd)
    try:
        result = await run_cli(
            cli_path,
            ["sch", "export", "netlist", "--format", "kicadxml", "--output", out, sch_path],
        )
        if result["returncode"] != 0:
            raise RuntimeError(
                result.get("stderr") or result.get("stdout") or "netlist export failed"
            )
        return parse_kicadxml_netlist(out)
    finally:
        try:
            os.remove(out)
        except OSError:
            pass
