# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The package is layered: entry points on top, then the tools, then
everything they use. Nothing below may import what sits above it.

    cli, server, devproxy, __main__,  entry points; the dashboard runs in
    web                               the server and lists its tools
    tools                             the MCP tools
    everything else                   bridge, design, layout, render,
                                      catalog, ui, config, ...

An upward import is how the layers below grew a dependency on every
tool (design/autonomy registered the whole surface to learn tool names;
bridge read tool metadata and opened the dashboard's help links). Where a
lower layer needs something from above, it is handed in: the server sets
altium_bridge.link_opener and tools.live.dashboard_app, eda_agent.tools installs its registrar in
catalog.backends.

Lazy imports inside functions count too: they are the same dependency,
only hidden from the reader.
"""

from __future__ import annotations

import ast
from pathlib import Path

from tests.support import REPO

ROOT = REPO / "src" / "eda_agent"

#: Layer of each top-level name; a higher number may import a lower one.
_ENTRY, _TOOLS, _BASE = 2, 1, 0
LAYER = {
    "cli": _ENTRY,
    "server": _ENTRY,
    "devproxy": _ENTRY,
    "__main__": _ENTRY,
    "web": _ENTRY,
    "tools": _TOOLS,
}


def _layer(top: str) -> int:
    return LAYER.get(top, _BASE)


def _imports(path: Path):
    """(line, top-level eda_agent name) for every import in a module."""
    rel = path.relative_to(ROOT)
    package = list(rel.parts[:-1])
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        targets: list[list[str]] = []
        if isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: len(package) - (node.level - 1)]
                if node.module:
                    targets = [base + node.module.split(".")]
                else:
                    targets = [base + [a.name] for a in node.names]
            elif node.module == "eda_agent":
                targets = [[a.name] for a in node.names]
            elif node.module and node.module.startswith("eda_agent."):
                targets = [node.module.split(".")[1:]]
        elif isinstance(node, ast.Import):
            targets = [a.name.split(".")[1:] for a in node.names if a.name.startswith("eda_agent.")]
        for t in targets:
            if t:
                yield node.lineno, t[0]


def _modules():
    return sorted(p for p in ROOT.rglob("*.py") if "__pycache__" not in p.parts)


def test_no_module_imports_a_layer_above_its_own():
    upward = []
    for path in _modules():
        rel = path.relative_to(ROOT)
        own = _layer(rel.parts[0].removesuffix(".py"))
        upward += [
            f"{rel.as_posix()}:{line} imports {top}"
            for line, top in _imports(path)
            if _layer(top) > own
        ]
    assert not upward, (
        "imports from a layer above their own; hand the dependency in from "
        "above instead (see this file's docstring):\n  " + "\n  ".join(upward)
    )


def test_the_catalog_stays_importable_without_the_tools():
    """catalog is what the lower layers ask about tools; it must not pull
    them in, or every bridge import would load every tool."""
    for path in (ROOT / "catalog").glob("*.py"):
        assert all(top != "tools" for _, top in _imports(path)), path.name
