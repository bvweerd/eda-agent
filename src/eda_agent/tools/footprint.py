# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Datasheet and package tools that need no editor, on every backend.

The client reads the datasheet; these make a misread number hard to miss
before a footprint is drawn from it:

* ``datasheet_fetch`` downloads the PDF once into the workspace and hands
  back its path and page count;
* ``datasheet_find_pages`` lists the pages that mention given words, by
  default where a land pattern is published;
* ``datasheet_view_page`` renders a region of a page to read a drawing;
* ``footprint_check_3d_model`` and ``footprint_compare_pinout`` check a
  built footprint's model and pad numbers against the datasheet.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from ..config import get_config

__all__ = ["register_footprint_tools"]


def register_footprint_tools(mcp):
    """Register the datasheet and package tools."""

    @mcp.tool()
    async def datasheet_fetch(url: str, part_number: str = "") -> dict[str, Any]:
        """Download a datasheet PDF into the workspace and return its path.

        Read the ``path`` yourself; nothing here parses the PDF. Files are
        cached under ``<workspace>/datasheets`` with a sidecar (URL, part
        number, SHA-256), so a repeat call is a ``cache: "hit"``; a copy
        whose hash no longer matches is fetched again. Refused, storing
        nothing: a non-http(s) URL, over 50 MB, no answer in 60 s, or a
        reply that is not a PDF (a login page); download those in a
        browser instead.

        Args:
            url: the datasheet's http or https URL, ideally the
                manufacturer's own.
            part_number: recorded in the sidecar, for the citation.

        Returns:
            ``{ok, path, sidecar, cache, url, final_url, sha256, size,
            pages, pages_approximate, pages_method, fetched_at}``. ``pages``
            is counted from the page objects in the file without a PDF
            parser and can be None or off for a compressed file.
        """
        from ..design.datasheet_fetch import fetch_datasheet

        return await asyncio.to_thread(fetch_datasheet, url, part_number)

    @mcp.tool()
    async def datasheet_find_pages(path: str, terms: list[str] | None = None) -> dict[str, Any]:
        """List the pages of a datasheet PDF that mention given words.

        With no ``terms`` it looks for where a manufacturer publishes its
        land pattern (land pattern, footprint, PCB layout, solder pad,
        stencil, ...). That is often far from the package outline, so call
        it before deciding a datasheet gives none, then read those pages.
        A scanned page has no text and is not found.

        Args:
            path: the PDF on disk (from datasheet_fetch, or a local file).
            terms: words or phrases to find, case ignored.

        Returns:
            ``{ok, path, pages_searched, terms, pages: [{page, lines}]}``,
            pages 1-based with up to three matching lines each.
        """
        from ..design.datasheet_search import LAND_PATTERN_TERMS, find_pages

        return await asyncio.to_thread(find_pages, path, terms or LAND_PATTERN_TERMS)

    @mcp.tool()
    async def datasheet_view_page(
        path: str, page: int, region: list[float] | None = None, dpi: int = 400
    ) -> dict[str, Any]:
        """Render part of a datasheet page as a zoomed image, to read a
        drawing's small numbers.

        A land-pattern figure read as a whole page is too small: a 0.75
        among 0.5 spacings or a stepped land corner is lost. Read the image
        it writes. Numbers printed as text in the region are also listed.

        Args:
            path: the PDF on disk.
            page: 1-based.
            region: [left, top, right, bottom] as fractions of the page
                from its top left, e.g. [0.3, 0.2, 0.75, 0.6]; empty is the
                whole page.
            dpi: 72 to 800 (default 400).

        Returns:
            ``{ok, png, width, height, region, dpi, numbers: [{value, at}]}``,
            ``at`` the number's place as fractions of the image.
        """
        from ..design.datasheet_render import render_region

        out = get_config().workspace_dir / "renders" / f"{Path(path).stem}_p{int(page)}.png"
        return await asyncio.to_thread(render_region, path, page, region, dpi, str(out))

    @mcp.tool()
    async def footprint_check_3d_model(
        step_path: str,
        pads: list[dict[str, Any]],
        rotation: float = 0.0,
        offset_x: float = 0.0,
        offset_y: float = 0.0,
        courtyard: list[float] | None = None,
        tolerance: float = 0.1,
        png_path: str = "",
    ) -> dict[str, Any]:
        """Check which way round a STEP model sits on a footprint, without
        opening the 3D view: its terminals against the pads, its body
        against the courtyard, and a picture from above.

        A linked model reports its box and height, which centres it but
        does not say that pin 1 is over pad 1 or that a module's antenna
        end is where the footprint has it. The model's terminals are the
        flat faces of its underside; placed as the 3D body is placed, each
        lies over a pad or does not. Lengths are given and returned in
        the session's unit, in the footprint's own coordinates.

        Args:
            step_path: the STEP file (the one lib_link_3d_model was given).
            pads: the footprint's pads, each ``{designator, x, y, x_size,
                y_size, rotation?}`` (lib_get_pad_geometry gives them).
            rotation: the body's turn about Z in degrees, as linked.
            offset_x, offset_y: the body's move after the turn, as linked.
                A model's own origin is often a corner of the part, so a
                body linked with no offsets sits off its pads.
            courtyard: ``[x0, y0, x1, y1]``, the footprint's courtyard or
                body outline. Give it whenever the body reaches past the
                pads on one side only (an antenna, a connector's shell):
                that side is what tells two turns apart when the pads
                read the same both ways.
            tolerance: how far a terminal's centre may lie outside its pad.
            png_path: where to write the picture; default the workspace's
                renders folder.

        Returns:
            ``ok`` (every pad has a terminal over it, no terminal lies off
            the pads, and the body stays inside the courtyard), ``pads``,
            ``terminals``, ``pads_without_terminal``, ``terminals_off_pads``,
            the body's box and how far it reaches past the pads on each
            side, how far it is outside the courtyard when it is, ``rotations`` (for each right-angle turn centred on
            the pads: how many pads are covered and the offsets that centre
            it), ``reason`` naming the turn and offsets that fit when this
            placement does not, ``note`` when the pads cannot tell two turns
            apart, and ``png``. READ THE PICTURE: pads outlined, terminals
            filled, pad 1 marked, the body dashed. A model drawn as one
            block has no terminals to read and is reported so.

        Needs FreeCAD (freecadcmd) to read the STEP file; it does not
        reach Altium.
        """
        from eda_agent.config import get_config
        from eda_agent.design.model_fit import fit_report

        out = png_path or str(
            get_config().workspace_dir / "renders" / f"{Path(step_path).stem}_fit.png"
        )
        return await asyncio.to_thread(
            fit_report,
            step_path,
            pads,
            rotation=rotation,
            offset_x=offset_x,
            offset_y=offset_y,
            tolerance=tolerance,
            courtyard=courtyard,
            png_path=out,
        )

    @mcp.tool()
    async def footprint_compare_pinout(
        path: str,
        page: int,
        pads: list[dict[str, Any]],
        region: list[float] | None = None,
        view: str = "top",
        dpi: int = 300,
    ) -> dict[str, Any]:
        """Check that every pad NUMBER sits where the datasheet's
        pin-layout figure puts that pin.

        The pin table ties a number to a name and the land-pattern
        drawing ties the lands to their sizes and gaps; neither ties a
        pad's number to its position, and a land-pattern drawing often
        labels pin 1 only. A footprint whose pins on one side are
        numbered the other way round passes both. The pin-layout figure
        prints every pin's number beside the pin: its labels are fitted
        onto the pads and every pad's nearest label must be its own
        number.

        Args:
            path: the datasheet PDF.
            page: the page of the pin-layout figure (the package seen
                from above or below with every pin numbered), not the
                land-pattern drawing.
            pads: the footprint as built, each ``{designator, x, y}``
                seen from above with y up (lib_get_pad_geometry). Pads
                sharing a number are checked as one.
            region: ``[left, top, right, bottom]`` as fractions of the
                page, the figure alone; leave out for the whole page.
            view: "top" or "bottom", the side the figure is drawn from.
                SAY WHICH: datasheets draw both, and a bottom view read
                as a top view mirrors the whole footprint.
            dpi: resolution of the picture written for you to look at.

        Returns:
            ``ok`` (every pad has its own number nearest to it and the
            figure fits the footprint the right way round), ``checked``,
            ``mismatches`` (``pad``, ``figure_has``), ``unlabelled`` (pads
            with no number near them: NOT checked, and ``ok`` is false),
            ``fit`` (how many labels placed the figure, how many were left
            out as not following the rest, the largest distance from a pad
            to its label in mm), ``png`` (the figure, to look at) and
            ``reason``. A figure that is a picture with no text is
            reported, not passed.
        """
        from eda_agent.config import get_config
        from eda_agent.design.datasheet_render import render_region
        from eda_agent.design.pinout_fit import check_pinout

        out = get_config().workspace_dir / "renders" / f"{Path(path).stem}_p{int(page)}_pinout.png"
        fig = await asyncio.to_thread(render_region, path, page, region, dpi, str(out))
        if not fig.get("ok"):
            return fig
        result = check_pinout(pads, fig.get("labels", []), view)
        result["png"] = fig.get("png")
        result["page"] = int(page)
        return result
