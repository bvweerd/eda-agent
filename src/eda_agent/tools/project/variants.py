# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Project variants.

Part of the project tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any

from ...bridge import get_bridge


def register(mcp):
    """Register these 9 project tools."""

    # ------------------------------------------------------------------
    # Variant management tools
    # ------------------------------------------------------------------

    @mcp.tool()
    async def proj_list_variants(
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """List all project variants with their component overrides.

        Compiles the project and returns every variant definition including
        component variation details (Fitted / Not Fitted / Alternate) and
        any parameter overrides.

        Args:
            project_path: Optional project path. If None, uses active project.

        Returns:
            Dictionary with "variants" array and "count". Each variant has
            name, description, its own ``parameters``, and variations
            array (designator, unique_id, kind, alternate_part (Altium
            reads it from the varied Comment, so a fitted part with a
            varied Comment shows one too),
            ``alternate_link`` for an alternate: the alternate's library,
            symbol reference and footprint, and ``parameters``, the varied
            parameter values).
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async("project.get_variants", params)
        return result

    @mcp.tool()
    async def proj_get_active_variant(
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Get the currently active project variant.

        Args:
            project_path: Optional project path. If None, uses active project.

        Returns:
            Dictionary with variant "name" and "description".
            Returns "[No Variations]" if no variant is active.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async(
            "project.get_active_variant", params
        )
        return result

    @mcp.tool()
    async def proj_set_active_variant(
        variant_name: str,
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Switch the active project variant, or back to the base design.

        Args:
            variant_name: The variant's name or description, or
                "[No Variations]" for the base design.
            project_path: Optional project path. If None, uses active project.

        Returns:
            ``success``, ``variant_name`` (the variant now current) and
            ``verified``, read back from the project; ``success`` false
            with ``current_variant`` and a ``reason`` otherwise.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"variant_name": variant_name}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async(
            "project.set_active_variant", params
        )
        return result

    @mcp.tool()
    async def proj_export_variant_matrix_csv(
        output_path: str = "",
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Write the variant fitted/not-fitted matrix to a CSV.

        One row per component (every one), one column per variant, each
        cell ``Fitted`` / ``Not Fitted`` / ``Alternate``.

        Args:
            output_path: Destination .csv. Defaults to
                ``workspace/variant_matrix.csv``.
            project_path: Optional project path. If None, uses the focused
                project.

        Returns:
            {"output_path", "component_count", "variant_count"} or an error.
        """
        from pathlib import Path

        from ...config import get_config
        from ...export.variant_matrix_csv import format_variant_matrix_csv

        bridge = get_bridge()
        params: dict[str, Any] = {}
        if project_path:
            params["project_path"] = project_path
        matrix = await bridge.send_command_async(
            "project.get_variant_matrix", params
        )
        if not isinstance(matrix, dict) or "rows" not in matrix:
            return {"success": False,
                    "error": "could not read variant matrix (open a PcbDoc project)"}

        csv_text = format_variant_matrix_csv(matrix)
        if output_path:
            out = Path(output_path)
        else:
            out = get_config().workspace_dir / "variant_matrix.csv"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(csv_text, encoding="utf-8")
        return {
            "success": True,
            "output_path": str(out),
            "component_count": matrix.get("component_count",
                                          len(matrix.get("rows") or [])),
            "variant_count": len(matrix.get("variants") or []),
        }

    @mcp.tool()
    async def proj_print_all_variants(
        output_dir: str = "",
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Export a PDF for every project variant.

        One ``<variant>.pdf`` per variant, each made active in turn; the
        original variant is restored at the end.

        Args:
            output_dir: Folder for the per-variant PDFs. Defaults to the
                workspace directory.
            project_path: Optional project path. If None, uses the focused
                project.

        Returns:
            {"exported": [{variant, output_path, ok, error}], "count"} plus
            ``restored``: the variant put back, or null if putting it
            back FAILED: the project is then on another variant, and any
            variant-sensitive call (a BOM, an export,
            ``pcb_apply_dnp_paste_exclusion``) acts on the wrong set. A
            failure also carries ``restore_error`` and a ``note``.
        """
        from pathlib import Path

        from ...config import get_config

        bridge = get_bridge()
        params: dict[str, Any] = {}
        if project_path:
            params["project_path"] = project_path

        listing = await bridge.send_command_async("project.get_variants", params)
        variants = (listing or {}).get("variants", []) if isinstance(listing, dict) else []
        active = await bridge.send_command_async("project.get_active_variant", params)
        original = (active or {}).get("name") if isinstance(active, dict) else None

        base = Path(output_dir) if output_dir else get_config().workspace_dir
        base.mkdir(parents=True, exist_ok=True)

        def _safe(s: str) -> str:
            return "".join(c if c.isalnum() or c in "-_." else "_" for c in s) or "variant"

        exported: list[dict[str, Any]] = []
        for var in variants:
            vname = var.get("name") if isinstance(var, dict) else str(var)
            if not vname:
                continue
            out_pdf = base / f"{_safe(vname)}.pdf"
            entry: dict[str, Any] = {"variant": vname, "output_path": str(out_pdf),
                                     "ok": False, "error": ""}
            try:
                set_params = dict(params, variant_name=vname)
                await bridge.send_command_async("project.set_active_variant", set_params)
                res = await bridge.send_command_async(
                    "project.export_pdf", {"output_path": str(out_pdf)}
                )
                entry["ok"] = bool(isinstance(res, dict) and res.get("success", True))
                if isinstance(res, dict) and res.get("error"):
                    entry["error"] = str(res["error"])
            except Exception as exc:  # noqa: BLE001 - keep going across variants
                entry["error"] = str(exc)
            exported.append(entry)

        # Restore the variant that was active before we started.
        #
        # Report whether that WORKED, not merely that it was attempted.
        # This loop leaves the project on the last variant it touched,
        # so a swallowed failure here hands back a project whose active
        # variant is not the one the caller had, and every
        # variant-sensitive operation after it acts on the wrong set:
        # an export, a BOM, or pcb_apply_dnp_paste_exclusion stripping
        # paste off the components the OTHER variant does not fit.
        restored: str | None = None
        restore_error = ""
        if original:
            try:
                await bridge.send_command_async(
                    "project.set_active_variant", dict(params, variant_name=original)
                )
                restored = original
            except Exception as exc:  # noqa: BLE001 - the error goes into the result
                restore_error = str(exc)

        result: dict[str, Any] = {
            "exported": exported,
            "count": sum(1 for e in exported if e["ok"]),
            "restored": restored,
        }
        if restore_error:
            result["restore_error"] = restore_error
            result["active_variant_unknown"] = True
            result["note"] = (
                "the originally-active variant could not be restored, so "
                "the project is left on the last variant exported. Set it "
                "back with proj_set_active_variant before any "
                "variant-sensitive operation."
            )
        return result

    @mcp.tool()
    async def proj_create_variant(
        name: str,
        description: str = "",
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Create a new project variant.

        After creating, use `proj_set_active_variant` to switch to it,
        and `proj_set_component_variation` to mark parts not fitted or
        give them an alternate part.

        Altium saves only the description and shows it as the variant's
        name; leave ``description`` empty and it takes ``name``. A name
        that differs from the description lasts until the project is
        reopened.

        Args:
            name: Name for the new variant
            description: Optional description
            project_path: Optional project path. If None, uses active project.

        Returns:
            Dictionary confirming creation with name and description
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"name": name}
        if description:
            params["description"] = description
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async(
            "project.create_variant", params
        )
        return result

    @mcp.tool()
    async def proj_rename_variant(
        variant: str,
        new_name: str,
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Rename a project variant.

        Altium saves a variant's description and shows it as the name, so
        the new name is written there (and to the in-memory name). A name
        another variant already has is refused. The name is read back.

        Args:
            variant: The variant's current name or description.
            new_name: Its new name.
            project_path: The .PrjPcb. Defaults to the focused project.

        Save the project (proj_save) to keep the change.

        Returns:
            ``name_before``, ``name``, ``was_active`` and ``applied``.
        """
        if not variant.strip() or not new_name.strip():
            return {"ok": False, "reason": "variant and new_name are required"}
        params: dict[str, Any] = {"variant": variant.strip(),
                                  "new_name": new_name.strip()}
        if project_path:
            params["project_path"] = project_path
        return await get_bridge().send_command_async(
            "project.rename_variant", params, timeout=60.0)

    @mcp.tool()
    async def proj_copy_variant(
        source: str,
        name: str,
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Start a new variant from an existing variant's entries.

        Carries over every entry (fitted, not fitted, alternate with its
        library link), every varied parameter value and the variant's own
        parameters, then compares each entry with its source. Also the way
        to keep a copy before ``proj_delete_variant``.

        Args:
            source: The variant to copy, by name or description.
            name: The new variant's name (saved as its description, which
                Altium shows as the name); one already in use is refused.
            project_path: The .PrjPcb. Defaults to the focused project.

        Save the project (proj_save) to keep the change.

        Returns:
            ``entries_copied``, ``parameter_values_copied``,
            ``variant_parameters``, ``alternate_links_not_copied``,
            ``differs`` (designators whose copy does not match) and
            ``applied``.
        """
        if not source.strip() or not name.strip():
            return {"ok": False, "reason": "source and name are required"}
        params: dict[str, Any] = {"source": source.strip(), "name": name.strip()}
        if project_path:
            params["project_path"] = project_path
        return await get_bridge().send_command_async(
            "project.copy_variant", params, timeout=120.0)

    @mcp.tool()
    async def proj_delete_variant(
        variant_name: str,
        project_path: str | None = None,
    ) -> dict[str, Any]:
        """Delete a project variant, with every component variation in it.

        NOT REVERSIBLE: run ``proj_copy_variant`` first to keep a copy.
        Read the variant with ``proj_list_variants`` first if you did not
        create it; ``entries_removed`` reports how many went. Addressed
        by name, since deleting one renumbers the rest.

        Args:
            variant_name: name of the variant to remove.
            project_path: optional project path; defaults to the focused
                project.

        Returns:
            ``{"success": true, "variant_name": ..., "entries_removed": N,
            "variant_count_before": N, "variant_count_after": N,
            "verified": true}``, or ``success: false`` with a ``reason``
            when the variant is still listed afterwards.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"variant_name": variant_name}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async(
            "project.delete_variant", params
        )
        return result
