# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Checks and pictures of SAVED schematics that need no running Altium.

Drafting checks per sheet (``schdoc/drafting.py``), the sheet hierarchy
of a project (``schdoc/hierarchy.py``) and a picture of a sheet
(``schdoc/render.py``), all ported from coffeenmusic/altium-mcp. They read the files on disk, so unsaved edits in
Altium are not seen: save first.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any


def _sheets_of(path: Path) -> list[Path] | None:
    """The .SchDoc files ``path`` names: a sheet, a project's sheets or a
    folder's sheets. None when it is none of those."""
    from ..schdoc import drafting
    if path.is_dir():
        return sorted(path.glob("*.SchDoc"))
    if path.suffix.lower() == ".prjpcb" and path.is_file():
        return drafting.project_sheets(path)
    if path.suffix.lower() == ".schdoc" and path.is_file():
        return [path]
    return None


def check_drafting(path: str, max_issues_per_sheet: int = 150) -> dict[str, Any]:
    from ..schdoc import drafting
    sheets = _sheets_of(Path(path))
    if sheets is None:
        return {"success": False, "error": f"not a .SchDoc, .PrjPcb or folder: {path}"}
    results: list[dict[str, Any]] = []
    totals: dict[str, int] = {}
    for sheet in sheets:
        if not Path(sheet).is_file():
            results.append({"sheet": str(sheet), "error": "listed in the project but "
                            "not on disk: save it in Altium first"})
            continue
        try:
            r = drafting.check_sheet(sheet)
        except Exception as exc:  # noqa: BLE001 - one bad sheet is reported, not fatal
            results.append({"sheet": str(sheet), "error": f"{type(exc).__name__}: {exc}"})
            continue
        for kind, n in r["issue_counts"].items():
            totals[kind] = totals.get(kind, 0) + n
        if len(r["issues"]) > max_issues_per_sheet:
            r["issues"] = r["issues"][:max_issues_per_sheet]
            r["truncated"] = True
        results.append(r)
    return {"success": True, "sheets": len(sheets), "issue_counts": totals,
            "results": results}


def check_hierarchy(project: str, min_severity: str = "warning",
                    max_issues: int = 300) -> dict[str, Any]:
    from ..schdoc import hierarchy
    p = Path(project)
    if p.suffix.lower() != ".prjpcb" or not p.is_file():
        return {"success": False, "error": f"not a .PrjPcb: {project}"}
    if min_severity not in hierarchy.SEVERITY_ORDER:
        return {"success": False, "error": "min_severity must be error, warning or info"}
    return {"success": True, **hierarchy.check_hierarchy(
        p, max_issues=max_issues, min_severity=min_severity)}


def render_file(sheet_path: str, bbox: list[float] | None = None, dpi: float = 150,
                unit: str = "mil", out_path: str = "") -> tuple[dict[str, Any], bytes | None]:
    """The reply and the PNG of a saved sheet (None when it failed)."""
    import io

    from ..schdoc.reader import read_schdoc
    from ..schdoc.render import render_sheet
    from ..units import MM_PER_MIL
    path = Path(sheet_path)
    if path.suffix.lower() != ".schdoc" or not path.is_file():
        return {"success": False, "error": f"not a .SchDoc file: {sheet_path}"}, None
    if unit not in ("mil", "mm"):
        return {"success": False, "error": "unit is mil or mm"}, None
    box = None
    if bbox:
        if len(bbox) != 4:
            return {"success": False, "error": "bbox must be [x1, y1, x2, y2]"}, None
        k = 1 / MM_PER_MIL if unit == "mm" else 1.0
        box = [float(v) * k for v in bbox]
    try:
        image, info = render_sheet(read_schdoc(path), box, dpi)
    except (ValueError, OSError) as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}, None
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    reply: dict[str, Any] = {"success": True, "sheet_path": str(path), **info,
                             "bbox_unit": "mil"}
    if out_path:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(buf.getvalue())
        reply["out_path"] = out_path
    return reply, buf.getvalue()


def register_schdoc_check_tools(mcp):
    """Register the checks on saved schematics."""

    @mcp.tool()
    async def sch_check_drafting(path: str, max_issues_per_sheet: int = 150) -> dict[str, Any]:
        """Check saved schematic sheets for drafting problems that make them
        hard to read. Reads the SAVED files, no Altium needed: save first.

        Issue types, most important first: pin_tap (a two-pin part joins
        its net at its own pin), label_not_at_end, label_justification,
        label_orientation, label_off_wire, dangling_wire, pin_off_grid (pins
        a few microns off the grid, so wires to them come out slanted),
        slanted_wire, wire_through_body, sheet_entry_margin,
        sheet_symbol_text, text_overlap. Issues carry a ``suggest`` with the
        fix where one is clear (the label's end point, an on-grid position,
        text placements that collide with nothing).

        Coordinates are in the sheet's unit ("unit": mm on a metric grid,
        otherwise mil), Altium's origin at the bottom left.

        Args:
            path: a .SchDoc, a .PrjPcb (every sheet it lists) or a folder
                (every .SchDoc in it, not recursive).
            max_issues_per_sheet: cap on the issues listed per sheet; the
                counts are always complete.
        """
        return await asyncio.to_thread(check_drafting, path, max_issues_per_sheet)

    @mcp.tool()
    async def proj_check_hierarchy(project: str, min_severity: str = "warning",
                                   max_issues: int = 300) -> dict[str, Any]:
        """Check that a project's sheets connect: every sheet entry against
        the ports of its child sheet, harness types and harness definitions.
        Reads the SAVED files, no Altium needed: save first.

        Errors: probable_pair (an entry and a port that belong together
        under different names; ``suggest`` names the rename),
        harness_type_mismatch, harness_conflict, harness_type_undefined,
        signal_harness_untyped (located, unlike the ERC's message),
        signal_harness_type_conflict, child_sheet_missing,
        sheet_symbol_without_file. Warnings: entry_without_port,
        port_without_entry, io_mismatch, io_unspecified, name_case,
        duplicate_entry, child_not_in_project, entry_unwired,
        harness_file_stale, harness_file_missing. Info:
        entry_matches_power_port, harness_order, top_sheet_ports,
        sheet_not_in_hierarchy, harness_file_not_in_project.

        Locations are in mils, Altium's origin at the bottom left; sheet
        symbols are named by designator and location (symbol_at).

        Args:
            project: the .PrjPcb.
            min_severity: "error", "warning" or "info", the least severe
                issues listed. Counts always cover every severity.
            max_issues: cap on the issues listed.
        """
        try:
            return await asyncio.to_thread(check_hierarchy, project, min_severity, max_issues)
        except Exception as exc:  # noqa: BLE001 - reported to the caller
            return {"success": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    async def sch_render_file(sheet_path: str, bbox: list[float] | None = None,
                              dpi: float = 150, unit: str = "mil",
                              out_path: str = "") -> Any:
        """Draw a SAVED schematic sheet, or part of it, as a picture: wires,
        buses, junctions, component bodies with pins, net labels, power
        ports, ports, sheet symbols and visible texts. Returns the picture
        itself, so you see it.

        Read from the .SchDoc file: Altium need not run or have the sheet
        open, and nothing in Altium moves. Unsaved changes are not shown:
        save first. For the sheet as Altium draws it, with what is not yet
        saved, use ``app_screenshot``.

        Args:
            sheet_path: Full path of the .SchDoc.
            bbox: [x1, y1, x2, y2] in sheet coordinates (origin at the
                bottom left), in ``unit``. Default: everything drawn.
            dpi: Pixels per inch of sheet (default 150); lowered so the
                longer side stays within 4000 pixels.
            unit: "mil" (default) or "mm", for ``bbox``.
            out_path: Also write the full-size PNG here (optional).

        Returns:
            ``bbox`` drawn (mils), ``dpi``, ``size_px``; then the picture.
        """
        from .images import with_picture
        reply, png = await asyncio.to_thread(render_file, sheet_path, bbox, dpi, unit, out_path)
        return reply if png is None else with_picture(reply, png)
