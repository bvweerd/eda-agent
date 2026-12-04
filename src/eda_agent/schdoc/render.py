# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Ported from coffeenmusic/altium-mcp (server/render.py), MIT License,
# Copyright (c) 2025 Siddharth Ahuja; see LICENSES/altium-mcp-MIT.txt.
"""A picture of a SAVED schematic sheet, drawn from the .SchDoc file.

Nothing in Altium moves or comes to the front, and the sheet need not be
open; changes not yet saved in Altium are not shown. Draws wires, buses,
junctions, component bodies (the part and display mode shown) with pins,
net labels, power ports, ports, sheet symbols and visible texts.
"""

from __future__ import annotations

from typing import Any

from PIL import Image, ImageDraw, ImageFont

from .drafting import EM_PER_POINT, PIN_DIR, text_box
from .reader import coord

#: Longest side in pixels; dpi is lowered to stay under it.
MAX_PIXELS = 4000

# Colours close to Altium's defaults.
SCH_BACKGROUND = (255, 255, 252)
WIRE = (0, 0, 160)
BODY_LINE = (128, 0, 0)
BODY_FILL = (255, 255, 176)
TEXT = (0, 0, 0)
LABEL = (128, 0, 0)
PORT_FILL = (255, 255, 176)
JUNCTION = (0, 0, 160)
POWER = (0, 0, 0)
NO_ERC = (255, 0, 0)

Colour = tuple[int, int, int]
Point = tuple[float, float]


class Canvas:
    """A box in sheet units (mils) mapped to pixels, y up."""

    def __init__(self, bbox: Any, dpi: float, background: Colour, margin: float = 0.0):
        x1, y1, x2, y2 = bbox
        self.x0, self.y0 = min(x1, x2) - margin, min(y1, y2) - margin
        self.x1, self.y1 = max(x1, x2) + margin, max(y1, y2) + margin
        span = max(self.x1 - self.x0, self.y1 - self.y0, 1e-6)
        self.dpi = float(dpi)
        if span * self.dpi / 1000.0 > MAX_PIXELS:
            self.dpi = MAX_PIXELS * 1000.0 / span
        self.k = self.dpi / 1000.0  # pixels per mil
        self.size = (
            max(1, round((self.x1 - self.x0) * self.k)),
            max(1, round((self.y1 - self.y0) * self.k)),
        )
        self.image = Image.new("RGB", self.size, background)

    def p(self, x: float, y: float) -> Point:
        return ((x - self.x0) * self.k, (self.y1 - y) * self.k)

    def d(self, v: float) -> float:
        return v * self.k


def _font(px: float, name: str = "arial.ttf") -> Any:
    size = max(6, round(px))
    for candidate in (name, "arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _colour(value: Any, default: Colour) -> Colour:
    """Altium stores colours as BGR integers."""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return default
    return (v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF)


def _int(r: dict, key: str, default: int = 0) -> int:
    return int(r.get(key, default) or default)


def render_sheet(
    records: list[dict], bbox: Any = None, dpi: float = 150
) -> tuple[Image.Image, dict[str, Any]]:
    """Draw a sheet's records (``reader.read_schdoc``) inside ``bbox``
    [x1, y1, x2, y2] in mils, or the whole drawing."""
    hdr = next((r for r in records if r and r.get("RECORD") == "31"), {})
    fonts = {
        i: (hdr.get(f"FONTNAME{i}", "Times New Roman"), float(hdr.get(f"SIZE{i}", 10) or 10))
        for i in range(1, _int(hdr, "FONTIDCOUNT") + 1)
    }
    # The sheet template (record 39) and everything it owns
    skip = {i for i, r in enumerate(records) if r and r.get("RECORD") == "39"}
    for i, r in enumerate(records):
        if r and "OWNERINDEX" in r and int(r["OWNERINDEX"]) + 1 in skip:
            skip.add(i)
    comps = {
        i: (_int(r, "CURRENTPARTID", 1), _int(r, "DISPLAYMODE"))
        for i, r in enumerate(records)
        if r and r.get("RECORD") == "1"
    }

    def visible(r: dict) -> bool:
        o = int(r["OWNERINDEX"]) + 1 if "OWNERINDEX" in r else None
        if o not in comps:
            return True
        part, mode = comps[o]
        return (
            _int(r, "OWNERPARTID", -1) in (-1, 0, part) and _int(r, "OWNERPARTDISPLAYMODE") == mode
        )

    def pts(r: dict) -> list[Point]:
        n = _int(r, "LOCATIONCOUNT")
        return [(coord(r, f"X{k}"), coord(r, f"Y{k}")) for k in range(1, n + 1)]

    items = [
        r
        for i, r in enumerate(records)
        if r
        and i not in skip
        and visible(r)
        and r.get("RECORD") not in ("31", "39", "1")
        and r.get("ISHIDDEN") != "T"
    ]
    auto = bbox is None
    if auto:
        bbox = _extent(items, pts)
    cv = Canvas(bbox, dpi, SCH_BACKGROUND, margin=100 if auto else 0)
    draw = ImageDraw.Draw(cv.image)
    lw = max(1, round(cv.d(10)))

    def text(
        x: float,
        y: float,
        s: str,
        font_id: Any = 1,
        orientation: int = 0,
        justification: int = 0,
        colour: Colour = TEXT,
    ) -> None:
        name, size = fonts.get(int(font_id or 1), ("Times New Roman", 10))
        h = size * EM_PER_POINT
        font = _font(cv.d(h), "times.ttf" if "times" in name.lower() else "arial.ttf")
        w = draw.textlength(s, font=font) / cv.k if s else 0
        box = text_box(x, y, w, h, orientation % 4, justification)
        if orientation % 2 == 0:
            draw.text(cv.p(box.l, box.t), s, fill=colour, font=font)
        else:
            tile = Image.new(
                "RGBA", (max(1, int(cv.d(w)) + 2), max(1, int(cv.d(h)) + 4)), (0, 0, 0, 0)
            )
            ImageDraw.Draw(tile).text((1, 0), s, fill=colour, font=font)
            tile = tile.rotate(90 * (orientation % 4), expand=True)
            ax, ay = cv.p(box.l, box.t)
            cv.image.paste(tile, (int(ax), int(ay)), tile)

    def rect(a: Point, b: Point) -> list[float]:
        return [min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])]

    counts: dict[str, int] = {}
    for r in items:
        k = r.get("RECORD", "")
        x, y = coord(r, "LOCATION.X"), coord(r, "LOCATION.Y")
        line = _colour(r.get("COLOR"), BODY_LINE)
        solid = _colour(r.get("AREACOLOR"), BODY_FILL) if r.get("ISSOLID") == "T" else None
        counts[k] = counts.get(k, 0) + 1
        if k == "27":  # wire
            draw.line([cv.p(*p) for p in pts(r)], fill=WIRE, width=lw, joint="curve")
        elif k == "26":  # bus
            draw.line([cv.p(*p) for p in pts(r)], fill=WIRE, width=lw * 3, joint="curve")
        elif k in ("6", "5"):  # polyline, bezier (as its control polygon)
            draw.line([cv.p(*p) for p in pts(r)], fill=line, width=lw)
        elif k == "7":  # polygon
            poly = [cv.p(*q) for q in pts(r)]
            if len(poly) >= 3:
                draw.polygon(poly, fill=solid, outline=line, width=lw)
        elif k in ("14", "10"):  # rectangle, rounded rectangle
            draw.rectangle(
                rect(cv.p(x, coord(r, "CORNER.Y")), cv.p(coord(r, "CORNER.X"), y)),
                fill=solid,
                outline=line,
                width=lw,
            )
        elif k == "13":  # line
            draw.line(
                [cv.p(x, y), cv.p(coord(r, "CORNER.X"), coord(r, "CORNER.Y"))], fill=line, width=lw
            )
        elif k in ("8", "12", "11"):  # ellipse, arc, elliptical arc
            rx = coord(r, "RADIUS")
            ry = coord(r, "SECONDARYRADIUS") or rx
            box = rect(cv.p(x - rx, y + ry), cv.p(x + rx, y - ry))
            if k == "8":
                draw.ellipse(box, fill=solid, outline=line, width=lw)
            else:
                a0 = float(r.get("STARTANGLE", 0) or 0)
                a1 = float(r.get("ENDANGLE", 360) or 360)
                draw.arc(box, start=-a1, end=-a0, fill=line, width=lw)
        elif k == "2":  # pin
            cong = _int(r, "PINCONGLOMERATE")
            d = PIN_DIR[cong & 3]
            length = coord(r, "PINLENGTH")
            draw.line([cv.p(x, y), cv.p(x + d[0] * length, y + d[1] * length)], fill=TEXT, width=lw)
            name, number = r.get("NAME", ""), r.get("DESIGNATOR", "")
            vertical = (cong & 3) in (1, 3)
            # PINCONGLOMERATE: 0x08 shows the name, 0x10 the number
            if name.strip() and cong & 0x08:
                # The name sits inside the body, next to the pin's base
                just = (3 if d[1] > 0 else 5) if vertical else (5 if d[0] > 0 else 3)
                text(x - d[0] * 20, y - d[1] * 20, name, 1, 1 if vertical else 0, just)
            if number and cong & 0x10:
                text(
                    x + d[0] * length / 2,
                    y + d[1] * length / 2 + (0 if vertical else 5),
                    number,
                    1,
                    1 if vertical else 0,
                    1,
                )
        elif k == "29":  # junction
            draw.ellipse(rect(cv.p(x - 15, y + 15), cv.p(x + 15, y - 15)), fill=JUNCTION)
        elif k == "25":  # net label
            text(
                x,
                y,
                r.get("TEXT", ""),
                r.get("FONTID", 1),
                _int(r, "ORIENTATION"),
                _int(r, "JUSTIFICATION"),
                LABEL,
            )
        elif k in ("4", "34", "41") and r.get("TEXT") and not r["TEXT"].startswith("="):
            text(
                x,
                y,
                r["TEXT"],
                r.get("FONTID", 1),
                _int(r, "ORIENTATION"),
                _int(r, "JUSTIFICATION"),
                _colour(r.get("COLOR"), TEXT),
            )
        elif k == "17":  # power port
            o = _int(r, "ORIENTATION") % 4
            d = PIN_DIR[o]
            bx, by = x + d[0] * 50, y + d[1] * 50
            draw.line([cv.p(x, y), cv.p(bx, by)], fill=POWER, width=lw)
            draw.line(
                [cv.p(bx - d[1] * 50, by - d[0] * 50), cv.p(bx + d[1] * 50, by + d[0] * 50)],
                fill=POWER,
                width=lw * 2,
            )
            text(
                bx + d[0] * 20,
                by + d[1] * 20,
                r.get("TEXT", ""),
                r.get("FONTID", 1),
                0,
                {0: 3, 1: 1, 2: 5, 3: 7}[o],
            )
        elif k == "18":  # port
            w = coord(r, "WIDTH") or 300
            h = coord(r, "HEIGHT") or 100
            if _int(r, "STYLE") in (4, 5, 6, 7):  # vertical ports run up from the location
                box = rect(cv.p(x - h / 2, y + w), cv.p(x + h / 2, y))
            else:
                box = rect(cv.p(x, y + h / 2), cv.p(x + w, y - h / 2))
            draw.rectangle(box, fill=_colour(r.get("AREACOLOR"), PORT_FILL), outline=TEXT, width=lw)
            text(x + 20, y, r.get("NAME", ""), r.get("FONTID", 1), 0, 3)
        elif k == "15":  # sheet symbol
            draw.rectangle(
                rect(cv.p(x, y), cv.p(x + coord(r, "XSIZE"), y - coord(r, "YSIZE"))),
                fill=_colour(r.get("AREACOLOR"), BODY_FILL),
                outline=line,
                width=lw,
            )
        elif k in ("32", "33") and r.get("TEXT"):  # sheet name, file name
            text(x, y, r["TEXT"], r.get("FONTID", 1), _int(r, "ORIENTATION"), 0)
        elif k == "22":  # no-ERC
            draw.line([*cv.p(x - 25, y - 25), *cv.p(x + 25, y + 25)], fill=NO_ERC, width=lw)
            draw.line([*cv.p(x - 25, y + 25), *cv.p(x + 25, y - 25)], fill=NO_ERC, width=lw)
    return cv.image, {
        "dpi": round(cv.dpi, 1),
        "size_px": list(cv.size),
        "bbox": [round(cv.x0, 1), round(cv.y0, 1), round(cv.x1, 1), round(cv.y1, 1)],
    }


def _extent(items: list[dict], pts: Any) -> tuple[float, float, float, float]:
    """The box, in mils, of everything that will be drawn."""
    found: list[Point] = []
    for r in items:
        found += pts(r)
        if "LOCATION.X" not in r and "LOCATION.Y" not in r:
            continue
        x, y = coord(r, "LOCATION.X"), coord(r, "LOCATION.Y")
        found.append((x, y))
        if "CORNER.X" in r or "CORNER.Y" in r:
            found.append((coord(r, "CORNER.X"), coord(r, "CORNER.Y")))
        if r.get("RECORD") == "15":
            found.append((x + coord(r, "XSIZE"), y - coord(r, "YSIZE")))
        if r.get("RECORD") == "18":
            found.append((x + (coord(r, "WIDTH") or 300), y))
        if r.get("TEXT") and r.get("RECORD") in ("4", "25", "17", "34", "41"):
            # Room for the text, either side of its anchor (justification
            # decides which): about 60 mil a character
            reach = 60 * len(r["TEXT"])
            found += [(x - reach, y - 100), (x + reach, y + 100)]
    if not found:
        return (0, 0, 1000, 1000)
    xs, ys = [p[0] for p in found], [p[1] for p in found]
    return (min(xs), min(ys), max(xs), max(ys))
