# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Ported from coffeenmusic/altium-mcp (server/tests/test_render.py), MIT
# License, Copyright (c) 2025 Siddharth Ahuja; see LICENSES/altium-mcp-MIT.txt.
"""The picture of a saved sheet: what is drawn where."""

import pytest

render = pytest.importorskip("eda_agent.schdoc.render")

# Coordinates as a SchDoc stores them: in units of 10 mil
RECORDS = [
    {"RECORD": "31", "FONTIDCOUNT": "1", "SIZE1": "10", "FONTNAME1": "Times New Roman"},
    {
        "RECORD": "1",
        "CURRENTPARTID": "1",
        "DISPLAYMODE": "0",
        "LOCATION.X": "10",
        "LOCATION.Y": "10",
    },
    {
        "RECORD": "14",
        "OWNERINDEX": "0",
        "OWNERPARTID": "1",
        "LOCATION.X": "10",
        "LOCATION.Y": "10",
        "CORNER.X": "20",
        "CORNER.Y": "20",
        "ISSOLID": "T",
        "AREACOLOR": "11599871",
        "COLOR": "128",
    },
    # the same body for part 2 of the component: not shown
    {
        "RECORD": "14",
        "OWNERINDEX": "0",
        "OWNERPARTID": "2",
        "LOCATION.X": "30",
        "LOCATION.Y": "10",
        "CORNER.X": "40",
        "CORNER.Y": "20",
        "ISSOLID": "T",
        "AREACOLOR": "255",
    },
    {
        "RECORD": "2",
        "OWNERINDEX": "0",
        "OWNERPARTID": "1",
        "LOCATION.X": "20",
        "LOCATION.Y": "15",
        "PINLENGTH": "3",
        "PINCONGLOMERATE": "56",
        "NAME": "IN",
        "DESIGNATOR": "1",
    },
    {"RECORD": "27", "LOCATIONCOUNT": "2", "X1": "23", "Y1": "15", "X2": "50", "Y2": "15"},
    {"RECORD": "29", "LOCATION.X": "50", "LOCATION.Y": "15"},
    {"RECORD": "25", "LOCATION.X": "40", "LOCATION.Y": "16", "TEXT": "NET1"},
    {"RECORD": "39"},
    {
        "RECORD": "13",
        "OWNERINDEX": "7",
        "LOCATION.X": "0",
        "LOCATION.Y": "0",
        "CORNER.X": "300",
        "CORNER.Y": "300",
    },
]


def px(image, box, x, y, dpi):
    """The pixel at sheet point (x, y) of an image drawn for ``box``."""
    k = dpi / 1000.0
    return image.getpixel((int((x - box[0]) * k), int((box[3] - y) * k)))


def test_records_drawn():
    box = [0, 0, 1000, 400]
    image, info = render.render_sheet(RECORDS, box, dpi=1000)
    assert info["size_px"] == [1000, 400]
    assert px(image, box, 150, 120, 1000) == (255, 255, 176)  # part 1 body
    assert px(image, box, 350, 120, 1000) == render.SCH_BACKGROUND  # part 2: not drawn
    assert px(image, box, 350, 150, 1000) == render.WIRE
    assert px(image, box, 500, 150, 1000) == render.JUNCTION
    assert px(image, box, 215, 150, 1000) == render.TEXT  # the pin
    # the template's line (owned by record 39) is left out
    assert px(image, box, 700, 300, 1000) == render.SCH_BACKGROUND


def test_auto_bounds_cover_drawing():
    _, info = render.render_sheet(RECORDS, dpi=100)
    x0, _, x1, _ = info["bbox"]
    assert x0 <= 100
    assert 500 <= x1 < 2000  # the template's 3000 mil line does not count


def test_large_sheet_capped():
    _, info = render.render_sheet(RECORDS, [0, 0, 100000, 1000], dpi=1000)
    assert max(info["size_px"]) == render.MAX_PIXELS
    assert info["dpi"] < 1000


def test_tool_refuses_bad_input(tmp_path):
    from eda_agent.tools.schdoc_checks import render_file

    reply, png = render_file(str(tmp_path / "x.txt"))
    assert png is None and not reply["success"]
