# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Library sources: searching, databases, vaults, installs, imports and supplier links.

Part of the library tools; see the package docstring.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, Optional

from ... import dblib_direct
from ...bridge import get_bridge
from ...config import get_config
from ...libimport import extract_cse_zip, inspect_cse_zip
from ...library_db import dblib_path_refusal, is_dblib_path, redact_reply
from ..datasheet_hints import tag_response
from . import (
    _DBLIB_TIMEOUT,
    _SUPPLIER_LINK_FIELDS,
    _extracted_sources,
    _file_locked,
    _mils,
    _safe_filename,
    _search_coverage,
    _search_dblibs,
    _search_dblibs_direct,
    _search_named_dblib,
)


def register(mcp):
    """Register these 23 library tools."""

    @mcp.tool()
    async def lib_extract_intlib(
        intlib_path: str,
    ) -> dict[str, Any]:
        """Extract .SchLib + .PcbLib sources from an .IntLib.

        Writes the sources into a folder beside the IntLib named after it,
        without opening the IntLib (no "Open Integrated Library" prompt).
        Pass the reported paths as ``library_path`` to the other library
        tools.

        Args:
            intlib_path: Absolute path to the .IntLib file.

        Returns:
            Dict with ``intlib_path``, ``extract_dir``, ``sch_lib_path``,
            ``sch_lib_found``, ``pcb_lib_path``, ``pcb_lib_found``, and
            ``sch_libs`` / ``pcb_libs`` listing every source extracted
            (their names come from inside the IntLib). A ``_found`` flag
            of False means that source did not appear.
        """
        if not intlib_path:
            return {"ok": False, "reason":
                    "intlib_path is required: absolute path to the .IntLib"}
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.extract_intlib",
            {"intlib_path": intlib_path},
            timeout=60.0,
        )
        if isinstance(result, dict):
            return _extracted_sources(result)
        return result or {}

    # =========================================================================
    # Library Search and Information
    # =========================================================================

    @mcp.tool()
    async def lib_get_components(
        library_path: Optional[str] = None,
        with_parameters: bool = False,
        with_designator: bool = False,
        exact_part_counts: bool = False,
    ) -> dict[str, Any]:
        """List the components in a library: name, alias_name, part_count,
        description, fast. ``part_count`` here can read one high; use
        lib_get_component_details when it matters.

        Args:
            library_path: Library path (default: the active library).
            with_parameters: Add each component's parameters (slow on
                large libraries; for one symbol use
                lib_get_component_details).
            with_designator: Add each default designator ("U?"); also
                loads every symbol, so slow on large libraries.
            exact_part_counts: Count each symbol's parts in the open
                library (opening it if needed) instead of the file
                reader's count, which can be one high. Rows then carry
                ``part_count_checked``.

        Returns:
            ``count`` and ``components`` [{index, name, alias_name,
            part_count, description, parameters?, designator?}]. Pass
            ``index`` as component_index to the details, delete and
            rename tools when a name has characters you cannot type.
            The list is the SAVED file. When the library is open, two more
            keys compare it with the symbols in memory:
            ``unsaved_symbols`` (in the open library, not yet in the file,
            for example renamed or new) and
            ``saved_names_not_in_open_library`` (in the file, gone from the
            open library). Name a symbol as the open library has it.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if library_path:
            params["library_path"] = library_path
        if with_parameters:
            params["with_parameters"] = "true"
        if with_designator:
            params["with_designator"] = "true"
        if exact_part_counts:
            params["exact_part_counts"] = "true"
        result = await bridge.send_command_async("library.get_components", params)
        if isinstance(result, dict):
            return tag_response(
                result, components=result, context="lib_get_components"
            )
        return result or {}

    @mcp.tool()
    async def lib_search(
        query: str,
        search_type: str = "all",
        library_path: Optional[str] = None,
        limit: int = 100,
        include_dblibs: bool = True,
    ) -> dict[str, Any]:
        """Search open SchLib documents and installed database libraries.

        Searched: every .SchLib open (in a project or standalone) and every
        installed DbLib, case-insensitive substring. NOT searched: IntLibs,
        query/SVN libraries, workspace components, closed SchLibs, so 0
        hits is not "no such part"; ``not_searched`` and ``coverage_note``
        say what was skipped. It reads files ON DISK: a symbol created and
        not yet saved is not found (use lib_get_component_details).
        DbLib rows match on every column (MPN, value) and are marked
        ``source: "dblib"``; lib_dblib_search narrows to a table.

        DATASHEET DISCIPLINE: fetch a part's datasheet before recommending
        it; do not go on symbol metadata alone.

        Args:
            query: Substring to match.
            search_type: "all" (name, alias, description; default),
                "name", "description", or "parameters" (slow).
            library_path: Restrict to one .SchLib or .DbLib.
            limit: Cap on matches, SchLib and DbLib together (default 100).
            include_dblibs: Also search installed DbLibs (default True;
                slower on large databases).

        Returns:
            ``query``, ``search_type``, ``count``, ``limit``,
            ``truncated``, ``results`` [{name, alias_name, description,
            library_path, part_count, source}; DbLib rows add table,
            key_field, symbol_ref, symbol_library, footprints,
            matched_field], ``_datasheet_guidance``,
            ``libraries_searched``, ``not_searched`` [{library_path,
            library_type, reason}], ``dblib_searches``, ``coverage_note``.
        """
        bridge = get_bridge()
        if library_path and is_dblib_path(library_path):
            result = await _search_named_dblib(
                bridge, library_path, query, search_type, limit)
            if result.get("success") is False:
                return result
            synthetic = {"components": result.get("results") or []}
            return tag_response(
                result, components=synthetic, context="lib_search"
            )
        params: dict[str, Any] = {
            "query": query,
            "search_type": search_type,
            "limit": str(limit),
        }
        if library_path:
            params["library_path"] = library_path
        result = await bridge.send_command_async("library.search", params)
        if isinstance(result, list):
            result = {"results": result}
        if isinstance(result, dict) and "error" not in result:
            for row in result.get("results") or []:
                if isinstance(row, dict):
                    row.setdefault("source", "schlib")
            result.update(await _search_coverage(bridge, library_path))
            if not library_path:
                await _search_dblibs(bridge, result, query, limit, include_dblibs)
        if isinstance(result, dict):
            synthetic = {"components": (
                result.get("results") or result.get("components") or []
            )}
            return tag_response(
                result, components=synthetic, context="lib_search"
            )
        return result

    # =========================================================================
    # Database libraries (DbLib)
    # =========================================================================

    @mcp.tool()
    async def lib_dblib_info(
        library_path: str,
        with_fields: bool = True,
    ) -> dict[str, Any]:
        """What a database library (.DbLib) declares, and how it connects.

        Call it first on an unfamiliar DbLib: per table it names the key
        column and the symbol and footprint columns that
        ``lib_dblib_get_record`` and ``sch_place_dblib_component`` take.
        The password is never returned (``redacted``, ``has_password``).
        ``key_field_source`` says how the key was found; ``first_column``
        is a guess. Altium answers for the library; the file is not
        opened. A library that is not installed is installed for the read
        and uninstalled after it.

        Args:
            library_path: Full path of the .DbLib (or .SVNDbLib);
                lib_get_installed_libraries lists installed ones.
            with_fields: Connect read-only to list each table's columns
                (default True). False asks Altium only.

        Returns:
            {"library_path", "connection": {"provider", "kind" (access /
            excel / sql_server / odbc / oracle / other), "data_source",
            "has_password", "redacted", "read_only"}, "left_quote",
            "right_quote", "search_path", "table_count", "tables": [{"name",
            "enabled", "schema", "key_field", "key_field_source",
            "key_field_found", "symbol_ref_field", "symbol_library_field",
            "description_field", "footprint_fields": [{"ref_field",
            "library_field"}], "fields" (null when not read), "field_count",
            "error", "settings"}], "fields_included",
            "connected" (null when no connection was attempted)}.
        """
        refusal = dblib_path_refusal(library_path)
        if refusal:
            return refusal
        bridge = get_bridge()
        params: dict[str, Any] = {"library_path": library_path}
        if not with_fields:
            params["with_fields"] = "false"
        result = await bridge.send_command_async(
            "library.get_dblib_info", params, timeout=_DBLIB_TIMEOUT)
        return redact_reply(result)

    @mcp.tool()
    async def lib_dblib_search(
        query: str,
        library_path: Optional[str] = None,
        table: Optional[str] = None,
        fields: Optional[list[str]] = None,
        limit: int = 50,
        max_rows: int = 20000,
    ) -> dict[str, Any]:
        """Search database libraries (.DbLib) for components, read-only.

        Case-insensitive substring match over every row of every enabled
        table (lib_search folds these in already; this narrows to a table
        or columns). The query never reaches the database as SQL: rows
        are read and matched inside Altium, bounded by ``max_rows``
        (``scan_capped`` says the bound was hit).

        Args:
            query: Text to find (case-insensitive substring).
            library_path: One .DbLib to search. Omitted, every installed
                database library is searched.
            table: One table the DbLib declares (as lib_dblib_info names
                it). Omitted, every enabled table.
            fields: Column names to match. Omitted, every column. A name
                a table lacks is reported under ``unknown_fields``.
            limit: Cap on returned rows (1 to 1000, default 50).
            max_rows: Cap on rows read in total (default 20000).

        Returns:
            "query", "count", "limit", "truncated", "rows_scanned",
            "scan_capped", "libraries" (per library: searched, an error
            code, tables searched and failed, unknown_fields), and
            "results" (library_path, table, key, key_field, symbol_ref,
            symbol_library, footprints, description, matched_field,
            matched_value). No connection string is ever returned.
        """
        if not isinstance(query, str) or not query.strip():
            return {"success": False, "error": "query is required"}
        if library_path:
            refusal = dblib_path_refusal(library_path)
            if refusal:
                return refusal
        if not 1 <= int(limit) <= 1000:
            return {"success": False, "error": "limit must be between 1 and 1000"}
        if int(max_rows) < 1:
            return {"success": False, "error": "max_rows must be at least 1"}
        names = [str(f).strip() for f in (fields or [])]
        if any(not n or "|" in n for n in names):
            return {"success": False,
                    "error": ("each entry in fields must be a non-empty column "
                              "name without '|', which separates them on the "
                              "way to Altium")}
        params: dict[str, Any] = {
            "query": query,
            "limit": str(int(limit)),
            "max_rows": str(int(max_rows)),
        }
        if library_path:
            params["library_path"] = library_path
        if table:
            params["table"] = table
        if names:
            params["fields"] = "|".join(names)
        bridge = get_bridge()
        direct = await _search_dblibs_direct(
            bridge, query, library_path, table, tuple(names), int(limit),
            int(max_rows))
        if direct is not None:
            return redact_reply(direct)
        result = await bridge.send_command_async(
            "library.query_dblib", params, timeout=_DBLIB_TIMEOUT)
        return redact_reply(result)

    @mcp.tool()
    async def lib_dblib_get_record(
        library_path: str,
        table: str,
        key: str,
        key_field: Optional[str] = None,
    ) -> dict[str, Any]:
        """Every column of one row of a database library table.

        The row is found by its key, the value in the table's key column
        (``key`` in a ``lib_dblib_search`` result; the column is
        ``key_field`` in ``lib_dblib_info``). The key is passed to the
        database as a parameter, never as SQL text. ``lookup`` says how
        the row was found: ``parameter`` when the database matched it,
        ``scan`` when the parameterised query could not run and the
        table was read and compared instead.

        Args:
            library_path: Full path of the .DbLib file.
            table: A table the DbLib declares.
            key: The row's key value.
            key_field: Optional column to match instead of the DbLib's
                own key column; it must be a column of the table.

        Returns:
            {"library_path", "table", "key", "key_field",
            "key_field_source", "lookup", "found", "match_count",
            "rows_scanned", "scan_capped", "symbol_ref", "symbol_library",
            "footprints": [{"ref", "library"}], "description",
            "fields": {column: value}}. ``found`` False is an answer, not
            an error: the key is not in that table. ``match_count`` above
            1 means the key is not unique and the first row is shown.
        """
        refusal = dblib_path_refusal(library_path)
        if refusal:
            return refusal
        if not isinstance(table, str) or not table.strip():
            return {"success": False, "error": "table is required"}
        if not isinstance(key, str) or not key.strip():
            return {"success": False, "error": "key is required"}
        params: dict[str, Any] = {
            "library_path": library_path, "table": table, "key": key,
        }
        if key_field:
            params["key_field"] = key_field
        direct = await dblib_direct.answer(dblib_direct.get_record, library_path,
                                           table, key, key_field or "")
        if direct is not None:
            return redact_reply(direct)
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.get_dblib_record", params, timeout=_DBLIB_TIMEOUT)
        return redact_reply(result)

    @mcp.tool()
    async def sch_place_dblib_component(
        library_path: str,
        table: str,
        key: str,
        x: float,
        y: float,
        rotation: int = 0,
        designator: Optional[str] = None,
        sheet_path: Optional[str] = None,
        part_id: Optional[int] = None,
    ) -> dict[str, Any]:
        """Place one database library (DbLib) part on a schematic sheet.

        Altium builds the part from the row (symbol, footprints,
        parameters and database link) and drops it at (x, y), with no
        cursor or click. The DbLib must be installed (lib_install_library)
        or in the project, or the call is refused. ``database_linked``
        says whether the placed part kept its link. For a whole sheet use
        sch_draw_template instead.

        Args:
            library_path: Full path of the .DbLib file.
            table: A table the DbLib declares.
            key: The row's key value (``key`` in a lib_dblib_search
                result).
            x, y: Location in mils.
            rotation: 0, 90, 180 or 270.
            designator: Optional designator to stamp on the part.
            sheet_path: Optional .SchDoc path; default the active sheet.
            part_id: Which part of a multi-part component to place, from
                1 (A); part 1 when left out.

        Returns:
            "placed", "library_path", "table", "key", "lib_reference",
            "database_table", "database_linked", "x", "y", "rotation",
            "part_id" (read back), "part_count", "part_id_applied",
            "designator"; "reason" PART_REFUSED when the part did not take.
        """
        refusal = dblib_path_refusal(library_path)
        if refusal:
            return refusal
        if not isinstance(table, str) or not table.strip():
            return {"success": False, "error": "table is required"}
        if not isinstance(key, str) or not key.strip():
            return {"success": False, "error": "key is required"}
        if int(rotation) not in (0, 90, 180, 270):
            return {"success": False, "error": "rotation must be 0, 90, 180 or 270"}
        if part_id is not None and int(part_id) < 1:
            return {"success": False, "error": "part_id must be 1 or more"}
        params: dict[str, Any] = {
            "library_path": library_path, "table": table, "key": key,
            "x": _mils(x), "y": _mils(y), "rotation": str(int(rotation)),
        }
        if designator:
            params["designator"] = designator
        if sheet_path:
            params["sheet_path"] = sheet_path
        if part_id is not None:
            params["part_id"] = str(int(part_id))
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.place_dblib_component", params, timeout=_DBLIB_TIMEOUT)
        return redact_reply(result)

    @mcp.tool()
    async def sch_place_dblib_rows(
        rows: list[dict[str, Any]],
        library_path: str = "",
        table: str = "",
        sheet_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Place many database library (DbLib) rows on one sheet in ONE call.

        Every row goes down as sch_place_dblib_component places one: the
        symbol, footprints, parameters and database link from the row, no
        cursor, then read back. Each library and table is checked once. A
        row Altium cannot build is reported with its reason and the rest
        are still placed.

        Args:
            rows: ``{"key", "x", "y"}`` each, optionally ``rotation`` (0,
                90, 180, 270), ``designator``, ``part_id`` (from 1, default 1), and
                ``table`` or ``library_path`` where it is not the call's.
            library_path: The .DbLib of rows that name none.
            table: The table of rows that name none.
            sheet_path: The .SchDoc; defaults to the active sheet.

        Returns:
            ``sheet``, ``placed``, ``refused`` and ``rows``: per row its
            ``row`` number and what sch_place_dblib_component reads back,
            or ``placed`` false with the ``reason``.
        """
        fields = ("key", "x", "y", "rotation", "designator", "part_id", "table",
                  "library_path")

        def op_for(n: int, row: Any) -> tuple[str, str]:
            """The row as a batch op and its library; ValueError says why not."""
            if not isinstance(row, dict):
                raise ValueError(f"rows[{n}] is not an object")
            extra = sorted(set(row) - set(fields))
            if extra:
                raise ValueError(f"rows[{n}] has {', '.join(extra)}; the fields are "
                                 + ", ".join(fields))
            text = {k: str(row.get(k) or "").strip() for k in
                    ("key", "designator", "table", "library_path")}
            text["table"] = text["table"] or table.strip()
            text["library_path"] = text["library_path"] or library_path
            if not text["key"] or not text["table"]:
                raise ValueError(f"rows[{n}] needs a key and a table (its own or the call's)")
            for k, v in text.items():
                if ";" in v or "~~" in v:
                    raise ValueError(f"rows[{n}].{k} holds ';' or '~~', which the batch "
                                     "format cannot carry")
            try:
                at = (float(row.get("x", 0)), float(row.get("y", 0)))
                turn, part = int(row.get("rotation", 0)), int(row.get("part_id") or 0)
            except (TypeError, ValueError):
                raise ValueError(f"rows[{n}]: x, y, rotation and part_id are numbers") from None
            if turn not in (0, 90, 180, 270) or part < 0:
                raise ValueError(f"rows[{n}]: rotation is 0, 90, 180 or 270 and part_id "
                                 "counts from 1")
            parts = [f"key={text['key']}", f"table={text['table']}",
                     f"library_path={text['library_path']}",
                     f"x={_mils(at[0])}", f"y={_mils(at[1])}", f"rotation={turn}"]
            parts += [f"part_id={part}"] if part else []
            parts += [f"designator={text['designator']}"] if text["designator"] else []
            return ";".join(parts), text["library_path"]

        if not isinstance(rows, list) or not rows:
            return {"success": False, "error": "rows is a list of {key, x, y}"}
        try:
            built = [op_for(n, row) for n, row in enumerate(rows)]
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        for lib in sorted({lib for _, lib in built}):
            refusal = dblib_path_refusal(lib)
            if refusal:
                return refusal
        params: dict[str, Any] = {"rows": "~~".join(op for op, _ in built)}
        if sheet_path:
            params["sheet_path"] = sheet_path
        reply = await get_bridge().send_command_async(
            "library.place_dblib_rows", params,
            timeout=_DBLIB_TIMEOUT + 30.0 * len(built))
        return redact_reply(reply)

    @mcp.tool()
    async def lib_get_component_details(
        component_name: str = "",
        library_path: Optional[str] = None,
        component_index: Optional[int] = None,
    ) -> dict[str, Any]:
        """Everything about one library symbol in one call: metadata, pins,
        parameters, models, and the style (font_id, color, is_hidden, x,
        y, orientation, justification) of its designator, comment and
        parameters. obj_get_font_spec expands a font_id. Naming
        library_path opens (focuses) that library; nothing is saved.

        DATASHEET DISCIPLINE: pins, parameters and MPN here are hints;
        fetch the datasheet and cite it before stating a pin or rating.

        Args:
            component_name: LibRef in the .SchLib.
            library_path: .SchLib path (default: the focused library).
            component_index: ``index`` from lib_get_components, for a name
                with characters you cannot reproduce. Give exactly one of
                name or index.

        Returns:
            name, library_path, description, alias_name, part_count (the
            file reader's), part_count_live (the open symbol's),
            parts_with_pins (highest part that has pins) and a
            part_count_note when they disagree, pin_count;
            ``designator`` and ``comment`` (text plus style);
            ``pins`` [{designator, name, electrical_type, x, y,
            orientation, hidden, label_hidden}]; ``parameters`` (name ->
            value); ``parameter_styles``; ``models`` [{model_name,
            model_type, is_current, datafile_links}];
            ``_datasheet_guidance``.
        """
        if not component_name and component_index is None:
            return {"ok": False, "reason":
                    "provide component_name or component_index to pick "
                    "the part"}
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if component_name:
            params["component_name"] = component_name
        if component_index is not None:
            params["component_index"] = component_index
        if library_path:
            params["library_path"] = library_path
        result = await bridge.send_command_async(
            "library.get_component_details", params,
        )
        if isinstance(result, dict):
            mfr = ""
            mpn = ""
            params = result.get("parameters") or {}
            if isinstance(params, dict):
                mfr = str(
                    params.get("Manufacturer")
                    or params.get("manufacturer")
                    or ""
                ).strip()
                mpn = str(
                    params.get("ManufacturerPartNumber")
                    or params.get("Manufacturer Part Number")
                    or params.get("Partnumber")
                    or params.get("PartNumber")
                    or params.get("Comment")
                    or ""
                ).strip()
            if not mpn:
                mpn = str(result.get("name") or component_name or "").strip()
            explicit = (
                [{"manufacturer": mfr, "part_number": mpn, "designators": ""}]
                if mpn
                else []
            )
            return tag_response(
                result,
                explicit_parts=explicit,
                context="lib_get_component_details",
            )
        return result

    @mcp.tool()
    async def lib_get_installed_libraries(
        with_counts: bool = True,
    ) -> dict[str, Any]:
        """List the libraries installed in the Altium environment.

        Reads the environment's own list (IntLib, SchLib, PcbLib,
        database and query libraries), open or not; `lib_search` sees
        only open SchLibs. Installed means switched on; the available
        total comes beside it, so a library present but switched off
        shows as a gap between the two numbers.

        Args:
            with_counts: True (default) also reports how many components
                each library holds. That opens every library to count
                them, so pass False for a fast listing; the count then
                comes back as -1, meaning not asked rather than empty.

        Returns:
            {"libraries": [{"library_path", "file_name", "library_type",
            "library_type_ordinal", "component_count"}], "installed_count",
            "available_count", "counts_included"}. ``library_type`` is one
            of integrated / source / datafile / database / none / query /
            design_items, or unknown; it reads "unknown" with an ordinal of
            -1 when a library is installed but missing from the available
            list, which is a real state and not an error.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if not with_counts:
            params["with_counts"] = "false"
        result = await bridge.send_command_async(
            "library.get_installed_libraries", params
        )
        # Altium's component count is not a database library's row count:
        # MEASURED on AD26, a DbLib of five rows read 0 while its connection
        # was unreadable and 1 once it worked. Reported as unknown, with
        # where the real answer is, rather than as a number.
        if isinstance(result, dict) and with_counts:
            for lib in result.get("libraries") or []:
                if isinstance(lib, dict) and lib.get("library_type") in ("database", "query"):
                    lib["component_count"] = None
                    lib["count_note"] = ("Altium's count does not reflect a database "
                                         "library's rows; lib_dblib_info and "
                                         "lib_dblib_search read the database.")
        return result

    @mcp.tool()
    async def lib_install_library(library_path: str) -> dict[str, Any]:
        """Register a library with the environment's Available Libraries.

        An .IntLib / .SchLib / .PcbLib, so its parts resolve by name. A
        .PvLib goes into the PCB editor's pad/via libraries instead.

        Args:
            library_path: absolute path to the library file.

        Returns:
            {"installed": bool, "library_path": "..."}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.install_library", {"library_path": library_path}
        )

    @mcp.tool()
    async def lib_get_vault_name() -> dict[str, Any]:
        """The Workspace name the managed tools would use, read off the design.

        Altium writes the Workspace name onto every managed part it
        places. This reads it from the active sheet, then from the other
        sheets that are already open; it never opens one. A part addressed
        by kind 4 (VaultName) is preferred; ``other_kind`` says when only
        another kind was found.

        Returns:
            ``found``, ``vault``, ``other_kind`` and ``seen``, every
            ``kind:name`` met, separated by ``|``.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("library.get_vault_name", {})

    @mcp.tool()
    async def lib_find_vault_components(name: str) -> dict[str, Any]:
        """Find the Design Item ID of a managed part by its exact name.

        Looks through the managed (Workspace) parts already placed on the
        sheets Altium has open, and matches ``name`` exactly, case
        ignored, against each part's comment, library reference and
        Design Item ID. Every match comes back, one per Design Item ID,
        with the lifecycle state the library manager reports, so two
        parts sharing a name are both shown rather than the first one
        being picked.

        It does not search the whole Workspace: a part not yet used in
        the design has to be looked up in Altium's Components panel.

        Args:
            name: The comment, library reference or Design Item ID.

        Returns:
            ``name``, ``count``, ``sheets_searched`` and ``matches``, each
            with design_item_id, comment, lib_reference, vault,
            lib_identifier_kind, revision_guid, lifecycle_state and sheet.
        """
        if not str(name or "").strip():
            return {"success": False, "error": "name is required"}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.find_vault_components", {"name": str(name).strip()})

    @mcp.tool()
    async def lib_get_vault_component(
        design_item_id: str,
        vault: str = "",
        lib_identifier_kind: Optional[int] = None,
    ) -> dict[str, Any]:
        """Check one managed (Workspace) component can be placed, without placing it.

        Loads the item the way ``sch_place_vault_components`` would, reads
        its identity, and throws it away again; nothing reaches a sheet.
        The kind asked for is tried first, then the others. The library
        manager's lookups (library path, lifecycle state, revisions,
        placement parameters) are reported alongside. Give the Design
        Item ID, not a part number.

        Args:
            design_item_id: The component's Design Item ID.
            vault: The Workspace name. Usually left out; see
                ``lib_get_vault_name``.
            lib_identifier_kind: Altium's TLibIdentifierKind, tried first:
                0 Any, 1 NameNoType, 2 NameWithType, 3 FullPath, 4 VaultName
                (the default). A managed part Altium placed shows the kind
                and identifier that work, through ``obj_query`` on
                ``eSchComponent``.

        Returns:
            ``placeable``, ``loader_callable``, lib_identifier_kind (the
            kind that loaded, -1 if none), ``load_probe`` (``kind:result``
            for each try), the loaded ``loaded_design_item_id``,
            ``vault_guid``, ``item_guid`` and ``revision_guid``, then
            ``library_path``, ``display_path``, ``lifecycle_state``,
            ``has_revisions``, ``revisions``, ``placement_parameters``,
            ``note`` and ``diag`` (library manager calls that raised).
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"design_item_id": design_item_id}
        if vault:
            params["vault"] = vault
        if lib_identifier_kind is not None:
            params["lib_identifier_kind"] = int(lib_identifier_kind)
        return await bridge.send_command_async(
            "library.get_vault_component", params)

    @mcp.tool()
    async def lib_uninstall_library(library_path: str) -> dict[str, Any]:
        """Unregister a library from the environment's Available Libraries.

        A .PvLib is removed from the PCB editor's installed pad/via
        libraries instead.

        Args:
            library_path: absolute path to the library file.

        Returns:
            ``uninstalled`` (checked against the installed list),
            ``still_installed``, ``closed_document`` (an .IntLib open as a
            document was closed), ``library_path`` and ``file_locked``
            (True: Altium still holds the file, so it cannot be deleted
            or rebuilt in place until Altium restarts).
        """
        bridge = get_bridge()
        reply = await bridge.send_command_async(
            "library.uninstall_library", {"library_path": library_path}
        )
        locked = _file_locked(library_path)
        if isinstance(reply, dict) and locked is not None:
            reply["file_locked"] = locked
            if locked:
                reply["reason"] = (
                    "the library is uninstalled but Altium still holds the "
                    "file open; no script call releases it. Build to another "
                    "file name, or restart Altium to free it.")
        return reply

    def _supplier_links(reply: dict[str, Any]) -> list[dict[str, str]]:
        links: dict[int, dict[str, str]] = {}
        for p in reply.get("parameters") or []:
            links.setdefault(int(p["link"]), {})[p["field"]] = p["value"]
        return [{"link": n, **links[n]} for n in sorted(links)]

    @mcp.tool()
    async def lib_set_supplier_links(
        component_name: str,
        links: list[dict[str, str]],
        library_path: str = "",
    ) -> dict[str, Any]:
        """Replace a library symbol's manufacturer and supplier links.

        A file-based library keeps them as numbered parameters, the names
        Altium's Supplier Links writes: "Manufacturer 1",
        "Manufacturer Part Number 1", "Supplier 1", "Supplier Part
        Number 1", then 2 and on. Every existing one is removed and the
        given links are written from 1, so the list is the whole set; an
        empty list clears them. Other parameters are left alone. The
        edit is in memory until app_save_all.

        Args:
            component_name: The symbol in the .SchLib.
            links: ``{"manufacturer", "mpn", "supplier",
                "supplier_part_number"}`` each, any of them; a link with
                none is refused.
            library_path: The .SchLib. Defaults to the focused library.

        Returns:
            ``removed`` and ``written`` (parameters), ``parameters`` read
            back, and ``links`` grouped by number.
        """
        if not component_name.strip():
            return {"ok": False, "reason": "component_name is required"}
        items = []
        for i, link in enumerate(links or [], 1):
            if not isinstance(link, dict):
                return {"ok": False, "reason": f"link {i} is not a dict"}
            unknown = set(link) - set(_SUPPLIER_LINK_FIELDS)
            if unknown:
                return {"ok": False, "reason": f"link {i}: unknown keys "
                        f"{sorted(unknown)}; the keys are "
                        + ", ".join(_SUPPLIER_LINK_FIELDS)}
            values = [str(link.get(k) or "").strip() for k in _SUPPLIER_LINK_FIELDS]
            if not any(values):
                return {"ok": False, "reason": f"link {i} is empty"}
            if any("^^" in v or "~~" in v for v in values):
                return {"ok": False, "reason": f"link {i}: a value holds '^^' or '~~'"}
            items.append("^^".join(values))
        params: dict[str, Any] = {"component_name": component_name.strip(),
                                  "links": "~~".join(items)}
        if library_path.strip():
            params["library_path"] = library_path.strip()
        reply = await get_bridge().send_command_async(
            "library.set_supplier_links", params, timeout=120.0)
        if isinstance(reply, dict) and "parameters" in reply:
            reply["links"] = _supplier_links(reply)
        return reply

    @mcp.tool()
    async def lib_get_supplier_links(
        component_name: str,
        library_path: str = "",
    ) -> dict[str, Any]:
        """A library symbol's manufacturer and supplier links.

        Read from the numbered parameters a file-based library keeps them
        in ("Manufacturer 1", "Manufacturer Part Number 1", "Supplier 1",
        "Supplier Part Number 1", ...). Changes nothing.

        Args:
            component_name: The symbol in the .SchLib.
            library_path: The .SchLib. Defaults to the focused library.

        Returns:
            ``links`` [{link, manufacturer, mpn, supplier,
            supplier_part_number}] (the fields it has) and the
            ``parameters`` they came from.
        """
        if not component_name.strip():
            return {"ok": False, "reason": "component_name is required"}
        params: dict[str, Any] = {"component_name": component_name.strip()}
        if library_path.strip():
            params["library_path"] = library_path.strip()
        reply = await get_bridge().send_command_async(
            "library.get_supplier_links", params, timeout=120.0)
        if isinstance(reply, dict) and "parameters" in reply:
            reply["links"] = _supplier_links(reply)
        return reply

    @mcp.tool()
    async def lib_build_integrated_library(
        package_path: str,
        source_libraries: list[str],
        install: bool = False,
    ) -> dict[str, Any]:
        """Package libraries into a LibPkg and compile it to an IntLib.

        Through Altium, end to end: the .LibPkg is created when it does
        not exist, each source library (.SchLib, .PcbLib, ...) is added to
        it, and the package is compiled. The IntLib Altium writes to
        "Project Outputs for <package>" is then looked for, and
        ``built`` is true only when a NEW file is there, so a compile
        that produced nothing is not reported as done. ``install`` adds
        the IntLib to the installed libraries.

        Args:
            package_path: the .LibPkg to create or update (full path).
            source_libraries: full paths of the libraries to package.
            install: install the compiled IntLib.
        """
        import time as _time

        if Path(package_path).suffix.lower() != ".libpkg":
            return {"success": False, "error": "BAD_PARAM",
                    "reason": "package_path must be a .LibPkg"}
        sources = [str(s) for s in (source_libraries or []) if str(s).strip()]
        missing = [s for s in sources if not os.path.isfile(s)]
        if not sources or missing:
            return {"success": False, "error": "MISSING_SOURCES",
                    "reason": ("no source libraries given" if not sources
                               else "not found: " + ", ".join(missing))}
        bridge = get_bridge()
        steps: dict[str, Any] = {}
        created = not os.path.isfile(package_path)
        if created:
            os.makedirs(os.path.dirname(package_path) or ".", exist_ok=True)
            steps["create"] = await bridge.send_command_async(
                "project.create", {"project_path": package_path})
        else:
            steps["open"] = await bridge.send_command_async(
                "project.open", {"project_path": package_path})
        added = []
        for src in sources:
            reply = await bridge.send_command_async(
                "project.add_document",
                {"document_path": src, "project_path": package_path})
            added.append({"library": src,
                          "ok": bool(isinstance(reply, dict)
                                     and reply.get("success", True))})
        out_dir = Path(package_path).parent / \
            f"Project Outputs for {Path(package_path).stem}"
        intlib = out_dir / f"{Path(package_path).stem}.IntLib"
        before = intlib.stat().st_mtime if intlib.is_file() else None
        started = _time.time()
        steps["compile"] = await bridge.send_command_async(
            "project.compile", {"project_path": package_path}, timeout=300.0)
        after = intlib.stat().st_mtime if intlib.is_file() else None
        built = after is not None and (before is None or after > before)
        out: dict[str, Any] = {
            "success": built, "built": built, "created": created,
            "package_path": package_path, "added": added,
            "intlib": str(intlib) if intlib.is_file() else None,
            "intlib_bytes": intlib.stat().st_size if intlib.is_file() else None,
            "compile_seconds": round(_time.time() - started, 1)}
        if not built:
            out["reason"] = (f"no new IntLib at {intlib} after the compile; "
                             f"read Altium's Messages panel for the errors")
        elif install:
            out["install"] = await bridge.send_command_async(
                "library.install_library", {"library_path": str(intlib)})
        return out

    @mcp.tool()
    async def lib_easyeda_search(query: str, limit: int = 20) -> dict[str, Any]:
        """Search LCSC / EasyEDA for parts by MPN or description.

        EXPECT THIS TO FAIL: the service's search routes do not answer.
        Search LCSC in a browser and import by id instead
        (lib_easyeda_import(lcsc_id="C1234", ...)). EASYEDA_API_BASE
        overrides the endpoint.

        Args:
            query: MPN, keyword, or description fragment.
            limit: max candidates (default 20).

        Returns:
            {"ok": true, "count": N, "results": [{lcsc_id, mpn,
             manufacturer, package, description}]}.
        """
        from eda_agent.libimport.easyeda.fetch import (
            EasyEdaFetchError,
            search_components,
        )
        try:
            rows = await asyncio.to_thread(search_components, query, limit)
        except EasyEdaFetchError as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True, "count": len(rows), "results": rows}

    @mcp.tool()
    async def lib_kicad_import(
        symbol_path: str = "",
        footprint_path: str = "",
        symbol_name: str = "",
        target: str = "altium",
        schlib_path: str = "",
        pcblib_path: str = "",
        include_body_art: bool = True,
        unit: int = 0,
        model_3d_path: str = "",
    ) -> dict[str, Any]:
        """Convert a KiCad .kicad_sym / .kicad_mod into an Altium plan.

        target="altium" returns an ORDERED PLAN of this server's library
        tools, like lib_easyeda_import; nothing is written until you run
        the steps. target="inspect" only parses. A multi-unit symbol
        becomes one Altium multi-part symbol; hidden pins stay hidden;
        derived symbols take their parent's geometry. Audit a converted
        footprint with ``lib_audit_footprint_vs_datasheet`` before
        trusting it.

        Args:
            symbol_path, footprint_path: the KiCad files; give either or
                both.
            symbol_name: one symbol of a multi-symbol library; default
                the first.
            target: "altium" (default) or "inspect".
            schlib_path, pcblib_path: destination libraries, required
                for target="altium".
            include_body_art: also draw the symbol body; False gives
                pins only.
            unit: convert only this sub-part (0 = all).
            model_3d_path: a resolved 3D model file to link (for example
                from part_fetch).

        Returns:
            ``{"ok": ..., "component": {...}, "warnings": [...]}`` plus
            "steps"/"summary" for target="altium".
        """
        from ...libimport.easyeda.altium import build_altium_plan
        from ...libimport.kicad.reader import read_kicad_files

        if not symbol_path and not footprint_path:
            return {"ok": False,
                    "reason": "give symbol_path, footprint_path, or both"}

        for label, path in (("symbol_path", symbol_path),
                            ("footprint_path", footprint_path)):
            if path and not Path(path).is_file():
                return {"ok": False, "reason": f"{label} not found: {path}"}

        try:
            comp = read_kicad_files(
                symbol_path or None, footprint_path or None,
                symbol_name or None,
                unit=(int(unit) if int(unit or 0) > 0 else None))
        except (TypeError, ValueError, OSError) as exc:
            return {"ok": False, "reason": f"cannot read KiCad files: {exc}"}

        # A 3D body is only linked from a path the caller resolved, since
        # lib_link_3d_model loads the file: a guess would either fail at
        # execution or attach the wrong shape. part_fetch returns one in
        # model_3d_path when the installed KiCad ships it.
        if model_3d_path and comp.footprint is not None:
            if not Path(model_3d_path).is_file():
                return {"ok": False,
                        "reason": f"model_3d_path not found: "
                                  f"{model_3d_path}"}
            comp.footprint.model_3d_path = model_3d_path

        base: dict[str, Any] = {
            "ok": True,
            "component": comp.to_dict(),
            "warnings": list(comp.warnings),
        }

        mode = (target or "altium").strip().lower()
        if mode == "inspect":
            return base

        if mode != "altium":
            return {"ok": False,
                    "reason": f"unknown target {target!r}; use altium or "
                              f"inspect"}

        if not schlib_path or not pcblib_path:
            return {"ok": False,
                    "reason": "schlib_path and pcblib_path are required "
                              "for target=altium"}

        plan = build_altium_plan(
            comp, schlib_path, pcblib_path,
            include_body_art=include_body_art)
        if not plan["steps"]:
            return {"ok": False,
                    "reason": "the KiCad files carried no usable geometry",
                    "component": base["component"],
                    "warnings": plan["warnings"]}
        base["steps"] = plan["steps"]
        base["summary"] = plan["summary"]
        base["warnings"] = plan["warnings"]
        return base

    @mcp.tool()
    async def lib_easyeda_import(
        lcsc_id: str = "",
        payload_path: str = "",
        target: str = "altium",
        schlib_path: str = "",
        pcblib_path: str = "",
        output_dir: str = "",
        symbol_name: str = "",
        footprint_name: str = "",
        include_body_art: bool = True,
        fetch_3d: bool = True,
    ) -> dict[str, Any]:
        """Convert an EasyEDA / LCSC part to KiCad files or an Altium plan
        (own converter, from EasyEDA's published format).

        Args:
            lcsc_id: fetch online, e.g. "C7420".
            payload_path: or read a saved component JSON (offline).
            target: "inspect" parses only (use first on an unfamiliar
                part); "kicad" writes ``.kicad_sym`` and ``.kicad_mod``
                into ``output_dir``; "altium" returns an ordered plan of
                this server's lib_* tools that recreates the part in
                ``schlib_path`` / ``pcblib_path``. Nothing is written to
                Altium; review the plan, then run the steps
                (tool_invoke).
            schlib_path, pcblib_path: required for target="altium".
            output_dir: required for target="kicad".
            symbol_name, footprint_name: override the part's own names.
            include_body_art: also draw the symbol body; False gives
                pins only.
            fetch_3d: kicad only; fetch the 3D model as a ``.wrl`` the
                footprint references (Altium needs STEP, not VRML).

        An imported footprint is a vendor drawing, not ground truth:
        audit it with ``lib_audit_footprint_vs_datasheet``. Polygon pads
        and slotted holes are reported in ``warnings``.

        Returns:
            {"ok": ..., "component": {...}, "warnings": [...]} plus
            "files" (kicad) or "steps"/"summary" (altium).
        """
        import json as _json

        from eda_agent.libimport.easyeda import (
            build_altium_plan,
            footprint_to_kicad_mod,
            parse_component,
            symbol_to_kicad_sym,
        )
        from eda_agent.libimport.easyeda.fetch import (
            EasyEdaFetchError,
            fetch_component_json,
        )

        if not lcsc_id and not payload_path:
            return {"ok": False,
                    "reason": "give lcsc_id (online) or payload_path (offline)"}
        try:
            if payload_path:
                payload = _json.loads(
                    Path(payload_path).read_text(encoding="utf-8"))
            else:
                payload = await asyncio.to_thread(
                    fetch_component_json, lcsc_id)
        except EasyEdaFetchError as exc:
            return {"ok": False, "reason": str(exc)}
        except (OSError, ValueError) as exc:
            return {"ok": False, "reason": f"cannot read payload: {exc}"}

        comp = parse_component(payload)
        base = {"ok": True, "component": comp.to_dict(),
                "warnings": comp.warnings}

        mode = (target or "altium").strip().lower()
        if mode == "inspect":
            return base

        if mode == "kicad":
            if not output_dir:
                return {"ok": False, "reason": "output_dir is required "
                                               "for target=kicad"}
            out = Path(output_dir)
            try:
                out.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return {"ok": False, "reason": f"cannot create "
                                               f"{output_dir}: {exc}"}
            stem = _safe_filename(
                symbol_name or comp.mpn or comp.lcsc_id or "easyeda_part",
                "easyeda_part")
            files: dict[str, str] = {}
            if comp.symbol is not None:
                p = out / f"{stem}.kicad_sym"
                p.write_text(symbol_to_kicad_sym(comp), encoding="utf-8")
                files["symbol"] = str(p)
            if comp.footprint is not None:
                model_ref = None
                if fetch_3d and comp.footprint.model_3d_uuid:
                    # EasyEDA serves an OBJ-family payload with the
                    # material library inlined; model3d converts it to
                    # the VRML KiCad renders natively.
                    try:
                        from eda_agent.libimport.easyeda.fetch import (
                            fetch_3d_model,
                        )
                        from eda_agent.libimport.easyeda.model3d import (
                            obj_to_wrl,
                            parse_easyeda_obj,
                        )
                        raw3d = fetch_3d_model(
                            comp.footprint.model_3d_uuid)
                        mdl = parse_easyeda_obj(
                            raw3d.decode("utf-8", "replace"))
                        wrl_name = _safe_filename(
                            comp.footprint.model_3d_name or stem, stem
                        ) + ".wrl"
                        wp = out / wrl_name
                        wp.write_text(obj_to_wrl(
                            mdl, name=comp.footprint.name), encoding="utf-8")
                        files["model_3d"] = str(wp)
                        model_ref = f"${{KIPRJMOD}}/{wrl_name}"
                        comp.warnings.extend(mdl.warnings)
                    except (EasyEdaFetchError, ValueError, OSError) as exc:
                        # A missing 3D model must not lose the symbol and
                        # footprint that already converted cleanly.
                        comp.warnings.append(
                            f"3D model could not be converted: {exc}")
                fp_stem = _safe_filename(
                    footprint_name or comp.footprint.name, stem)
                p = out / f"{fp_stem}.kicad_mod"
                p.write_text(footprint_to_kicad_mod(
                    comp, model_path=model_ref), encoding="utf-8")
                files["footprint"] = str(p)
            if not files:
                return {"ok": False, "reason": "payload had no geometry",
                        "warnings": comp.warnings}
            base["files"] = files
            return base

        if mode == "altium":
            if not schlib_path or not pcblib_path:
                return {"ok": False,
                        "reason": "schlib_path and pcblib_path are required "
                                  "for target=altium"}
            plan = build_altium_plan(
                comp, schlib_path, pcblib_path,
                symbol_name=symbol_name or None,
                footprint_name=footprint_name or None,
                include_body_art=include_body_art,
            )
            if not plan["steps"]:
                # An empty plan with ok=True reads as success, and the
                # caller then executes nothing and believes the part was
                # imported. The kicad branch already refuses this; keep
                # both targets honest about a payload with no geometry.
                return {"ok": False,
                        "reason": "payload had no symbol or footprint "
                                  "geometry, so there is nothing to build",
                        "component": base.get("component"),
                        "warnings": plan["warnings"]}
            base["steps"] = plan["steps"]
            base["summary"] = plan["summary"]
            # build_altium_plan already appends a warning for any text
            # the bridge will flatten, so both importers get it and
            # neither can drift.
            base["warnings"] = plan["warnings"]
            return base

        return {"ok": False,
                "reason": f"unknown target {target!r}; "
                          f"use kicad, altium, or inspect"}

    @mcp.tool()
    async def lib_inspect_cse_zip(zip_path: str) -> dict[str, Any]:
        """Identify the library members of a Component Search Engine zip.

        Reads a SamacSys / Component Search Engine zip WITHOUT extracting:
        which member is the .SchLib, the .PcbLib and the STEP model, the
        MPN, and any member attempting path traversal (``suspicious``).
        Then stage the files with ``lib_extract_cse_zip``. Offline.

        Args:
            zip_path: Absolute path to the downloaded zip.

        Returns:
            ``{"ok": True, "mpn", "schlib", "pcblib", "step", "extras",
            "suspicious"}`` (member names; None when absent) or
            ``{"ok": False, "reason": "..."}`` when the file is missing,
            not a zip, or contains no .SchLib/.PcbLib.
        """
        return inspect_cse_zip(zip_path)

    @mcp.tool()
    async def lib_extract_cse_zip(
        zip_path: str,
        dest_dir: str = "",
    ) -> dict[str, Any]:
        """Extract a Component Search Engine zip and build its install plan.

        Writes the .SchLib, .PcbLib and STEP into ``dest_dir`` and returns
        an ordered ``install_plan`` of ``lib_install_library`` /
        ``lib_link_footprint`` / ``lib_link_3d_model`` calls; run them in
        order. A member with an absolute path, drive letter or ``..``
        rejects the WHOLE archive before anything is written.

        Args:
            zip_path: Absolute path to the downloaded zip.
            dest_dir: Where to stage the files. Default:
                ``<workspace>/cse_imports/<zip stem>``.

        Returns:
            ``{"ok": True, "mpn", "files": [abs paths], "extracted":
            {"schlib"/"pcblib"/"step": abs path or None}, "install_plan":
            [{"tool", "params"}]}`` or ``{"ok": False, "reason": "..."}``.
        """
        dest = (
            Path(dest_dir)
            if dest_dir
            else get_config().workspace_dir / "cse_imports"
            / Path(zip_path).stem
        )
        return extract_cse_zip(zip_path, dest)
