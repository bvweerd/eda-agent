# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""What the tool listing sends: each tool's schema and description, made small.

The listing goes to the client before every session, so every character
in it is paid for once per session whether a tool is called or not. These
functions shrink it without dropping anything a caller needs to make a
call; ``tool_catalog(with_schema=True)`` still gives the whole docstring.
"""

from __future__ import annotations

import re
from typing import Any

_NULL = {"type": "null"}


def compact_schema(schema: Any) -> Any:
    """A JSON schema without pydantic's redundant parts.

    - ``title`` keywords: each repeats its property's name.
    - ``anyOf: [X, {"type": "null"}]`` with ``default: null``: an optional
      argument is one left out, so it reads as plain ``X``. A null that is
      the only other choice and not the default stays.

    A property that is itself called "title" is a name under
    "properties", not the keyword, and is kept.
    """
    if isinstance(schema, list):
        return [compact_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "title" and isinstance(value, str):
            continue
        if key in ("properties", "$defs", "definitions") and isinstance(value, dict):
            out[key] = {name: compact_schema(sub) for name, sub in value.items()}
        else:
            out[key] = compact_schema(value)
    choices = out.get("anyOf")
    if (
        isinstance(choices, list)
        and len(choices) == 2
        and _NULL in choices
        and "default" in out
        and out["default"] is None
    ):
        (other,) = [c for c in choices if c != _NULL]
        rest = {k: v for k, v in out.items() if k not in ("anyOf", "default")}
        out = {**other, **rest} if isinstance(other, dict) else out
    return out


_SECTION = re.compile(r"^(Args|Arguments|Returns|Details|Raises|Examples?|Notes?|Yields):\s*$")

#: Sections the listing leaves out. The reply shows what a tool returns,
#: and ``Details:`` holds reference a call rarely needs (every property
#: name, every rule kind); tool_catalog(with_schema=True) gives both.
UNLISTED_SECTIONS = ("Returns", "Details")


def without_sections(doc: str, names: tuple[str, ...] = UNLISTED_SECTIONS) -> str:
    """A docstring without the named sections (``Returns:`` and
    ``Details:`` by default). A section runs to the next one."""
    out, skipping = [], False
    for line in doc.splitlines():
        head = _SECTION.match(line.strip())
        if head and not line[:1].isspace():
            skipping = head.group(1) in names
        if not skipping:
            out.append(line)
    return "\n".join(out).rstrip()


def has_details(doc: str) -> bool:
    return any(
        _SECTION.match(line) and line.startswith("Details") for line in (doc or "").splitlines()
    )


# A line that starts something of its own: a list item or a table row.
_STARTS_ITEM = re.compile(r"^(?:[-*+] |\d+[.)] |\||>)")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def reflow(doc: str) -> str:
    """A docstring with its hard-wrapped lines joined.

    Docstrings wrap at about 70 columns and indent their continuation
    lines; the reader is a model, not a terminal. A line joins the one
    before it when it continues the same paragraph:

    - deeper than the line that started the entry (an argument's wrapped
      description), or
    - at the same depth in plain prose (depth 0), unless it is a section
      header, a list item or table row, or follows a section header.

    Blank lines, entry starts and their indentation are kept, so
    ``Args:`` entries stay one to a line.
    """
    out: list[str] = []
    start_indent = -1  # indent of the line that began the current entry
    header = False
    for raw in doc.splitlines():
        line = raw.rstrip()
        if not line:
            out.append("")
            start_indent = -1
            header = False
            continue
        depth = _indent(line)
        text = line.strip()
        is_header = depth == 0 and bool(_SECTION.match(text))
        joins = (
            out
            and out[-1]
            and start_indent >= 0
            and not is_header
            and not header
            and not _STARTS_ITEM.match(text)
            and (depth > start_indent or (depth == start_indent == 0))
        )
        if joins:
            out[-1] += " " + text
        else:
            out.append(line)
            start_indent = depth
        header = is_header
    return "\n".join(out).strip()


# The whole docstring of each listed tool, kept when the listing
# replaces it with the short one, for tool_catalog(with_schema=True).
_FULL: dict[str, str] = {}


def listed_description(doc: str, name: str = "") -> str:
    """The description a tool is listed with: its docstring without the
    ``Returns:`` and ``Details:`` sections, hard wraps joined. With a
    ``Details:`` section, it ends saying where the details are."""
    doc = doc or ""
    if name:
        _FULL[name] = doc
    short = reflow(without_sections(doc))
    if has_details(doc):
        short += f'\n\nDetails: tool_catalog(query="{name}", with_schema=True).'
    return short


def full_description(name: str, listed: str) -> str:
    """The whole docstring of a tool listed as ``listed``."""
    return _FULL.get(name, listed)
