# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The families of tools advertised as one tool each, and how to name a
tool to an agent.

Plain tables and lookups, kept below the tool modules so the design and
render layers can say "audit kind=acute_angles" without importing the
tools. tools/folds.py builds the family tools from these tables.
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = [
    "FOLDS",
    "Fold",
    "built_members",
    "call_form",
    "reach_of",
]


@dataclass(frozen=True)
class Fold:
    """One advertised family tool."""

    summary: str
    #: Members named outright, kind -> tool name.
    members: dict = field(default_factory=dict)
    #: Members found by prefix; the kind is the name without it.
    prefixes: tuple = ()
    #: The name of the dispatch argument.
    key: str = "kind"


FOLDS: dict[str, Fold] = {
    "pcb_calc": Fold(
        summary=(
            "Engineering calculators: impedance, widths for current or "
            "impedance, terminations, length matching, thermal vias, "
            "reactance, resonance, wavelength, PDN target, wire gauge, "
            "fusing current, via and spiral inductance, padstacks. "
            "Offline, except polygon_area, which reads the open board."
        ),
        prefixes=("pcb_calc_",),
    ),
    "audit": Fold(
        summary=(
            "Design audits on the open board or project. Each kind "
            "reports what it examined and every finding."
        ),
        prefixes=("audit_find_", "audit_"),
    ),
    "app_ui": Fold(
        summary=(
            "Drive Altium's interface directly: dialog controls, "
            "lists, grids, tabs, trees, keystrokes, typing, canvas "
            "clicks, context menus and toolbars. A LAST RESORT: use an "
            "API tool when one exists (ask tool_guide first)."
        ),
        key="action",
        members={
            "activate_row": "app_activate_row",
            "dialog_tab": "app_dialog_tab",
            "expand_tree_node": "app_expand_tree_node",
            "invoke_element": "app_invoke_element",
            "scroll_control": "app_scroll_control",
            "set_dialog_control": "app_set_dialog_control",
            "set_dropdown": "app_set_dropdown",
            "set_grid_cell": "app_set_grid_cell",
            "wait_for_dialog": "app_wait_for_dialog",
            "read_window": "app_read_window",
            "type_text": "app_type_text",
            "send_keys": "app_send_keys",
            "canvas": "app_canvas",
            "context_menu": "app_context_menu",
            "toolbar": "app_toolbar",
        },
    ),
    "app_menu": Fold(
        summary=(
            "Run an Altium menu command. find: search the menus by "
            "text. run: dispatch the command a menu path maps to. "
            "click: click the real menu. drive: click it and answer "
            "the dialogs it raises."
        ),
        key="how",
        members={
            "find": "app_find_menu_command",
            "run": "app_run_menu",
            "click": "app_click_menu",
            "drive": "app_run_ui_command",
        },
    ),
    "pcb_body": Fold(
        summary=(
            "Place a free 3D body on the open board: a STEP model, an "
            "extruded outline, or a cylinder or sphere."
        ),
        members={
            "step": "pcb_place_3d_body",
            "extruded": "pcb_place_extruded_body",
            "simple": "pcb_place_simple_body",
        },
    ),
    "app_checkpoints": Fold(
        summary=(
            "Snapshots of the project's files: make one before a risky "
            "change, list them, restore one."
        ),
        key="action",
        members={
            "make": "app_checkpoint",
            "list": "app_list_checkpoints",
            "restore": "app_restore_checkpoint",
        },
    ),
}

#: Members of every family tool built so far, fold name -> {kind: tool}.
_BUILT: dict[str, dict[str, str]] = {}


def built_members(fold_name: str) -> dict[str, str]:
    """The members a family tool was built with, kind -> tool name."""
    return dict(_BUILT.get(fold_name, {}))


def _fold_of(name: str) -> tuple[str, str] | None:
    """(fold name, kind) for a member tool, or None."""
    for fold_name, fold in FOLDS.items():
        for kind, member in fold.members.items():
            if member == name:
                return fold_name, kind
        for prefix in fold.prefixes:
            if name.startswith(prefix):
                return fold_name, name[len(prefix) :]
    return None


def reach_of(name: str) -> str | None:
    """How an unadvertised tool is reached, or None for an advertised one."""
    found = _fold_of(name)
    if found:
        fold_name, kind = found
        return f"{fold_name}({FOLDS[fold_name].key}='{kind}', args={{...}})"
    return None


def call_form(name: str) -> str:
    """How to name a tool to an agent: the advertised tool that runs it.

    A family member reads ``audit kind=acute_angles``; any other name is
    returned unchanged.
    """
    found = _fold_of(name)
    if found:
        fold_name, kind = found
        return f"{fold_name} {FOLDS[fold_name].key}={kind}"
    return name
