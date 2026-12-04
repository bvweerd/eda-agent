# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Maintenance

Part of the library tools; see the package docstring.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...bridge import get_bridge
from ...config import get_config
from . import (
    _GEOMETRY_TIMEOUT,
    _LABEL_OP_KEYS,
    _PCBLIB_CHECKS,
    _SCHLIB_CHECKS,
    _batch_encoding,
    _encode_layer_ops,
    _first_unencodable,
    _mils,
    _read_library_geometry,
    _schlib_check_report,
    _standard_symbol_warnings,
)


def register(mcp):
    """Register these 16 library tools."""

    @mcp.tool()
    async def lib_reload_library(library_path: str) -> dict[str, Any]:
        """Close and reopen a PcbLib so Altium rebuilds its caches from disk.

        A text's extent is not refreshed after it moves or is resized until
        the library is reloaded, so reload between a write and the next read.

        SAVE FIRST: this does not save, and closing a dirty document loses the
        edits or raises a prompt. ``lib_fix_designators`` already does this.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.reload_library", {"library_path": library_path}, timeout=_GEOMETRY_TIMEOUT
        )

    @mcp.tool()
    async def lib_audit_styles(
        library_path: str | None = None,
        with_comment: bool = False,
        with_parameters: bool = False,
        with_pins: bool = False,
        expect_designator_font_id: int | None = None,
        expect_designator_color: int | None = None,
        limit: int = 5000,
        timeout: float | None = None,
        check_standard_symbols: bool = False,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """Audit label styles across every symbol of a library in one call.

        Reports each symbol's designator style; comment, parameter styles
        and pins are opt-in. With an ``expect_designator_*`` filter only
        the symbols that do NOT match come back.
        ``check_standard_symbols`` adds ``standard_symbol_warnings``:
        amplifiers drawn as a rectangle instead of a triangle (warns only).

        Args:
            library_path: .SchLib (default: the focused one).
            with_comment: Add the comment style.
            with_parameters: Add parameter styles (slower).
            with_pins: Add pins, ``body`` (rectangle and polygon counts)
                and description.
            check_standard_symbols: Flag rectangular amplifiers (implies
                with_pins).
            expect_designator_font_id: Keep only symbols whose designator
                font differs.
            expect_designator_color: Keep only symbols whose designator
                colour differs (BGR int, e.g. 8388608 for navy).
            limit: Cap on symbols returned (default 5000).
            timeout: Poll timeout in seconds.
            refresh: SAVE the library and read it back in first. Symbols
                are listed from the saved file, so ones created or changed
                since the last save are otherwise missing or stale.

        Returns:
            library_path, count, mismatch_count, limit, truncated,
            filter_applied, refreshed, ``components`` [{name, designator,
            mismatched, comment?, pins?, parameter_styles?}].
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"limit": str(limit)}
        if library_path:
            params["library_path"] = library_path
        if with_comment:
            params["with_comment"] = "true"
        if with_parameters:
            params["with_parameters"] = "true"
        if with_pins or check_standard_symbols:
            params["with_pins"] = "true"
        if expect_designator_font_id is not None:
            params["expect_designator_font_id"] = str(expect_designator_font_id)
        if expect_designator_color is not None:
            params["expect_designator_color"] = str(expect_designator_color)
        if refresh:
            params["refresh"] = "true"
        result = await bridge.send_command_async(
            "library.audit_styles",
            params,
            timeout=timeout,
        )
        result = result or {}
        if check_standard_symbols and isinstance(result, dict):
            result["standard_symbol_warnings"] = _standard_symbol_warnings(
                result.get("components") or []
            )
        return result

    @mcp.tool()
    async def lib_set_label_formats(
        ops: list[dict[str, Any]],
        component_name: str | None = None,
        library_path: str | None = None,
        only_mismatched: bool = True,
        limit: int = 5000,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Set label styles on SchLib symbols, several targets in ONE call
        (no single-target variant), across one symbol or the whole library.

        Each op writes only the fields it gives (at least one):
            {"target": "designator" | "comment" | "parameter:<Name>",
             "font_id", "color" (BGR int), "is_hidden", "orientation"
             (0/90/180/270), "justification", "x", "y" (mils, symbol
             frame), "text" (e.g. "=Partnumber" on the comment)}
        Resolve font_id with ``obj_get_font_id`` / ``obj_get_font_spec``.

        Args:
            ops: Non-empty list of ops; targets cannot contain ';' or
                '~~'.
            component_name: One symbol only; omit for the whole library.
            library_path: .SchLib (default: the focused one).
            only_mismatched: Skip labels already matching (default True).
            limit: Cap on components in a library walk.
            timeout: Poll timeout override.

        Returns:
            library_path, scope ("single"|"bulk"), total, limit,
            truncated, and ``ops`` [{target, modified, already_compliant,
            missing_target, failed}].
        """
        if not ops:
            return {"ok": False, "reason": "ops must be a non-empty list of style ops"}
        encoded_ops: list[str] = []
        for i, op in enumerate(ops):
            if not isinstance(op, dict):
                return {"ok": False, "reason": f"ops[{i}] must be a dict of style keys"}
            target = op.get("target", "designator")
            if not isinstance(target, str) or ";" in target or "~~" in target:
                return {
                    "ok": False,
                    "reason": f"ops[{i}].target must be a string without ';' or '~~'",
                }
            unknown = sorted(set(op) - _LABEL_OP_KEYS)
            if unknown:
                # A key this does not encode would be dropped on the way to
                # Altium while the reply still said "modified". That is how
                # designator x/y moves reported success and never moved.
                return {
                    "ok": False,
                    "reason": f"ops[{i}] has keys this tool does not set: "
                    f"{unknown}. Known keys: "
                    f"{sorted(_LABEL_OP_KEYS)}",
                }
            parts = [f"target={target}"]
            style_set = False
            if op.get("font_id") is not None:
                parts.append(f"font_id={int(op['font_id'])}")
                style_set = True
            if op.get("color") is not None:
                parts.append(f"color={int(op['color'])}")
                style_set = True
            if op.get("is_hidden") is not None:
                parts.append("is_hidden=" + ("true" if op["is_hidden"] else "false"))
                style_set = True
            if op.get("orientation") is not None:
                parts.append(f"orientation={int(op['orientation'])}")
                style_set = True
            if op.get("justification") is not None:
                parts.append(f"justification={int(op['justification'])}")
                style_set = True
            for axis in ("x", "y"):
                if op.get(axis) is not None:
                    parts.append(f"{axis}={_mils(op[axis])}")
                    style_set = True
            if op.get("text") is not None:
                text = str(op["text"])
                if not text or ";" in text or "~~" in text:
                    return {
                        "ok": False,
                        "reason": f"ops[{i}].text must be non-empty and contain "
                        "neither ';' nor '~~'",
                    }
                parts.append(f"text={text}")
                style_set = True
            if not style_set:
                return {
                    "ok": False,
                    "reason": f"ops[{i}] must set at least one of font_id / "
                    "color / is_hidden / orientation / justification "
                    "/ x / y / text",
                }
            encoded_ops.append(";".join(parts))
        bridge = get_bridge()
        params: dict[str, Any] = {
            "ops": "~~".join(encoded_ops),
            "limit": str(limit),
        }
        if component_name:
            params["component_name"] = component_name
        if library_path:
            params["library_path"] = library_path
        if not only_mismatched:
            params["only_mismatched"] = "false"
        result = await bridge.send_command_async(
            "library.set_label_formats",
            params,
            timeout=timeout,
        )
        return result or {}

    @mcp.tool()
    async def lib_run_across(
        action: str,
        libraries: list[str],
        params: dict[str, Any] | None = None,
        timeout: float = 600.0,
    ) -> dict[str, Any]:
        """Run one library command against several libraries in one call
        (the loop runs inside Altium; each library is still opened).

        Works for commands that accept a ``library_path`` (most reads and
        batch edits). Footprint editing commands (``create_footprint``,
        ``add_footprint_pad``, ``link_3d_model``...) act on the open
        library and cannot be swept.

        Failure is per library: one that will not open does not stop the
        rest, and each is reported separately.

        Args:
            action: Library command without its namespace, e.g.
                "get_components", "batch_rename", "audit_styles".
            libraries: Full paths. Passed to Altium separated by "|",
                which cannot occur in a Windows path.
            params: Parameters shared by every library. Any
                ``library_path`` here is overridden per library.
            timeout: Seconds for the whole sweep, not per library.

        Returns:
            Dict with ``results`` (each: library, success, data, error),
            ``succeeded``, ``failed`` and ``libraries``.
        """
        paths = [str(p).strip() for p in (libraries or []) if str(p).strip()]
        if not paths:
            return {
                "success": False,
                "error": (
                    "libraries is empty, so nothing would run. A "
                    "sweep over no libraries would report a clean "
                    "pass having done nothing"
                ),
            }
        if not str(action or "").strip():
            return {"success": False, "error": "action is required"}
        bad = [p for p in paths if "|" in p]
        if bad:
            return {
                "success": False,
                "error": (
                    f"a library path contains the '|' separator, "
                    f"so the list cannot be split safely: {bad}"
                ),
            }

        merged: dict[str, Any] = dict(params or {})
        merged.pop("library_path", None)

        # A `layers` LIST has to be encoded the same way
        # lib_set_mech_layers encodes it. Passed through raw it arrives
        # as a JSON array, the handler parses no operations from it, and
        # the sweep reports a success per library having changed
        # nothing. Anything already a string is left alone, so a caller
        # who encoded it themselves is not re-encoded.
        if isinstance(merged.get("layers"), (list, tuple)):
            encoded = _encode_layer_ops(merged["layers"])
            if isinstance(encoded, dict):
                return encoded
            merged["layers"] = encoded

        # Every value crossing the bridge is a JSON string field. A
        # nested object or list in any other parameter would arrive the
        # same way `layers` did, so it is refused rather than silently
        # flattened into something the handler cannot read.
        for key, value in merged.items():
            if isinstance(value, (list, tuple, dict)):
                return {
                    "success": False,
                    "error": (
                        f"params[{key!r}] is a "
                        f"{type(value).__name__}, which the "
                        f"handler receives as raw JSON and cannot "
                        f"parse. Pass it in the encoded form that "
                        f"action expects."
                    ),
                }

        merged["action"] = str(action).strip()
        merged["libraries"] = "|".join(paths)

        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.run_across",
            merged,
            timeout=timeout,
        )
        return result or {}

    @mcp.tool()
    async def lib_batch_set_params(
        assignments: list[dict[str, str]],
        library_path: str | None = None,
    ) -> dict[str, Any]:
        """Batch set parameters on library components.

        Each assignment updates or creates one parameter. Three names set
        properties instead: ``"Description"``, ``"Designator"`` (the
        default, e.g. ``"U?"``) and ``"Comment"`` (e.g. ``"=Partnumber"``).
        A created parameter is hidden; ``lib_set_label_formats`` shows,
        hides or moves it.

        Args:
            assignments: List of dicts with keys:
                - component_name: Name of the component in the library
                - param_name: Parameter name (e.g., "Partnumber", "Manufacturer"),
                  or the special "Description" / "Designator" / "Comment" keys
                - param_value: Value to set
            library_path: Path to library (uses active library if not specified)

        Returns:
            Dictionary with counts of updated, created, and failed assignments
        """
        if not assignments:
            return {
                "ok": False,
                "reason": "assignments must be a non-empty list of "
                "component_name/param_name/param_value dicts",
            }
        # Validate keys and values BEFORE touching the workspace, so a
        # bad call leaves no half-written batch file behind.
        required_keys = {"component_name", "param_name", "param_value"}
        encoding = _batch_encoding()
        for i, a in enumerate(assignments):
            missing = required_keys - set(a.keys())
            if missing:
                return {
                    "ok": False,
                    "reason": f"assignment {i} is missing required keys: "
                    f"{', '.join(sorted(missing))}",
                }
            for key in required_keys:
                if "|" in str(a[key]):
                    return {
                        "ok": False,
                        "reason": f"assignment {i}: '{key}' value contains the "
                        "pipe character '|' which would corrupt the "
                        "batch file",
                    }
                try:
                    str(a[key]).encode(encoding)
                except UnicodeEncodeError:
                    bad = _first_unencodable(str(a[key]), encoding)
                    return {
                        "ok": False,
                        "reason": f"assignment {i}: '{key}' contains "
                        f"{bad!r}, which the Altium-side batch "
                        f"reader's codepage ({encoding}) cannot "
                        "represent; use a plain-text equivalent",
                    }

        config = get_config()
        config.ensure_workspace()
        batch_path = config.workspace_dir / "batch_params.txt"

        # Windows would translate the newline into CR LF here. The
        # Pascal reader splits on the newline and leaves the carriage
        # return attached to the LAST field on the line, so a rename
        # wrote a LibReference ending in CR and a parameter got a CR
        # in its value. The Pascal side trims as well; both, because
        # either alone leaves the other half of the contract unstated.
        with open(batch_path, "w", encoding=encoding, newline="") as f:
            for a in assignments:
                f.write(f"{a['component_name']}|{a['param_name']}|{a['param_value']}\n")

        bridge = get_bridge()
        params = {"batch_file": str(batch_path)}
        if library_path:
            params["library_path"] = library_path
        result = await bridge.send_command_async("library.batch_set_params", params, timeout=120.0)
        return result

    async def lib_batch_rename(
        assignments: list[dict[str, str]],
        library_path: str | None = None,
    ) -> dict[str, Any]:
        """Batch rename components in a schematic library.

        What ``lib_rename_component(items=[...])`` runs by name, kept under
        this name for callers that use it.

        Each assignment renames one component from old_name to new_name.

        Args:
            assignments: List of dicts with keys:
                - old_name: Current name of the component in the library
                - new_name: New name for the component
            library_path: Path to library (uses active library if not specified)

        Returns:
            Dictionary with counts of renamed and failed assignments
        """
        if not assignments:
            return {
                "ok": False,
                "reason": "assignments must be a non-empty list of old_name/new_name dicts",
            }
        # Validate keys and values BEFORE touching the workspace, so a
        # bad call leaves no half-written batch file behind.
        required_keys = {"old_name", "new_name"}
        encoding = _batch_encoding()
        for i, a in enumerate(assignments):
            missing = required_keys - set(a.keys())
            if missing:
                return {
                    "ok": False,
                    "reason": f"assignment {i} is missing required keys: "
                    f"{', '.join(sorted(missing))}",
                }
            for key in required_keys:
                if "|" in str(a[key]):
                    return {
                        "ok": False,
                        "reason": f"assignment {i}: '{key}' value contains the "
                        "pipe character '|' which would corrupt the "
                        "batch file",
                    }
                try:
                    str(a[key]).encode(encoding)
                except UnicodeEncodeError:
                    bad = _first_unencodable(str(a[key]), encoding)
                    return {
                        "ok": False,
                        "reason": f"assignment {i}: '{key}' contains "
                        f"{bad!r}, which the Altium-side batch "
                        f"reader's codepage ({encoding}) cannot "
                        "represent; use a plain-text equivalent",
                    }

        config = get_config()
        config.ensure_workspace()
        batch_path = config.workspace_dir / "batch_rename.txt"

        # Windows would translate the newline into CR LF here. The
        # Pascal reader splits on the newline and leaves the carriage
        # return attached to the LAST field on the line, so a rename
        # wrote a LibReference ending in CR and a parameter got a CR
        # in its value. The Pascal side trims as well; both, because
        # either alone leaves the other half of the contract unstated.
        with open(batch_path, "w", encoding=encoding, newline="") as f:
            for a in assignments:
                f.write(f"{a['old_name']}|{a['new_name']}\n")

        bridge = get_bridge()
        params = {"batch_file": str(batch_path)}
        if library_path:
            params["library_path"] = library_path
        result = await bridge.send_command_async("library.batch_rename", params, timeout=120.0)
        return result

    @mcp.tool()
    async def lib_diff_libraries(
        library_a: str,
        library_b: str,
    ) -> dict[str, Any]:
        """Compare two schematic libraries and report differences.

        Returns which components are only in library A, only in B, or shared.

        Args:
            library_a: Full path to the first SchLib file
            library_b: Full path to the second SchLib file

        Returns:
            Dictionary with only_in_a, only_in_b, common arrays,
            and count_a, count_b, only_a, only_b, shared counts
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.diff_libraries",
            {"library_a": library_a, "library_b": library_b},
            timeout=60.0,
        )
        return result

    @mcp.tool()
    async def lib_copy_component(
        source_name: str,
        new_name: str | None = None,
        source_library: str | None = None,
        dest_library: str | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Copy a component WITHIN or BETWEEN schematic libraries.

        Copies pins, graphics and parameters. The destination ends
        focused with the copy selected; save with ``app_save_all``.

        Args:
            source_name: lib_ref of the component to copy.
            new_name: lib_ref for the clone. Defaults to ``source_name``
                (natural choice for cross-library copies that should
                keep their identity).
            source_library: .SchLib path to read from. Defaults to the
                currently focused document.
            dest_library: .SchLib path to write to. Omit (or pass the
                same path as ``source_library``) for a same-library
                duplicate.
            overwrite: When True, a component already named ``new_name``
                in the destination is removed first. Default False
                returns ``NAME_EXISTS`` and changes nothing.

        Returns:
            Dictionary with ``success``, ``source``, ``new_name``,
            ``source_library``, ``dest_library``, ``same_library`` and
            ``overwrote`` flags. ``source_holder`` true: the source held
            one symbol, so a temporary one was shown and removed; the
            source library is left modified, not saved.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"source_name": source_name}
        if new_name:
            params["new_name"] = new_name
        if source_library:
            params["source_library"] = source_library
        if dest_library:
            params["dest_library"] = dest_library
        if overwrite:
            params["overwrite"] = "true"
        result = await bridge.send_command_async(
            "library.copy_component",
            params,
        )
        return result

    @mcp.tool()
    async def lib_move_components(
        source_schlib: str,
        dest_schlib: str,
        names: list[str] | None = None,
        name_regex: str = "",
        delete_from_source: bool = True,
        overwrite: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Move matching components (symbol + params + models) between SchLibs.

        Bulk lib_copy_component: copies each match whole, then removes it
        from the source unless ``delete_from_source`` is False. One already
        in the destination is skipped unless ``overwrite``. A failed copy
        is never deleted from the source.

        Args:
            source_schlib: source .SchLib path.
            dest_schlib: destination .SchLib path.
            names: explicit list of component LibReferences to move.
            name_regex: regex matched against source component names when names
                is not given.
            delete_from_source: remove moved components from source (default True).
            overwrite: replace a same-named component already in dest.
            dry_run: report the selection without moving anything. Use it
                with name_regex, which is a ``search``, not a full match
                (``R`` selects every name containing an R).

        Returns:
            {"success": true, "moved": N, "skipped": N, "failed": N}, or
            in dry-run {"dry_run", "resolved", "count", ...}.
        """
        resolved: list[str] = list(names or [])
        if not resolved and name_regex:
            import re

            listing = await get_bridge().send_command_async(
                "library.get_components", {"library_path": source_schlib}
            )
            comps = (listing or {}).get("components") or []
            pat = re.compile(name_regex)
            for c in comps:
                nm = c.get("name") or c.get("lib_ref") or ""
                if nm and pat.search(nm):
                    resolved.append(nm)
        if not resolved:
            return {
                "error": "no components to move: provide names[] or a "
                "name_regex that matches at least one source component"
            }
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "source_schlib": source_schlib,
                "dest_schlib": dest_schlib,
                "resolved": resolved,
                "count": len(resolved),
                "delete_from_source": delete_from_source,
                "overwrite": overwrite,
                "note": "nothing was moved; re-run with dry_run=False",
            }
        # Names ride a '~~'-separated field, and the default is to
        # DELETE the moved parts from the source: a name carrying the
        # separator splits into fragments that can match real parts.
        # Refuse rather than strip.
        bad = [n for n in resolved if "~~" in n]
        if bad:
            return {
                "ok": False,
                "reason": f"component names {bad} contain '~~', which is the "
                "wire-format separator; fragments could match other "
                "parts, so the call is refused",
            }
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.move_components",
            {
                "source_library": source_schlib,
                "dest_library": dest_schlib,
                "names": "~~".join(resolved),
                "delete_from_source": "true" if delete_from_source else "false",
                "overwrite": "true" if overwrite else "false",
            },
        )

    @mcp.tool()
    async def lib_delete_component(
        component_name: str = "",
        library_path: str = "",
        component_index: int | None = None,
    ) -> dict[str, Any]:
        """Delete one symbol from a schematic library (.SchLib).

        Removes one named component; save with app_save_all. An unknown
        name is COMPONENT_NOT_FOUND.

        Args:
            component_name: the component's LibReference (its library name).
            library_path: optional absolute .SchLib path to target; defaults
                to the currently focused library document.
            component_index: alternative to component_name; the integer
                `index` from lib_get_components. Use it to delete a part
                whose name carries unreproducible bytes (embedded quote or
                control char). Provide exactly one of the two.

        Returns:
            {"success": true, "library_path": "...", "deleted": "..."}.
        """
        if not component_name and component_index is None:
            return {
                "ok": False,
                "reason": "provide component_name or component_index to pick the part",
            }
        bridge = get_bridge()
        params: dict[str, Any] = {"library_path": library_path}
        if component_name:
            params["component_name"] = component_name
        if component_index is not None:
            params["component_index"] = component_index
        return await bridge.send_command_async(
            "library.delete_component",
            params,
        )

    @mcp.tool()
    async def lib_rename_component(
        new_name: str = "",
        component_name: str = "",
        library_path: str = "",
        component_index: int | None = None,
        items: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Rename one symbol's LibReference in a schematic library (.SchLib).

        Also repairs a name a caller cannot type (a quote or control
        character from a broken import): address it by
        ``component_index``. A name another component has is NAME_EXISTS.
        Save with app_save_all.

        For several, give ``items``: a list of {component_name, new_name}
        dicts (component_index works too). Items by name in one library
        run as one batch in Altium; arguments given beside ``items`` apply
        to every item.

        Args:
            new_name: the clean LibReference to write.
            component_name: current LibReference of the target. Provide this
                or component_index.
            library_path: optional absolute .SchLib path; defaults to the
                focused library.
            component_index: the integer `index` from lib_get_components,
                the name-free way to pick the target. Provide this or
                component_name.

        Returns:
            {"success": true, "library_path": "...", "old_name": "...",
             "new_name": "..."}. With items by name: the counts of renamed
            and failed; otherwise each item's own reply.
        """
        if items is not None:
            if (
                not isinstance(items, list)
                or not items
                or not all(isinstance(i, dict) for i in items)
            ):
                return {"ok": False, "reason": "items must be a non-empty list of argument dicts"}
            shared = {
                k: v
                for k, v in (
                    ("new_name", new_name),
                    ("component_name", component_name),
                    ("library_path", library_path),
                )
                if v
            }
            merged = [{**shared, **i} for i in items]
            libraries = {m.get("library_path", "") for m in merged}
            by_name = all(
                m.get("component_name") and m.get("new_name") and m.get("component_index") is None
                for m in merged
            )
            if by_name and len(libraries) == 1:
                return await lib_batch_rename(
                    [{"old_name": m["component_name"], "new_name": m["new_name"]} for m in merged],
                    library_path=libraries.pop() or None,
                )
            from ..bulk import run_bulk

            return await run_bulk(lib_rename_component, "lib_rename_component", merged, {}, {})
        if not new_name:
            return {"ok": False, "reason": "lib_rename_component needs new_name, or items"}
        if not component_name and component_index is None:
            return {
                "ok": False,
                "reason": "provide component_name or component_index to pick the part",
            }
        bridge = get_bridge()
        params: dict[str, Any] = {
            "new_name": new_name,
            "library_path": library_path,
        }
        if component_name:
            params["component_name"] = component_name
        if component_index is not None:
            params["component_index"] = component_index
        return await bridge.send_command_async(
            "library.rename_component",
            params,
        )

    @mcp.tool()
    async def lib_check_schlib(
        library_path: str = "",
        checks: list[str] | None = None,
    ) -> dict[str, Any]:
        """Run Altium's own component rule check on a schematic library.

        Checks every symbol for duplicate pins, duplicate parts, missing
        pin numbers, names, designator, footprint or description, and
        gaps in the pin numbering. No report window opens; Altium writes
        its report as <library>.ERR beside the library, and that is
        read back.

        Args:
            library_path: The .SchLib. Defaults to the focused library.
            checks: Only these: duplicate_pins, duplicate_component,
                missing_pin_number, missing_default_designator,
                missing_footprint, missing_description, missing_pin_name,
                missing_pins_in_sequence. ``None`` runs all.

        Returns:
            ``ran``, ``report`` (the .ERR file Altium wrote beside the
            library, None when it wrote none), ``symbols_with_problems``
            and ``problems`` (``symbol`` and the ``problems`` Altium
            named, such as "No Footprint").
        """
        import time

        params: dict[str, Any] = {}
        if checks is not None:
            unknown = [c for c in checks if c not in _SCHLIB_CHECKS]
            if unknown or not checks:
                return {"ok": False, "reason": "checks are: " + ", ".join(_SCHLIB_CHECKS)}
            params["checks"] = "\t".join(checks)
        path = library_path.strip()
        if path:
            if not Path(path).is_file():
                return {"ok": False, "reason": f"{path} is not a file"}
            params["library_path"] = path
        started = time.time() - 2
        reply = await get_bridge().send_command_async("library.check_schlib", params, timeout=180.0)
        if not isinstance(reply, dict) or not reply.get("library"):
            return reply
        report, problems = _schlib_check_report(Path(reply["library"]), started)
        reply["report"] = str(report) if report else None
        reply["symbols_with_problems"] = len(problems)
        reply["problems"] = problems
        return reply

    @mcp.tool()
    async def lib_check_pcblib(
        library_path: str = "",
        checks: list[str] | None = None,
        footprint_name: str = "",
    ) -> dict[str, Any]:
        """Check a PCB library's footprints, as Altium's Component Rule Check.

        The same checks, run here without the dialog: duplicate_pads (one pad name used
        twice), duplicate_primitives (the same object drawn twice on one
        layer), missing_pad_names, mirrored_component (primitives on the
        bottom side only), offset_reference (the origin outside the
        footprint), shorted_copper (pads of different names joined by
        copper), unconnected_copper (copper touching no pad) and
        duplicate_footprints (two footprints with one name). Copper
        touches when Altium measures no gap between two pieces on a
        shared layer; a through-hole pad or via is on every copper layer.
        Each footprint is shown in turn to measure it, and the one shown
        before is shown again at the end. Nothing is changed.

        Args:
            library_path: The .PcbLib. Defaults to the focused library.
            checks: Only these, from the names above. ``None`` runs all.
            footprint_name: Only this footprint.

        Returns:
            ``footprints_checked``, ``footprints_with_problems`` and
            ``footprints`` [{footprint, pieces, problems [{check,
            detail}]}]; positions in a detail are mil from the
            footprint's origin. ``basic_3d_models`` names the footprints
            whose 3D model is only extruded, cylinder or sphere bodies
            when the Config tab does not allow basic 3D models: tell the
            user and ask before replacing any.
        """
        from ...preferences import (
            basic_3d_models_allowed,
            basic_3d_models_report,
            is_basic_3d_model,
        )

        params: dict[str, Any] = {}
        if checks is not None:
            unknown = [c for c in checks if c not in _PCBLIB_CHECKS]
            if unknown or not checks:
                return {"ok": False, "reason": "checks are: " + ", ".join(_PCBLIB_CHECKS)}
            params["checks"] = "\t".join(checks)
        path = library_path.strip()
        if path:
            if not Path(path).is_file():
                return {"ok": False, "reason": f"{path} is not a file"}
            if Path(path).suffix.lower() != ".pcblib":
                return {"ok": False, "reason": "library_path is a .PcbLib"}
            params["library_path"] = path
        if footprint_name.strip():
            params["footprint_name"] = footprint_name.strip()
        bridge = get_bridge()
        result = await bridge.send_command_async("library.check_pcblib", params, timeout=600.0)
        if isinstance(result, dict) and not basic_3d_models_allowed():
            footprints, _ = await _read_library_geometry(bridge, path or None)
            only = footprint_name.strip()
            result.update(
                basic_3d_models_report(
                    [
                        str(fp.get("name") or "")
                        for fp in footprints
                        if (not only or fp.get("name") == only)
                        and "step_bodies" in fp
                        and is_basic_3d_model(
                            int(fp.get("bodies") or 0), int(fp.get("step_bodies") or 0)
                        )
                    ]
                )
            )
        return result

    @mcp.tool()
    async def lib_library_report(
        library_path: str,
        out_path: str = "",
    ) -> dict[str, Any]:
        """Write a library report: every symbol or footprint on one page.

        One HTML page, read through Altium without its dialog: for a
        .SchLib each symbol's description, designator, parts, pins,
        models and parameters; for a .PcbLib each footprint's
        description and pads. One read per entry, so a large library
        takes a while.

        Args:
            library_path: The .SchLib or .PcbLib.
            out_path: The .html to write. Defaults to "<library> Library
                Report.html" beside the library.

        Returns:
            ``report`` (the file), ``kind``, ``entries`` and ``unread``
            (entries Altium gave nothing for, also named on the page).
        """
        from ...export.library_report import render_library_report

        lib = Path(library_path.strip())
        kind = lib.suffix.lower().lstrip(".")
        if kind not in ("schlib", "pcblib"):
            return {"ok": False, "reason": "library_path is a .SchLib or .PcbLib"}
        if not lib.is_file():
            return {"ok": False, "reason": f"{lib} is not a file"}
        out = (
            Path(out_path.strip())
            if out_path.strip()
            else lib.with_name(f"{lib.stem} Library Report.html")
        )
        if out.suffix.lower() not in (".html", ".htm"):
            return {"ok": False, "reason": "out_path is an .html file"}
        bridge = get_bridge()
        entries: list[dict[str, Any]] = []
        unread: list[str] = []
        if kind == "schlib":
            listing = await bridge.send_command_async(
                "library.get_components", {"library_path": str(lib)}, timeout=120.0
            )
            if not isinstance(listing, dict) or "components" not in listing:
                return listing
            for comp in listing["components"]:
                name = comp.get("name") or ""
                d = await bridge.send_command_async(
                    "library.get_component_details",
                    {"component_name": name, "library_path": str(lib)},
                    timeout=120.0,
                )
                if not isinstance(d, dict) or "pins" not in d:
                    unread.append(name)
                    continue
                desig = d.get("designator")
                entries.append(
                    {
                        "name": name,
                        "description": d.get("description"),
                        "designator": desig.get("text") if isinstance(desig, dict) else desig,
                        "part_count": d.get("part_count_live", d.get("part_count")),
                        "pin_count": d.get("pin_count"),
                        "models": d.get("models") or [],
                        "parameters": d.get("parameters") or {},
                    }
                )
        else:
            listing = await bridge.send_command_async(
                "library.get_footprints", {"library_path": str(lib)}, timeout=120.0
            )
            if not isinstance(listing, dict) or "footprints" not in listing:
                return listing
            for fp in listing["footprints"]:
                name = fp.get("name") or ""
                d = await bridge.send_command_async(
                    "library.get_footprint_pads",
                    {"footprint_name": name, "library_path": str(lib)},
                    timeout=120.0,
                )
                if not isinstance(d, dict) or "pads" not in d:
                    unread.append(name)
                    continue
                pads = d.get("pads") or []
                entries.append(
                    {
                        "name": name,
                        "description": fp.get("description"),
                        "pad_count": len(pads),
                        "pad_names": [str(p.get("name", "")) for p in pads],
                    }
                )
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_library_report(str(lib), kind, entries, unread), encoding="utf-8")
        return {
            "success": True,
            "report": str(out),
            "kind": kind,
            "entries": len(entries),
            "unread": unread,
        }

    @mcp.tool()
    async def lib_clear_source_library(
        library_path: str = "",
        component_names: list[str] | None = None,
        clear_target_file_name: bool = True,
        sync_design_item_id: bool = True,
    ) -> dict[str, Any]:
        """Unpin a SchLib's symbols from their source-library provenance.

        Symbols copied from another library keep pointing at it, and
        placements land in <Not Found>. This clears SourceLibraryName,
        sets TargetFileName to '*' and DesignItemId to LibReference.
        Save with app_save_all.

        Args:
            library_path: absolute .SchLib path; empty = focused library.
            component_names: restrict to these LibReferences; None/empty
                = every component in the library.
            clear_target_file_name: reset TargetFileName to '*'.
            sync_design_item_id: set DesignItemId = LibReference where
                they differ.

        Returns:
            {"library_path": ..., "total": inspected,
             "cleared_source_library": n, "cleared_target_file_name": n,
             "synced_design_item_id": n}.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "library_path": library_path,
            "clear_target_file_name": "true" if clear_target_file_name else "false",
            "sync_design_item_id": "true" if sync_design_item_id else "false",
        }
        if component_names:
            # Comma-separated field; a LibReference containing a comma
            # arrives as two names and a fragment can match a real
            # component whose provenance this tool then rewrites.
            # Refuse rather than strip.
            bad = [n for n in component_names if "," in str(n)]
            if bad:
                return {
                    "ok": False,
                    "reason": f"component names {bad} contain a comma, which "
                    "is the wire-format separator; fragments could "
                    "match other components, so the call is refused",
                }
            params["component_names"] = ",".join(component_names)
        return await bridge.send_command_async(
            "library.clear_source_library",
            params,
        )

    @mcp.tool()
    async def lib_normalize_implementations(
        library_path: str = "",
        rename_map: dict[str, str] | None = None,
        dedupe_only: bool = False,
        source_library: str = "",
        use_component_library: bool | None = None,
    ) -> dict[str, Any]:
        """Clean up every component's models in a SchLib for a self-contained package.

        Per component: clears SourceLibraryName and TargetFileName; keeps
        ONE model per (type, name) in place, with its parameters, pin map
        and datafile link; applies ``rename_map``; and repairs footprints
        with no datafile link. Nothing is rebuilt, so nothing is lost.
        When renaming footprints, run lib_rename_footprint on the PcbLib
        first and pass the same map here.

        Args:
            library_path: optional .SchLib path; defaults to the focused lib.
            rename_map: optional {old_model_name: new_model_name} applied to
                the kept model's name and matching datafile entity.
            dedupe_only: skip renames; only collapse duplicates + clear source.
            source_library: optional; written into every PCBLIB model's
                datafile Location so footprints embed on compile (never
                blanked). Copy it from a known-good model (see
                lib_set_model_source).
            use_component_library: optional; sets the embed-vs-search flag on
                the models whose Location is written.

        Returns:
            {"success": true, "components_touched": N, "duplicates_removed": N,
             "sources_cleared": N, "links_repaired": N, "sources_set": N}.
        """
        pairs = ";".join(f"{k}={v}" for k, v in (rename_map or {}).items())
        params: dict[str, Any] = {
            "library_path": library_path,
            "rename_map": pairs,
            "dedupe_only": "true" if dedupe_only else "false",
            "source_library": source_library,
        }
        if use_component_library is not None:
            params["use_component_library"] = "true" if use_component_library else "false"
        bridge = get_bridge()
        return await bridge.send_command_async("library.normalize_implementations", params)
