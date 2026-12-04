# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Tests for the shared datasheet_hints module.

Datasheet discipline ships inside the package so every user who
installs eda-agent (not just its authors) gets the reminder surfaced
in tool responses. These tests enforce that:

  - The rule set is non-trivial and explicitly requires searching +
    downloading when a datasheet isn't on hand.
  - A component-touching reply carries `_datasheet_guidance` and
    `_datasheet_parts` the first time it names a part; the rule list
    goes out once a session, and each part once.
  - The guidance points Claude to WebSearch / WebFetch by name.
"""

from __future__ import annotations

import pytest

from eda_agent.tools.datasheet_hints import (
    DATASHEET_RULES,
    SHORT_RULE,
    build_guidance_block,
    extract_unique_parts,
    reset_session,
    tag_response,
)
from tests.support import fake_mcp_into


class TestDatasheetRules:
    def test_rules_are_nonempty(self):
        assert len(DATASHEET_RULES) >= 4

    def test_rules_require_search_and_download_when_unavailable(self):
        joined = " ".join(DATASHEET_RULES).lower()
        # Must explicitly require searching + fetching, not just
        # "consult the datasheet".
        assert "websearch" in joined
        assert "webfetch" in joined

    def test_rules_forbid_fabrication(self):
        joined = " ".join(DATASHEET_RULES).lower()
        assert (
            "fabricate" in joined
            or "guess" in joined
            or "llm-generate" in joined
            or "do not" in joined
        )


class TestExtractUniqueParts:
    def test_bom_priority_over_components(self):
        bom = {
            "bom": [
                {"Manufacturer": "TI", "ManufacturerPartNumber": "LM358"},
            ]
        }
        comps = {
            "components": [
                {"designator": "U1", "comment": "Generic op-amp"},
            ]
        }
        parts = extract_unique_parts(components=comps, bom=bom)
        # BOM entry wins
        assert len(parts) >= 1
        assert parts[0]["manufacturer"] == "TI"
        assert parts[0]["part_number"] == "LM358"

    def test_fallback_to_components_when_bom_empty(self):
        parts = extract_unique_parts(
            components={
                "components": [
                    {"designator": "R1", "Comment": "10k"},
                    {"designator": "R2", "Comment": "10k"},
                ]
            },
            bom=None,
        )
        assert len(parts) == 1
        assert parts[0]["part_number"] == "10k"

    def test_handles_none_inputs(self):
        assert extract_unique_parts(None, None) == []
        assert extract_unique_parts({}, {}) == []


class TestBuildGuidanceBlock:
    def test_carries_the_rule_and_the_rule_list(self):
        block = build_guidance_block([], context="test")
        assert block["datasheet_rules"] == DATASHEET_RULES
        assert block["context"] == "test"
        assert "parts" not in block, "no parts, no empty list"

    def test_the_rule_names_web_tools_and_a_pdf_query(self):
        text = build_guidance_block()["rule"].lower()
        assert "websearch" in text
        assert "webfetch" in text
        assert "filetype:pdf" in text

    def test_parts_are_named_as_one_search_string(self):
        parts = [{"manufacturer": "Texas Instruments", "part_number": "LM358"}]
        assert build_guidance_block(parts)["parts"] == ["Texas Instruments LM358"]


class TestTagResponse:
    def test_adds_guidance_and_parts_keys(self):
        response = {
            "components": [
                {"designator": "U1", "comment": "LM358"},
            ]
        }
        tagged = tag_response(response, components=response, context="pcb_get_components")
        assert tagged["_datasheet_guidance"]["datasheet_rules"] == DATASHEET_RULES
        assert tagged["_datasheet_parts"] == ["LM358"]
        assert tagged is response  # mutates in place

    def test_noop_on_non_dict(self):
        assert tag_response("not a dict") == "not a dict"
        assert tag_response(None) is None
        assert tag_response([1, 2, 3]) == [1, 2, 3]

    def test_explicit_parts_override_extraction(self):
        response = {"components": [{"designator": "R1", "comment": "10k"}]}
        parts = [{"manufacturer": "TI", "part_number": "TL072", "designators": "U3"}]
        tagged = tag_response(response, explicit_parts=parts, context="readiness")
        assert tagged["_datasheet_parts"] == ["TI TL072"]

    def test_the_rule_list_goes_out_once_then_one_line_with_new_parts(self):
        tag_response({}, explicit_parts=[{"part_number": "A"}])
        later = tag_response({}, explicit_parts=[{"part_number": "A"}, {"part_number": "B"}])
        assert later["_datasheet_parts"] == ["B"], "a part is named once a session"
        assert later["_datasheet_guidance"] == SHORT_RULE

    def test_a_reply_naming_only_known_parts_carries_nothing(self):
        bom = {
            "bom": [{"Manufacturer": "TI", "ManufacturerPartNumber": f"P{i}"} for i in range(80)]
        }
        tag_response({}, bom=bom)
        again = tag_response({"bom": bom["bom"]}, bom=bom)
        assert set(again) == {"bom"}

    def test_a_known_part_is_matched_whatever_its_case(self):
        tag_response({}, explicit_parts=[{"manufacturer": "TI", "part_number": "lm358"}])
        again = tag_response({}, explicit_parts=[{"manufacturer": "ti", "part_number": "LM358"}])
        assert again == {}

    def test_a_new_session_is_told_again(self):
        tag_response({}, explicit_parts=[{"part_number": "A"}])
        reset_session()
        again = tag_response({}, explicit_parts=[{"part_number": "A"}])
        assert again["_datasheet_parts"] == ["A"]
        assert isinstance(again["_datasheet_guidance"], dict)


class TestIntegrationWithRegisteredTools:
    """Confirm that key component-touching tool responses carry the
    guidance when run against a fake bridge.
    """

    @pytest.mark.asyncio
    async def test_pcb_get_components_tags_response(self, monkeypatch):
        class FakeBridge:
            async def send_command_async(self, command, params=None, timeout=None):
                assert command == "pcb.get_components"
                return {
                    "components": [
                        {"designator": "U1", "comment": "STM32F411", "footprint": "LQFP64"},
                    ],
                    "count": 1,
                }

        monkeypatch.setattr("eda_agent.bridge.altium_bridge._factory", lambda: FakeBridge())
        from eda_agent.tools import pcb

        captured = {}

        DummyMcp = fake_mcp_into(captured)

        pcb.register_pcb_tools(DummyMcp())
        result = await captured["pcb_get_components"]()
        assert "_datasheet_guidance" in result
        assert "_datasheet_parts" in result
        # STM32F411 should surface as a part needing a datasheet.
        assert len(result["_datasheet_parts"]) == 1

    @pytest.mark.asyncio
    async def test_attach_to_altium_carries_system_reminder(self, monkeypatch):
        class FakeBridge:
            def attach(self):
                pass

            def ping(self):
                return True

            def get_altium_status(self):
                return {}

        monkeypatch.setattr("eda_agent.bridge.altium_bridge._factory", lambda: FakeBridge())
        from eda_agent.tools import application

        captured = {}

        DummyMcp = fake_mcp_into(captured)

        application.register_application_tools(DummyMcp())
        monkeypatch.setattr(application, "_reminder_calls", 0)
        result = await captured["app_attach"]()
        reminder = result.get("_system_reminder")
        assert reminder is not None
        assert "datasheet" in reminder["title"].lower()
        assert reminder["datasheet_rules"] == DATASHEET_RULES
