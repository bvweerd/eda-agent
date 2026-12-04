# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A tool that writes a picture hands the picture itself to the agent.

A path alone was useless to a client that cannot read local files."""

import asyncio
import json
from typing import Any

from PIL import Image as PILImage

from eda_agent.server import _CompactFastMCP
from eda_agent.tools import images


def _png(path, size):
    PILImage.new("RGB", size, "white").save(path, "PNG")
    return str(path)


def test_a_small_picture_is_sent_as_it_is(tmp_path):
    path = _png(tmp_path / "a.png", (40, 30))
    reply, picture = images.with_picture({"ok": True}, path)
    assert reply == {"ok": True}
    assert picture.data == open(path, "rb").read()


def test_a_large_picture_is_scaled_to_what_the_model_sees(tmp_path):
    path = _png(tmp_path / "big.png", (3136, 1000))
    reply, picture = images.with_picture({"ok": True}, path)
    assert reply["shown_scale"] == 0.5
    with PILImage.open(__import__("io").BytesIO(picture.data)) as shown:
        assert shown.size == (1568, 500)
    with PILImage.open(path) as kept:
        assert kept.size == (3136, 1000)


def test_no_picture_when_off_failed_or_unreadable(tmp_path):
    path = _png(tmp_path / "a.png", (4, 4))
    assert images.with_picture({"ok": True}, path, show=False) == {"ok": True}
    assert images.with_picture({"ok": False}, path) == {"ok": False}
    out = images.with_picture({"ok": True}, str(tmp_path / "missing.png"))
    assert out["ok"] and "picture_error" in out


def test_the_server_passes_the_picture_through(tmp_path):
    path = _png(tmp_path / "a.png", (4, 4))
    server = _CompactFastMCP("t")

    @server.tool()
    async def shot() -> Any:
        return images.with_picture({"ok": True, "path": path}, path)

    blocks = asyncio.run(server.call_tool("shot", {}))
    blocks = blocks[0] if isinstance(blocks, tuple) else blocks
    kinds = [b.type for b in blocks]
    assert kinds == ["text", "image"]
    assert json.loads(blocks[0].text)["path"] == path
    assert blocks[1].mimeType == "image/png"
