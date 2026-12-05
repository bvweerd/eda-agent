# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Shared stand-ins for tool tests: collect tools, fake the bridge.

Before this, some 280 test files each wrote their own fake MCP server and
some 270 their own fake bridge, and replaced ``get_bridge`` on whichever
module the tool lived in, so moving a tool to another file broke tests
that had nothing to do with the move.

    from tests.support import collect_tools, RecordingBridge, use_bridge

    tools = collect_tools(register_pcb_tools)
    bridge = use_bridge(monkeypatch, RecordingBridge({"pcb.get_nets": {...}}))
    await tools["pcb_get_nets"]()
    assert bridge.commands == ["pcb.get_nets"]
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


class _Recorder:
    """Stands in for the MCP server: keeps each decorated tool by name."""

    def __init__(self) -> None:
        self.tools: dict[str, Callable] = {}

    def tool(self, *args, **kwargs):
        def keep(fn):
            self.tools[fn.__name__] = fn
            return fn

        if args and callable(args[0]) and not kwargs:
            return keep(args[0])
        return keep

    # prompt() and resource(): accepted, not kept. Anything else is
    # missing, as on a server without it: code that probes for an
    # attribute (getattr(mcp, "hidden", {})) must see that it is absent.
    def prompt(self, *a, **k):
        return lambda fn: fn

    resource = prompt


#: The stand-in MCP server: ``FakeMcp().tools`` holds what registered.
FakeMcp = _Recorder


def fake_mcp_into(store: dict) -> type:
    """A FakeMcp class whose instances keep the tools in ``store``, for a
    test that reads them from a dict it already holds."""

    class _Into(_Recorder):
        def __init__(self) -> None:
            self.tools = store

    return _Into


def collect_tools(*registrars: Callable) -> dict[str, Callable]:
    """The tools the registrars define, by name, undecorated."""
    rec = _Recorder()
    for register in registrars:
        register(rec)
    return rec.tools


class RecordingBridge:
    """A bridge that answers from ``replies`` and keeps what it was sent.

    ``replies`` maps a command to its reply, or to a callable taking the
    params. A command not listed gets ``default``.
    """

    def __init__(self, replies: dict[str, Any] | None = None, default: Any = None) -> None:
        self.replies = dict(replies or {})
        self.default = {"success": True} if default is None else default
        self.sent: list[tuple[str, dict]] = []

    @property
    def commands(self) -> list[str]:
        return [c for c, _ in self.sent]

    @property
    def calls(self) -> list[tuple[str, dict]]:
        """The same list as ``sent``, under the other name tests use."""
        return self.sent

    def _answer(self, command: str, params: dict | None) -> Any:
        self.sent.append((command, dict(params or {})))
        reply = self.replies.get(command, self.default)
        return reply(params or {}) if callable(reply) else reply

    async def send_command_async(self, command, params=None, timeout=None, **kw):
        return self._answer(command, params)

    def send_command(self, command, params=None, timeout=None, **kw):
        return self._answer(command, params)


class FakeProcessManager:
    """A running Altium for a real AltiumBridge in tests: process ``pid``,
    nothing scanned."""

    STATUS_FORM_TITLE = "EDA Agent MCP"

    def __init__(self, pid: int = 12345):
        self.pid = pid

    def is_altium_running(self) -> bool:
        return True

    def get_altium_info(self):
        from eda_agent.bridge.process_manager import AltiumProcessInfo

        return AltiumProcessInfo(pid=self.pid, name="X2.exe", exe_path="C:\\X2.exe")

    def get_altium_pid(self) -> int:
        return self.pid


def use_bridge(monkeypatch, bridge: Any) -> Any:
    """Every get_bridge() answers ``bridge`` for this test."""
    monkeypatch.setattr("eda_agent.bridge.altium_bridge._factory", lambda: bridge)
    return bridge


# --- paths -------------------------------------------------------------------

from pathlib import Path as _Path

#: The repository root and the tests directory. Tests name files through
#: these rather than through their own __file__, so a test file can move
#: to another directory and still find them.
REPO = _Path(__file__).resolve().parents[1]
TESTS = REPO / "tests"


# --- tool sources ------------------------------------------------------------

TOOLS_DIR = REPO / "src" / "eda_agent" / "tools"


def tool_module_text(name: str) -> str:
    """The source of ``tools/<name>.py``, or of the ``tools/<name>/``
    package as one module (its ``__init__`` first), so a test that reads a
    tool's source does not care whether its module was split."""
    single = TOOLS_DIR / f"{name}.py"
    if single.exists():
        return single.read_text(encoding="utf-8")
    pkg = TOOLS_DIR / name
    parts = [pkg / "__init__.py"] + sorted(p for p in pkg.glob("*.py") if p.name != "__init__.py")
    texts = [p.read_text(encoding="utf-8") for p in parts]
    # One __future__ import, at the top, keeps the whole parseable.
    rest = [
        "\n".join(
            line for line in t.split("\n") if line.strip() != "from __future__ import annotations"
        )
        for t in texts[1:]
    ]
    return "\n\n".join([texts[0], *rest])


def tool_module_texts() -> dict[str, str]:
    """``{file name: source}`` for every tool module, a package counting as
    one ``<name>.py``; tools/__init__.py is left out."""
    out = {
        p.name: p.read_text(encoding="utf-8")
        for p in sorted(TOOLS_DIR.glob("*.py"))
        if p.name != "__init__.py"
    }
    for pkg in sorted(TOOLS_DIR.iterdir()):
        if pkg.is_dir() and (pkg / "__init__.py").exists():
            out[f"{pkg.name}.py"] = tool_module_text(pkg.name)
    return dict(sorted(out.items()))


class ToolSource:
    """A tool module's source, standing in for its path in scans that
    read ``.name`` and ``.read_text()``."""

    def __init__(self, name: str, text: str) -> None:
        self.name, self.stem, self._text = name, name.removesuffix(".py"), text

    def read_text(self, *args, **kwargs) -> str:
        return self._text

    def __repr__(self) -> str:
        return f"ToolSource({self.name!r})"


def tool_module_files() -> list[ToolSource]:
    """Every tool module (a package as one), for scans written over paths."""
    return [ToolSource(n, t) for n, t in tool_module_texts().items()]


def patch_tool_name(monkeypatch, module, name: str, value: Any) -> None:
    """Replace ``name`` in a tool module and, when the module is a split
    package, in each of its parts that imported the same object, so the
    tools see the replacement wherever they live."""
    import importlib
    import pkgutil

    # Import the parts first: one imported after the package is patched
    # would take the replacement as its own and keep it after the test.
    parts = [
        importlib.import_module(f"{module.__name__}.{info.name}")
        for info in pkgutil.iter_modules(getattr(module, "__path__", []) or [])
    ]
    old = getattr(module, name, None)
    monkeypatch.setattr(module, name, value)
    for part in parts:
        if name in vars(part) and vars(part)[name] is old:
            monkeypatch.setattr(part, name, value)


_SURFACE_CACHE: dict[str, frozenset[str]] = {}


def registered_tool_names(toolset: str = "full") -> frozenset[str]:
    """Every tool the server registers, advertised or reached through a
    family tool, under ``toolset``. Cached: a registration takes a second."""
    if toolset not in _SURFACE_CACHE:
        from eda_agent.tools import register_tools
        from eda_agent.tools.registry import ToolRegistry

        registry = ToolRegistry()
        register_tools(registry, toolset)
        _SURFACE_CACHE[toolset] = frozenset(
            set(registry.names) | set(getattr(registry, "hidden", {}) or {})
        )
    return _SURFACE_CACHE[toolset]


_FULL_SERVER: list = []


def full_server():
    """A FastMCP server that lists every tool (toolset "full"), for tests
    about the whole advertised surface. Cached."""
    if not _FULL_SERVER:
        from mcp.server.fastmcp import FastMCP

        from eda_agent.tools import register_tools

        server = FastMCP("full")
        register_tools(server, "full")
        _FULL_SERVER.append(server)
    return _FULL_SERVER[0]


def every_case(check, cases) -> None:
    """Run ``check`` on every case and report every failure at once.

    One test for a table of cases: a case is passed as ``check``'s
    arguments (a tuple is spread when ``check`` takes several), and a
    ``pytest.param`` gives its values.
    """
    import inspect

    spread = len(inspect.signature(check).parameters) > 1
    failed = []
    for case in cases:
        if hasattr(case, "marks"):  # pytest.param
            case = case.values if len(case.values) > 1 else case.values[0]
        try:
            check(*case) if spread else check(case)
        except AssertionError as exc:
            failed.append(f"{case!r}: {exc}")
    assert not failed, f"{len(failed)} case(s) failed:\n" + "\n".join(failed)
