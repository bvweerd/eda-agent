# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Long lists of records sent as tables.

A board read returns hundreds of objects, each a dict repeating the same
keys: on 500 tracks the key names are almost half the reply. Sent to the
client as ``{"columns": [...], "rows": [[...], ...]}`` the same data costs
about 44% less. Only the reply to the client is reshaped; tools calling
each other inside the server see the dicts they always did.
"""

from __future__ import annotations

from typing import Any

#: Shorter lists stay as they are: the saving is small and a dict per
#: record reads more easily.
MIN_ROWS = 5

#: A list is a table only when most records carry most columns; sparse,
#: mixed records stay dicts rather than a grid of nulls.
MIN_FILL = 0.75


def tabulate(value: Any) -> Any:
    """``value`` with every long list of similar dicts, at any depth, as
    ``{"columns", "rows"}``: one row per record, its values in column
    order, null where a record lacks a column."""
    if isinstance(value, dict):
        return {key: tabulate(item) for key, item in value.items()}
    if not isinstance(value, list):
        return value
    items = [tabulate(item) for item in value]
    if len(items) < MIN_ROWS or not all(isinstance(item, dict) for item in items):
        return items
    columns: dict[str, None] = {}
    for item in items:
        columns.update(dict.fromkeys(item))
    filled = sum(len(item) for item in items)
    if filled < MIN_FILL * len(columns) * len(items):
        return items
    names = list(columns)
    return {"columns": names, "rows": [[item.get(name) for name in names] for item in items]}
