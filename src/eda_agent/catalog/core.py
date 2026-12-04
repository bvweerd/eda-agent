# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The core toolset: the tools a client is shown by default.

Every tool's schema and description is sent with the tool listing, on
every session, before the first call. All of them together are about
600,000 characters; these are the everyday ones, and the rest stay one
``tool_invoke`` away (``tool_catalog`` finds them).

A tool belongs here when a typical schematic-to-board session calls it,
or when guidance tells the model to call it first. Generic ``obj_*``
tools cover most single-object edits, so few type-specific editors are
listed.
"""

from __future__ import annotations

CORE_TOOLS = frozenset(
    {
        # Finding and running everything else.
        "tool_catalog",
        "tool_invoke",
        "tool_guide",
        "server_update",
        # The application and its documents.
        "app_ping",
        "app_context",
        "app_list_documents",
        "app_set_active_document",
        "app_create_document",
        "app_save_document",
        "app_save_all",
        "app_close_document",
        "app_checkpoints",
        "app_ui",
        "app_menu",
        # Projects: compile, read the netlist, sync, outputs.
        "proj_open",
        "proj_create",
        "proj_list_documents",
        "proj_compile",
        "proj_get_nets",
        "proj_get_component_info_many",
        "proj_get_bom",
        "proj_annotate",
        "proj_run_erc",
        "proj_sync_pcb",
        "proj_compare_sch_pcb",
        "proj_run_outjob",
        "proj_generate_fab_package",
        # Any object on any document.
        "obj_query",
        "obj_count",
        "obj_create",
        "obj_modify",
        "obj_delete",
        # Schematic.
        "sch_place_components",
        "sch_place_wires",
        "sch_place_net_label",
        "sch_place_power_port",
        "sch_set_components_parameters",
        "sch_render_svg",
        # Board.
        "pcb_get_components",
        "pcb_plan_placement",
        "pcb_place_tracks",
        "pcb_place_vias",
        "pcb_get_unrouted_nets",
        "pcb_route_brief",
        "pcb_autoroute",
        "pcb_autoroute_apply",
        "pcb_run_drc",
        "pcb_create_design_rule",
        "pcb_set_rule_properties",
        "pcb_place_polygon",
        "pcb_repour_polygons",
        "pcb_set_board_shape",
        "pcb_render_svg",
        "pcb_calc",
        # Libraries and parts.
        "lib_search",
        "lib_get_components",
        "lib_get_pin_list",
        "lib_create_ic_symbol",
        "lib_create_standard_footprint",
        "lib_create_footprint_from_package",
        "lib_link_footprint",
        "part_search",
        "part_fetch",
        # Design flow and review.
        "design_next_action",
        "design_session_log",
        "design_review_snapshot",
        "design_job_status",
        "design_job_result",
        "audit",
    }
)
