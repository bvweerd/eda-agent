# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The tool listing is made small without losing what a call needs."""

from __future__ import annotations

import asyncio
import json

from eda_agent.tools.listing import (
    compact_schema,
    full_description,
    listed_description,
    reflow,
    without_sections,
)


def test_an_optional_argument_reads_as_its_plain_type():
    schema = {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None, "title": "Name"}
    assert compact_schema(schema) == {"type": "string"}


def test_a_null_that_is_not_the_default_stays():
    schema = {"anyOf": [{"type": "string"}, {"type": "null"}], "default": "x"}
    assert compact_schema(schema) == schema


def test_a_property_called_title_is_kept():
    schema = {"properties": {"title": {"type": "string", "title": "Title"}}}
    assert compact_schema(schema) == {"properties": {"title": {"type": "string"}}}


def test_wrapped_prose_and_argument_lines_are_joined_entries_are_not():
    doc = (
        "Do a thing over\nseveral lines.\n\nArgs:\n    a: first\n        continued.\n"
        "    b: second.\n\n- one\n- two"
    )
    assert reflow(doc) == (
        "Do a thing over several lines.\n\nArgs:\n    a: first continued.\n    b: second."
        "\n\n- one\n- two"
    )


def test_returns_and_details_are_left_out_up_to_the_next_section():
    doc = "Do.\n\nReturns:\n    x\n\nDetails:\nmore\n\nArgs:\n    a: b"
    assert without_sections(doc) == "Do.\n\nArgs:\n    a: b"


def test_a_tool_with_details_says_where_they_are_and_keeps_its_whole_doc():
    doc = "Do.\n\nDetails:\nEvery property."
    short = listed_description(doc, "t_x")
    assert "Every property" not in short
    assert 'tool_catalog(query="t_x", with_schema=True)' in short
    assert full_description("t_x", short) == doc


def test_tool_catalog_gives_the_details_the_listing_leaves_out():
    from tests.support import full_server

    server = full_server()
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    assert "HolePositiveTolerance" not in tools["obj_modify"].description
    fn = tools["tool_catalog"]
    reply = asyncio.run(server.call_tool(fn.name, {"query": "obj_modify", "with_schema": True}))
    assert "HolePositiveTolerance" in json.dumps(reply, default=str)
