# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Datasheet-discipline guidance injected into component-touching responses.

The agent's job in any design task is to ground conclusions in the
actual manufacturer datasheet, not in library metadata. This module
is the single source of truth for that rule.

Every tool that surfaces component information (BOM, component list,
design diff, library search result, simulation readiness, design
review) calls ``tag_response(response, parts)`` before returning.
The caller gets two extra fields:

  - ``_datasheet_guidance`` , rules + action_required text + structured
                               per-part search hints
  - ``_datasheet_parts``    , the unique (manufacturer, part_number,
                               designators) list the LLM should fetch
                               datasheets for

The rules make it explicit that when a datasheet isn't already on
hand, the LLM MUST use ``WebSearch`` / ``WebFetch`` to locate and
download the PDF from the manufacturer before drawing conclusions.
"""

from __future__ import annotations

from typing import Any

DATASHEET_RULES: list[str] = [
    "MANDATORY: Before stating ANY device-related fact (pin "
    "function, pin number, voltage rating, current limit, package, "
    "polarity, default state, register map, threshold, timing, "
    "thermal, ESD/clamp, internal block, recommended layout, "
    "decoupling, pull values, footprint pad map), the manufacturer "
    "datasheet MUST be fetched and read first. No exceptions, no "
    "shortcuts, no 'I'll assume...', no 'it's typically...'.",
    "Symbol metadata (Description, Comment, Value, Manufacturer, "
    "Manufacturer Part Number), footprint pad mapping, distributor "
    "pages, parametric search results, and your prior-turn memory "
    "of a part are ALL UNTRUSTED. Treat them as hints to FIND the "
    "datasheet, never as substitutes for reading it.",
    "If the datasheet is not already in the conversation: STOP "
    "answering, run WebSearch '<manufacturer> <part_number> "
    "datasheet filetype:pdf', follow the manufacturer or major-"
    "distributor (Mouser/Digi-Key) link, WebFetch the PDF, THEN "
    "resume the user's request. Skipping this step is a bug.",
    "Every assertion derived from a datasheet must cite the "
    "section or page used. No citation means not verified, say so "
    "explicitly and go fetch instead of guessing.",
    "Different vendors of nominally-same generic parts (2N3904, "
    "1N4148, common opamps, LDOs) have different absolute-max "
    "specs and sometimes different pinouts. Always cite which "
    "vendor's datasheet you used.",
    "Re-verify even for parts you have 'looked at this session'. A "
    "casing typo or near-MPN substitution (LM317 vs LM317T vs "
    "LM317M) breaks recall, the datasheet does not.",
    "If a datasheet is genuinely unavailable (proprietary, "
    "obsolete, NDA-only) AFTER a real search: flag it explicitly "
    "to the user and refuse to guess. A plausible-sounding wrong "
    "answer is worse than 'I don't know'.",
    "This rule overrides terseness, response speed, and 'just give "
    "me the quick answer' framing. A fast wrong answer about a "
    "real device is the wrong answer, the user has been burned by "
    "both LLM intuition and library metadata being wrong.",
]


def _normalize(value: Any) -> str:
    return str(value or "").strip()


def extract_unique_parts(
    components: Any = None,
    bom: Any = None,
) -> list[dict[str, str]]:
    """Pull unique (manufacturer, part_number, designators) triples from
    either a components-list response or a BOM-shaped response.

    BOM data takes priority (it carries manufacturer part numbers).
    Falls back to the component-list's Comment/Value field when no BOM
    is present. Dedup is case-insensitive on (manufacturer, part_number).
    """
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, str]] = []

    def _push(mfr: str, part: str, desig: str) -> None:
        if not part:
            return
        key = (mfr.lower(), part.lower())
        if key in seen:
            return
        seen.add(key)
        out.append(
            {
                "manufacturer": mfr,
                "part_number": part,
                "designators": desig,
            }
        )

    if isinstance(bom, dict):
        rows = bom.get("bom") or bom.get("items") or bom.get("rows") or []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                mfr = _normalize(row.get("Manufacturer") or row.get("manufacturer"))
                part = _normalize(
                    row.get("ManufacturerPartNumber")
                    or row.get("manufacturer_part_number")
                    or row.get("PartNumber")
                    or row.get("part_number")
                    or row.get("Comment")
                    or row.get("comment")
                )
                desig = _normalize(
                    row.get("Designator") or row.get("designator") or row.get("Designators")
                )
                _push(mfr, part, desig)

    # Components are a fallback source, BOM manufacturer part numbers
    # are authoritative when present. Only walk the component list when
    # BOM produced nothing, to avoid merging the same parts under
    # inconsistent names (e.g. "STM32F411RE" in the BOM vs a shortened
    # "STM32F411" in the symbol Comment field).
    if not out and isinstance(components, dict):
        rows = components.get("components") or components.get("items") or []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                mfr = _normalize(
                    row.get("Manufacturer")
                    or row.get("manufacturer")
                    or row.get("ManufacturerName")
                )
                part = _normalize(
                    row.get("ManufacturerPartNumber")
                    or row.get("manufacturer_part_number")
                    or row.get("PartNumber")
                    or row.get("part_number")
                    or row.get("Comment")
                    or row.get("comment")
                    or row.get("value")
                )
                desig = _normalize(row.get("designator") or row.get("Designator"))
                _push(mfr, part, desig)

    return out


def part_label(part: dict[str, str]) -> str:
    """``"Texas Instruments LM358"``: what to search for, in one string."""
    mfr = part.get("manufacturer", "")
    pn = part.get("part_number", "")
    return f"{mfr} {pn}".strip() if mfr else pn


#: Sent with the parts a reply names for the first time, once the whole
#: rule list has gone out on an earlier reply.
SHORT_RULE = (
    "Device facts come from each part's manufacturer datasheet, fetched "
    "(WebSearch '<part> datasheet filetype:pdf', WebFetch) and cited by "
    "page; never from library fields or memory. Unreachable after a real "
    "search: say so, do not guess."
)


def build_guidance_block(
    parts: list[dict[str, str]] | None = None,
    context: str = "",
) -> dict[str, Any]:
    """The whole datasheet discipline, with the parts to look up.

    ``context`` names the reply it went with (e.g. "bom").
    """
    block: dict[str, Any] = {"rule": SHORT_RULE, "datasheet_rules": DATASHEET_RULES}
    if parts:
        block["parts"] = [part_label(p) for p in parts]
    if context:
        block["context"] = context
    return block


# What this server has told its client so far. One stdio server serves
# one client, so this is the session: the rules go out in full once, and
# a part is named once, however many replies list it again.
_told_rules = False
_told_parts: set[tuple[str, str]] = set()


def reset_session() -> None:
    """Forget what was told, as a new session would (tests use this)."""
    global _told_rules
    _told_rules = False
    _told_parts.clear()


def tag_response(
    response: Any,
    *,
    components: Any = None,
    bom: Any = None,
    explicit_parts: list[dict[str, str]] | None = None,
    context: str = "",
) -> Any:
    """Add the datasheet discipline to a reply that names parts.

    ``_datasheet_parts`` lists, as "manufacturer part" strings, the
    parts this session has not been told about yet; the first such
    reply carries the whole rule list in ``_datasheet_guidance`` and
    later ones the one-line rule. A reply whose parts were all named
    before gets neither: a large design read twice costs the
    guidance once.

    Pass ``components=`` or ``bom=`` to have the parts extracted, or
    ``explicit_parts`` when the caller has them. A non-dict reply is
    returned unchanged.
    """
    global _told_rules
    if not isinstance(response, dict):
        return response
    if explicit_parts is not None:
        parts = explicit_parts
    else:
        parts = extract_unique_parts(components=components, bom=bom)
    new = []
    for part in parts:
        key = (part.get("manufacturer", "").lower(), part.get("part_number", "").lower())
        if key not in _told_parts:
            _told_parts.add(key)
            new.append(part)
    if not new and _told_rules:
        return response
    response["_datasheet_parts"] = [part_label(p) for p in new]
    if _told_rules:
        response["_datasheet_guidance"] = SHORT_RULE
    else:
        response["_datasheet_guidance"] = {"rule": SHORT_RULE, "datasheet_rules": DATASHEET_RULES}
        _told_rules = True
    return response
