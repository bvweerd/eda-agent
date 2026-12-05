# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""MCP Tools for Altium Designer.

Error-shape convention (two families, consistent within each):

- Bridge-backed tools (anything that round-trips Altium) report failures as
  ``{"error": "<message>", <count_field>: 0, ...}`` -- or raise, in which
  case the MCP layer surfaces the exception text. Successful payloads come
  from the Pascal handler verbatim.
- Offline calculators (``pcb_calc_*``, ``design_compute_*``, exporters)
  report ``{"ok": False, "reason": "<message>"}`` and ``{"ok": True, ...}``
  on success.

New tools should match the family they belong to rather than invent a third
shape.
"""

from .altium365 import register_altium365_tools
from .annotation_matrix import register_annotation_matrix_tools
from .application import register_application_tools, register_meta_tools
from .audit import register_audit_tools
from .board_checks import register_board_check_tools
from .calc import register_physics_calc_tools
from .conventions import register_convention_tools
from .convert import register_convert_tools
from .design import register_design_tools
from .eda import register_eda_tools
from .footprint import register_footprint_tools
from .generic import register_generic_tools
from .guidance import register_guidance_tools
from .ipc_batch import register_ipc_batch_tools
from .length_units import register_length_units_tools
from .library import register_library_tools
from .parts import register_parts_tools
from .pcb import register_pcb_tools
from .project import register_project_tools
from .render import register_render_tools
from .requests import register_request_prompts
from .review import register_review_tools
from .route import register_route_tools
from .rows import register_rows_tools
from .sch_template import register_sch_template_tools
from .schdoc_checks import register_schdoc_check_tools
from .sim import register_sim_tools
from .uiauto import register_uiauto_tools
from .update import register_update_tools

# "core" advertises the everyday tools (catalog/core.py) and keeps the
# rest one tool_invoke away; "full" advertises every tool; "minimal" only
# tool_catalog + tool_invoke, for MCP clients that cap the tool count.
# Every tool is registered under each; only what is listed differs.
TOOLSETS = ("core", "full", "minimal")
DEFAULT_TOOLSET = "core"


def register_all_tools(mcp):
    """Register all Altium tools with the MCP server."""
    # Dialog-driving tools (Windows only): they press buttons in the GUI
    # for the operations that have no API at all.
    register_uiauto_tools(mcp)
    register_application_tools(mcp)
    register_project_tools(mcp)
    register_convert_tools(mcp)
    register_library_tools(mcp)
    register_ipc_batch_tools(mcp)
    register_generic_tools(mcp)
    register_pcb_tools(mcp)
    register_review_tools(mcp)
    register_board_check_tools(mcp)
    register_schdoc_check_tools(mcp)
    register_sim_tools(mcp)
    register_design_tools(mcp)
    register_render_tools(mcp)
    register_audit_tools(mcp)
    register_rows_tools(mcp)
    register_annotation_matrix_tools(mcp)
    register_route_tools(mcp)
    register_sch_template_tools(mcp)
    register_convention_tools(mcp)
    register_altium365_tools(mcp)
    register_eda_tools(mcp)
    register_meta_tools(mcp)
    register_update_tools(mcp)
    register_length_units_tools(mcp)
    register_guidance_tools(mcp)
    register_parts_tools(mcp)
    register_footprint_tools(mcp)
    register_physics_calc_tools(mcp)


def register_tools(mcp, toolset: str = DEFAULT_TOOLSET) -> None:
    """Register the whole tool surface.

    Args:
        toolset: "core" (the default) advertises the everyday tools,
            "full" every tool, "minimal" only tool_catalog and tool_invoke.
            Whatever is not advertised runs through tool_invoke.
    """
    toolset = (toolset or DEFAULT_TOOLSET).strip().lower()
    if toolset == "minimal":
        _register_minimal(mcp)
    elif toolset == "full":
        _register_full(mcp)
    else:
        from ..catalog.core import CORE_TOOLS

        _register_full(mcp, CORE_TOOLS)
    _compact_listing(mcp)
    # The canned requests go on the real server under either toolset: a
    # minimal server hides tools, not the prompts a user picks from.
    register_request_prompts(mcp)


def _compact_listing(mcp) -> None:
    """Shrink what the listing sends for each tool (listing.py)."""
    from .listing import compact_schema, listed_description

    manager = getattr(mcp, "_tool_manager", None)
    if manager is None:
        return
    for tool in manager.list_tools():
        tool.parameters = compact_schema(tool.parameters)
        tool.description = listed_description(tool.description or "", tool.name)


def _register_minimal(mcp) -> None:
    """Capture the whole surface, then advertise only the meta-tools."""
    from .registry import MINIMAL_TOOLS, ToolRegistry

    registry = ToolRegistry()
    _register_full(registry)
    missing = [t for t in MINIMAL_TOOLS if t not in registry]
    if missing:
        # Advertising nothing usable would be worse than a full surface,
        # so fall back loudly rather than serve an unusable server.
        raise RuntimeError(f"minimal toolset needs {missing}, which were not registered")
    for tool_name in MINIMAL_TOOLS:
        # These close over `registry`, so they discover and dispatch
        # across everything captured above even though the client sees
        # only these two.
        mcp.tool()(registry.get(tool_name).fn)


def _register_full(server, advertised: frozenset[str] | None = None) -> None:
    # Families of tools that differ by a mode register as one tool each;
    # see folds.py. The members, and whatever is not advertised, stay
    # reachable through tool_invoke.
    from .folds import FoldingServer

    mcp = FoldingServer(server, advertised)
    register_all_tools(mcp)
    mcp.finish()


__all__ = [
    "DEFAULT_TOOLSET",
    "TOOLSETS",
    "register_all_tools",
    "register_altium365_tools",
    "register_annotation_matrix_tools",
    "register_application_tools",
    "register_audit_tools",
    "register_board_check_tools",
    "register_convention_tools",
    "register_convert_tools",
    "register_design_tools",
    "register_eda_tools",
    "register_footprint_tools",
    "register_generic_tools",
    "register_guidance_tools",
    "register_ipc_batch_tools",
    "register_length_units_tools",
    "register_library_tools",
    "register_meta_tools",
    "register_parts_tools",
    "register_pcb_tools",
    "register_physics_calc_tools",
    "register_project_tools",
    "register_render_tools",
    "register_request_prompts",
    "register_review_tools",
    "register_route_tools",
    "register_rows_tools",
    "register_sch_template_tools",
    "register_schdoc_check_tools",
    "register_sim_tools",
    "register_tools",
    "register_uiauto_tools",
    "register_update_tools",
]
