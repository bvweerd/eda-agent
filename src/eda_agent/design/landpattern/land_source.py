# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Refuse a footprint cited to a page the datasheet's land pattern is not on.

The VL53L5CX was built three times from the wrong drawing: twice from the
package's own pads (bottom view, p. 27) and once from a misread, with the
agent saying "ST gives no land pattern" after reading pp. 6-7 and 26-29.
ST's recommended solder pattern is Fig. 28 on p. 33. With the datasheet's
path in the citation, the pages that publish a land pattern are listed and
a source page that is none of them is refused, unless the citation says
the datasheet has none for this package (a datasheet covering several
packages often gives a pattern for some and not others).
"""

from __future__ import annotations

import re

#: The words in source.ref that say the pages found are not this package's.
NO_PATTERN = "no land pattern"


def cited_pages(page: str) -> set[int]:
    """1-based pages a citation names: "33", "26-27", "p. 33, 58"."""
    out: set[int] = set()
    for m in re.finditer(r"(\d+)\s*(?:-|\u2013|to)\s*(\d+)|(\d+)", page or ""):
        lo, hi = (
            (int(m.group(1)), int(m.group(2))) if m.group(1) else (int(m.group(3)), int(m.group(3)))
        )
        if lo <= hi and hi - lo < 50:
            out.update(range(lo, hi + 1))
    return out
