# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Project and document parameters.

Part of the project tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any, Optional

from ...bridge import get_bridge
from ..option_hints import project_option_collision


def register(mcp):
    """Register these 6 project tools."""

    @mcp.tool()
    async def proj_get_parameters(
        project_path: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Get all parameters defined at the project level.

        Args:
            project_path: Optional project path. If None, uses active project.

        Returns:
            List of parameter dictionaries with name and value
        """
        bridge = get_bridge()
        params = {}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async("project.get_parameters", params)
        return result

    @mcp.tool()
    async def proj_set_parameter(
        name: str, value: str, project_path: Optional[str] = None
    ) -> dict[str, Any]:
        """Set a project-level parameter, new or existing, and write the
        project file (only that file).

        Args:
            name: Parameter name
            value: Parameter value
            project_path: Optional project path. If None, uses active project.

        Returns:
            Dictionary confirming the operation
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"name": name, "value": value}
        if project_path:
            params["project_path"] = project_path

        result = await bridge.send_command_async("project.set_parameter", params)
        # A PROJECT PARAMETER IS NOT A PROJECT OPTION, and the names
        # collide. Asking for hierarchy_mode here creates a user
        # parameter of that name and verifies it, correctly, while the
        # actual setting is untouched. Nothing said so, and the reply
        # looked like a success because it was one, of a different thing.
        hint = project_option_collision(name)
        if hint and isinstance(result, dict):
            result["_hint_not_a_project_option"] = hint
        return result

    @mcp.tool()
    async def proj_remove_parameter(
        name: str, project_path: Optional[str] = None
    ) -> dict[str, Any]:
        """Remove a project-level parameter and write the project file
        (only that file).

        Args:
            name: Parameter name (exact).
            project_path: The .PrjPcb. Defaults to the focused project.

        Returns:
            ``removed`` (read back), ``parameters_before`` /
            ``parameters_after`` and ``project_file_saved``. A name the
            project does not have is refused (NOT_FOUND).
        """
        if not name or not name.strip():
            return {"ok": False, "reason": "name is required"}
        params: dict[str, Any] = {"name": name}
        if project_path:
            params["project_path"] = project_path
        return await get_bridge().send_command_async(
            "project.remove_parameter", params)

    @mcp.tool()
    async def proj_push_parameters() -> dict[str, Any]:
        """Copy all project-level parameters onto each loaded schematic sheet.

        Every project parameter is written as a document (sheet) parameter on
        each LOADED schematic in the focused project, so title blocks can
        reference project-wide values. Unloaded sheets are skipped -- call
        ``proj_load_sheets`` first to include every sheet.

        Returns:
            Dict with param_count, sheets_updated, sheets_skipped_not_loaded,
            and params_pushed.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "project.push_params_to_sheets", {}
        )

    @mcp.tool()
    async def proj_set_parameter_variation(
        variant: str,
        designator: str,
        parameters: dict[str, Optional[str]],
        project_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Set or clear the parameter values one part takes in a variant,
        e.g. R5's Value 4k7 in variant "Lite" while the base design has 10k.

        A value of None clears that parameter's variation, so the part
        takes the base value again. A part with no entry in the variant
        gets a fitted one to hold the values; a not-fitted part is
        refused. Every value is read back. ``proj_get_bom`` with
        ``variant`` applies them. Altium keeps an alternate part's name
        as its varied Comment, so changing Comment on an alternate
        renames the alternate.

        Args:
            variant: The variant's name or description.
            designator: The part, e.g. "R5".
            parameters: Parameter name to value, e.g. {"Value": "4k7",
                "Comment": "4k7"}; None clears it.
            project_path: The .PrjPcb. Defaults to the focused project.

        Save the project (proj_save) to keep the change.

        Returns:
            ``parameters`` (the part's varied values afterwards),
            ``entry_created``, ``not_on_part`` (names the part does not
            carry, written anyway), ``not_applied`` and ``applied``.
        """
        if not variant.strip() or not designator.strip():
            return {"ok": False, "reason": "variant and designator are required"}
        if not parameters:
            return {"ok": False, "reason": "parameters is empty"}
        sets: list[str] = []
        clears: list[str] = []
        for name, value in parameters.items():
            name = str(name).strip()
            if not name or "=" in name or "~~" in name:
                return {"ok": False, "reason": f"bad parameter name {name!r}"}
            if value is None:
                clears.append(name)
            elif "~~" in str(value):
                return {"ok": False, "reason": f"the value of {name} contains '~~'"}
            else:
                sets.append(f"{name}={value}")
        params: dict[str, Any] = {"variant": variant.strip(),
                                  "designator": designator.strip()}
        if sets:
            params["set"] = "~~".join(sets)
        if clears:
            params["clear"] = "~~".join(clears)
        if project_path:
            params["project_path"] = project_path
        return await get_bridge().send_command_async(
            "project.set_parameter_variation", params, timeout=120.0)

    @mcp.tool()
    async def proj_set_document_parameter(
        file_path: str,
        name: str,
        value: str,
    ) -> dict[str, Any]:
        """Set a document-level parameter on a specific schematic sheet.

        Useful for per-sheet title block data (e.g., "SheetTitle", "Revision").
        If the parameter already exists it is updated; otherwise a new hidden
        parameter object is created on the sheet. Of two with one name the
        first is updated; sch_sheet_parameters picks one by index, adds
        sheet rules and removes parameters.

        The sheet must be loaded (`proj_load_sheets`), else NOT_LOADED.
        The sheet is marked modified, not written: `app_save_all` or
        `proj_save` writes it.

        Args:
            file_path: Full path to the schematic document (.SchDoc).
                Use Windows-style backslashes (e.g. C:\\path\\Sheet.SchDoc),
                not forward slashes.
            name: Parameter name
            value: Parameter value

        Returns:
            Dictionary with file_path, name, value, action (added /
            updated), saved=false and pending_save=true.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "project.set_document_parameter",
            {"file_path": file_path, "name": name, "value": value},
        )
        return result
