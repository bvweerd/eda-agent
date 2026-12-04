# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Hand a picture to the agent, not only a path to it.

A tool that wrote a PNG used to return its path and a note to read the
file. A client that cannot read local files (Claude Desktop) never saw
the picture. ``with_picture`` returns the reply followed by the image
itself, as MCP image content, which every client shows the model.

Pictures larger than ``MAX_EDGE`` on their long side are scaled down for
the copy that is sent: the model sees no more detail than that, and the
tokens grow with the pixels. The file on disk keeps its full size.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

#: Longest edge, in pixels, of the copy sent to the model.
MAX_EDGE = 1568


def picture_bytes(png: str | bytes, max_edge: int = MAX_EDGE) -> tuple[bytes, float]:
    """The PNG (a path, or the file's bytes) scaled to fit ``max_edge``,
    and the scale used (1.0 when it already fits)."""
    from PIL import Image
    data = png if isinstance(png, bytes) else Path(png).read_bytes()
    with Image.open(io.BytesIO(data)) as picture:
        longest = max(picture.size)
        if longest <= max_edge:
            return data, 1.0
        scale = max_edge / longest
        size = (max(1, round(picture.width * scale)), max(1, round(picture.height * scale)))
        buf = io.BytesIO()
        picture.convert("RGB").resize(size, Image.Resampling.LANCZOS).save(buf, "PNG")
        return buf.getvalue(), scale


def with_picture(reply: dict[str, Any], png: str | bytes, show: bool = True) -> Any:
    """``reply`` and the picture ``png`` (a path or PNG bytes), or
    ``reply`` alone when ``show`` is off, the call failed or the picture
    cannot be read."""
    if not show or not reply.get("ok", reply.get("success", True)):
        return reply
    try:
        data, scale = picture_bytes(png)
    except Exception as exc:  # noqa: BLE001 - the file is still the answer
        return {**reply, "picture_error": f"{type(exc).__name__}: {exc}"}
    from mcp.server.fastmcp import Image
    if scale != 1.0:
        reply = {**reply, "shown_scale": round(scale, 4),
                 "shown_note": "the picture shown is scaled by shown_scale; "
                               "pixel coordinates in the file are the shown "
                               "ones divided by it"}
    return [reply, Image(data=data, format="png")]
