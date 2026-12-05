# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Long record lists reach the client as tables; tools inside see dicts."""

from __future__ import annotations

import asyncio
import json

from eda_agent.tables import MIN_ROWS, tabulate


def _tracks(n):
    return [{"Net": "GND", "Layer": "TopLayer", "X1": i} for i in range(n)]


def test_a_long_list_of_records_becomes_columns_and_rows():
    got = tabulate({"objects": _tracks(MIN_ROWS), "count": MIN_ROWS})
    assert got["count"] == MIN_ROWS
    assert got["objects"]["columns"] == ["Net", "Layer", "X1"]
    assert got["objects"]["rows"][2] == ["GND", "TopLayer", 2]


def test_a_short_list_stays_as_records():
    assert tabulate(_tracks(MIN_ROWS - 1)) == _tracks(MIN_ROWS - 1)


def test_a_missing_field_is_null_and_sparse_records_stay_dicts():
    rows = _tracks(MIN_ROWS)
    del rows[0]["X1"]
    assert tabulate(rows)["rows"][0] == ["GND", "TopLayer", None]
    sparse = [{f"k{i}": i} for i in range(MIN_ROWS)]
    assert tabulate(sparse) == sparse


def test_lists_inside_records_and_mixed_lists_are_handled():
    nested = [{"name": f"N{i}", "pins": _tracks(MIN_ROWS)} for i in range(2)]
    got = tabulate(nested)
    assert got[0]["pins"]["columns"] == ["Net", "Layer", "X1"]
    mixed = [*_tracks(MIN_ROWS), "x"]
    assert tabulate(mixed)[-1] == "x" and isinstance(tabulate(mixed)[0], dict)


def test_the_reply_to_the_client_is_a_table_and_the_tool_sees_dicts(monkeypatch):
    from eda_agent import server

    seen = {}

    async def fake(self, name, arguments):
        from mcp.types import TextContent

        body = {"objects": _tracks(MIN_ROWS)}
        seen["inside"] = body
        return [TextContent(type="text", text=json.dumps(body))], {"result": body}

    monkeypatch.setattr(server._CompactFastMCP, "_run_tool", fake)
    blocks, structured = asyncio.run(server.mcp.call_tool("app_ping", {}))
    assert isinstance(seen["inside"]["objects"], list)
    assert json.loads(blocks[0].text)["objects"]["columns"] == ["Net", "Layer", "X1"]
    assert structured["result"]["objects"]["rows"][0] == ["GND", "TopLayer", 0]
