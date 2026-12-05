# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Families of tools advertised as one tool each.

A family is a set of tools that differ by a mode: the calculators, the
audits, the dialog and input drivers, the menu runners, the dimension and
body kinds, the checkpoint actions. Each family is advertised as ONE tool
that takes ``kind`` and that kind's ``args``, and dispatches to the
member, which is unchanged. Every member keeps its name and stays
reachable through ``tool_invoke``, and ``tool_catalog`` still returns its
own description and schema, so nothing a member did is lost.

:class:`FoldingServer` sits between the registrars and the server: it
captures the members (and, under a smaller listing, the unlisted tools) as they register, passes everything
else through, and :meth:`FoldingServer.finish` registers the family tools.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable
from typing import Any

# The tables and lookups live in catalog.folds, below the tool modules;
# they are re-exported here for the tools.
from ..catalog.folds import _BUILT, FOLDS, Fold, _fold_of, built_members, call_form, reach_of
from .registry import ToolSpec

__all__ = [
    "FOLDS",
    "Fold",
    "FoldingServer",
    "built_members",
    "call_form",
    "reach_of",
]


def _signature_line(kind: str, fn: Callable) -> str:
    """``kind(a, b=1, ...)``: the arguments a kind takes, defaults short."""
    parts = []
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        params = []
    for p in params:
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        if p.default is inspect.Parameter.empty:
            parts.append(p.name)
        else:
            shown = repr(p.default)
            parts.append(f"{p.name}={shown if len(shown) <= 14 else '...'}")
    return f"{kind}({', '.join(parts)})"


def _first_line(fn: Callable) -> str:
    """The member's first sentence, at most 90 characters: the family's
    listing names every member, and tool_catalog gives the rest."""
    doc = (inspect.getdoc(fn) or "").strip()
    line = " ".join(doc.split("\n\n", 1)[0].split())
    line = re.split(r"(?<=[.!?])\s", line, maxsplit=1)[0]
    return line if len(line) <= 90 else line[:87].rstrip() + "..."


def _describe(fold_name: str, fold: Fold, members: dict[str, ToolSpec]) -> str:
    lines = [
        fold.summary,
        "",
        f"{fold.key}: one of the names below; args: its arguments as a dict. "
        f"tool_catalog(query='<name>', with_schema=True) gives one's full "
        f"description and schema (a bracketed name is the one to query).",
        "",
    ]
    for kind in sorted(members):
        spec = members[kind]
        also = "" if kind in spec.name else f" [{spec.name}]"
        lines.append(f"- {_signature_line(kind, spec.fn)}{also}: {_first_line(spec.fn)}")
    return "\n".join(lines)


async def _call_validated(fn: Callable, args: dict) -> Any:
    """Call a member as the server would: arguments checked and coerced
    against its own signature first ("5" becomes 5.0 for a float)."""
    try:
        from mcp.server.fastmcp.utilities.func_metadata import func_metadata
    except ImportError:  # pragma: no cover - older mcp
        result = fn(**args)
        return await result if inspect.isawaitable(result) else result
    try:
        meta = func_metadata(fn)
    except Exception:  # noqa: BLE001 - unusual signature
        result = fn(**args)
        return await result if inspect.isawaitable(result) else result
    from pydantic import ValidationError

    params = inspect.signature(fn).parameters
    if not any(p.kind is p.VAR_KEYWORD for p in params.values()):
        unknown = sorted(k for k in args if k not in params)
        if unknown:
            # The model drops them without a word.
            return {
                "ok": False,
                "reason": f"takes no argument {', '.join(unknown)}",
                "takes": sorted(p for p in params if p != "items"),
            }
    try:
        model = meta.arg_model.model_validate(args)
    except ValidationError as e:
        return {"ok": False, "reason": f"bad arguments: {e}"}
    result = fn(**model.model_dump_one_level())
    return await result if inspect.isawaitable(result) else result


def _make_dispatcher(fold_name: str, fold: Fold, members: dict[str, ToolSpec]) -> Callable:
    key = fold.key

    async def dispatch(**call: Any) -> dict[str, Any]:
        kind = str(call.get(key) or "").strip()
        args = call.get("args") or {}
        spec = members.get(kind)
        if spec is None:
            return {
                "ok": False,
                "reason": f"unknown {key} {kind!r} for {fold_name}",
                "known": sorted(members),
            }
        if not isinstance(args, dict):
            return {"ok": False, "reason": "args must be a dict of arguments"}
        try:
            inspect.signature(spec.fn).bind(**args)
        except TypeError as e:
            return {"ok": False, "reason": f"{kind}: {e}", "takes": _signature_line(kind, spec.fn)}
        from ..bridge.altium_bridge import name_tool_call

        name_tool_call(spec.name)
        return await _call_validated(spec.fn, args)

    # The advertised signature: the key, then the args dict.
    dispatch.__signature__ = inspect.Signature(
        [
            inspect.Parameter(key, inspect.Parameter.KEYWORD_ONLY, annotation=str),
            inspect.Parameter(
                "args", inspect.Parameter.KEYWORD_ONLY, annotation=dict | None, default=None
            ),
        ],
        return_annotation=dict[str, Any],
    )
    dispatch.__annotations__ = {key: str, "args": dict | None, "return": dict[str, Any]}
    dispatch.__name__ = fold_name
    dispatch.__qualname__ = fold_name
    dispatch.__doc__ = _describe(fold_name, fold, members)
    return dispatch


class FoldingServer:
    """Stands in for the server while the registrars run."""

    def __init__(self, server: Any, advertised: frozenset[str] | None = None) -> None:
        self._server = server
        #: The names to advertise; None advertises every tool. The others
        #: are kept here and run through tool_invoke.
        self._advertised = advertised
        #: Every member and hidden tool, by its own name.
        self.hidden: dict[str, ToolSpec] = {}
        self._finished = False

    def tool(self, *args: Any, **kwargs: Any):
        def deco(fn: Callable) -> Callable:
            name = kwargs.get("name") or fn.__name__
            if _fold_of(name):
                self._hide(name, fn)
                return fn
            # Every advertised tool takes one item or a list of them; see
            # bulk.py. Family members are reached through their family.
            from .bulk import with_items

            self._offer(name, with_items(fn, name), *args, **kwargs)
            return fn

        return deco

    def _hide(self, name: str, fn: Callable) -> None:
        self.hidden[name] = ToolSpec(name=name, description=inspect.getdoc(fn) or "", fn=fn)

    def _offer(self, name: str, fn: Callable, *args: Any, **kwargs: Any) -> None:
        """Advertise ``fn``, or keep it for tool_invoke when it is not in
        the advertised set."""
        if self._advertised is None or name in self._advertised:
            self._server.tool(*args, **kwargs)(fn)
        else:
            self._hide(name, fn)

    def finish(self) -> None:
        """Register one tool per family that captured any member."""
        if self._finished:
            return
        self._finished = True
        for fold_name, fold in FOLDS.items():
            members: dict[str, ToolSpec] = {}
            for name, spec in self.hidden.items():
                found = _fold_of(name)
                if found and found[0] == fold_name:
                    members[found[1]] = spec
            if not members:
                continue
            _BUILT[fold_name] = {k: s.name for k, s in members.items()}
            # A family tool takes a list too: one dict of kind and args
            # per item, kinds mixed freely.
            from .bulk import with_items

            self._offer(
                fold_name, with_items(_make_dispatcher(fold_name, fold, members), fold_name)
            )
        # The server object keeps the unadvertised tools too, so whatever
        # holds it can still find and describe them.
        try:
            merged = dict(getattr(self._server, "hidden", {}) or {})
            merged.update(self.hidden)
            self._server.hidden = merged
        except AttributeError:
            pass

    async def call_tool(self, name: str, arguments: dict | None = None):
        from ..bridge.altium_bridge import name_tool_call

        name_tool_call(name)
        spec = self.hidden.get(name)
        if spec is None:
            return await self._server.call_tool(name, arguments or {})
        # Checked and coerced against the tool's own signature, as the
        # server does for an advertised tool.
        return await _call_validated(spec.fn, arguments or {})

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._server, attr)
