# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Schematic components: placing, renaming, relinking and parameters.

Part of the generic tools; see the package docstring.
"""

from __future__ import annotations

from typing import Any

from ...bridge import get_bridge
from ...bridge.payload import payload_safe
from ...units import format_length
from ..library import _mils
from . import (
    MANAGED_PLACEMENT_KEYS,
    PLACEMENT_KEYS,
    _focus_sheet,
    _refuse_manual_sheet_layout,
    _unknown_keys_refusal,
)


def register(mcp):
    """Register these 15 generic tools."""

    @mcp.tool()
    async def sch_mirror_component(
        designator: str,
        mirrored: bool | None = None,
        doc_path: str = "",
    ) -> dict[str, Any]:
        """Mirror a placed schematic component horizontally.

        USE THIS RATHER THAN WRITING `IsMirrored` with obj_modify, which
        sets the flag and leaves the drawing unchanged. This reflects the
        primitives as Altium's own mirror does.

        Args:
            designator: component to mirror, e.g. "U1"
            mirrored: True or False for an absolute state; omit to
                toggle. Asking for the state it already has is a no-op,
                not a second reflection.
            doc_path: sheet to act on. Defaults to the focused schematic.

        Every primitive is reflected about the component's X; a kind it
        cannot reflect stays put and is counted in primitives_skipped.

        Returns:
            Dictionary with designator, mirrored (the resulting state),
            primitives_moved, primitives_skipped, and changed.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"designator": designator}
        if doc_path:
            params["doc_path"] = doc_path
        if mirrored is not None:
            params["mirrored"] = "true" if mirrored else "false"
        return await bridge.send_command_async("generic.mirror_component", params)

    @mcp.tool()
    async def sch_rename_designators(
        project_path: str,
        changes: list[dict[str, str]],
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Rename designators across a whole project, swaps included, refusing
        any collision before the first write.

        Each rename names a part by its current ``designator`` (with
        ``sheet``, a file name or full path, when copies of a sheet share
        it) or by the ``unique_id`` of any of its parts (obj_query
        ``UniqueId``), and gives ``to``. A part is its sub-parts on one
        sheet with one designator and library reference, so a multi-part
        part is renamed whole. A designator still holding ``?`` ties
        nothing together: each such symbol is a part of its own, named by
        its ``unique_id``, and sub-parts given one ``to`` together (one
        sheet and symbol, no part number twice) become one part. Every
        symbol is written by its own UniqueId. Every sheet is loaded and every part read
        first: a name the batch hands out that another part keeps, a part
        named twice, or one not found refuses the whole batch with nothing
        written. The parts then go through unique temporary names before
        their final ones, so R1 to R2 and R2 to R1 works, and the project
        is read back after each step. Nothing is saved (app_save_all).
        To renumber a whole design, proj_annotate stays the tool.

        Args:
            project_path: The .PrjPcb, a full path.
            changes: ``[{"designator": "R1", "to": "R2"}, ...]``, with
                ``sheet`` when needed, or ``unique_id`` in place of
                ``designator``.
            dry_run: Check and plan only.

        Returns:
            ``ok``, ``changes`` (``sheet``, ``from``, ``to``, ``parts``,
            ``unique_ids``, ``part_ids``),
            ``sheets``, ``components``, ``duplicates_left`` (designators
            parts the batch does not touch still share, as on copied sheets
            not annotated yet); when written, ``verified`` and per step
            ``temporary`` and ``final`` with what was read back. A step
            that did not read back as planned stops with ``stage`` and
            ``now`` (each changed part's designators as the project holds
            them), so nothing is left unreported.
        """
        import ntpath
        import os
        import secrets

        if not os.path.isabs(project_path) or not project_path.lower().endswith(
            (".prjpcb", ".prjpcbm")
        ):
            return {"ok": False, "reason": "project_path is the full path of a .PrjPcb"}

        def field(change: Any, key: str) -> str:
            return str(change.get(key) or "").strip() if isinstance(change, dict) else ""

        asked = [
            (field(c, "unique_id"), field(c, "designator"), field(c, "sheet"), field(c, "to"))
            for c in (changes if isinstance(changes, list) else [])
        ]
        if not asked:
            return {"ok": False, "reason": "changes is a list of {designator or unique_id, to}"}
        for n, (uid, des, _sheet, to) in enumerate(asked):
            if not to or bool(uid) == bool(des):
                return {
                    "ok": False,
                    "reason": f"changes[{n}] needs ``to`` and exactly one "
                    "of designator or unique_id",
                }
            if set(des + to) & set("|;~=\r\n"):
                return {
                    "ok": False,
                    "reason": f"changes[{n}] holds | ; ~ = or a line "
                    "break, which the batch format cannot carry",
                }

        bridge = get_bridge()
        loaded = await bridge.send_command_async(
            "project.load_project_sheets", {"project_path": project_path}, timeout=300.0
        )
        total = loaded.get("total_sheets") if isinstance(loaded, dict) else None
        if not isinstance(total, int) or total < 1 or (loaded.get("failed") or []):
            return {"ok": False, "reason": "not every sheet of the project loaded", "load": loaded}

        Key = tuple[str, str, str]

        async def read() -> dict[Key, dict[str, Any]]:
            """(sheet, designator, library reference), folded -> the part."""
            reply = await bridge.send_command_async(
                "generic.query_objects",
                {
                    "scope": "project:" + project_path,
                    "object_type": "eSchComponent",
                    "filter": "",
                    "properties": "UniqueId,Designator,LibReference,CurrentPartID",
                },
                timeout=300.0,
            )
            rows = reply.get("objects") if isinstance(reply, dict) else None
            if not isinstance(rows, list) or reply.get("sheets_processed") != total:
                raise RuntimeError(
                    "the parts of every sheet could not be read: " + str(reply)[:300]
                )
            parts: dict[Key, dict[str, Any]] = {}
            for row in rows:
                doc = str(row.get("_doc") or "")
                name = str(row.get("Designator") or "").strip()
                lib = str(row.get("LibReference") or "")
                uid = str(row.get("UniqueId") or "").upper()
                # A designator that still holds "?" is not annotated: it ties
                # no symbols together, so each such symbol is a part of its
                # own (two "U?" sub-parts may be of two different chips).
                shown = name.upper() + ("#" + uid if "?" in name else "")
                part = parts.setdefault(
                    (doc.upper(), shown, lib.upper()),
                    {"doc": doc, "name": name, "lib": lib, "uids": [], "part_ids": []},
                )
                part["uids"].append(uid)
                part["part_ids"].append(str(row.get("CurrentPartID") or ""))
            return parts

        def key_for(doc: str, name: str, lib: str, uids: list[str]) -> Key:
            return (doc.upper(), name.upper() + ("#" + uids[0] if "?" in name else ""), lib.upper())

        try:
            parts = await read()
        except RuntimeError as exc:
            return {"ok": False, "reason": str(exc)}

        def sheet_of(key: Key) -> str:
            return ntpath.basename(parts[key]["doc"])

        wanted: dict[Key, str] = {}
        for uid, des, sheet, to in asked:
            if uid:
                found = [k for k, p in parts.items() if uid.upper() in p["uids"]]
                label = f"UniqueId {uid}"
            else:
                found = [
                    k
                    for k, p in parts.items()
                    if p["name"].upper() == des.upper()
                    and (not sheet or sheet.upper() in (p["doc"].upper(), sheet_of(k).upper()))
                ]
                label = des + (f" on {sheet}" if sheet else "")
            if len(found) != 1:
                how = "name each by its unique_id" if "?" in des else "add its sheet"
                return {
                    "ok": False,
                    "reason": (f"{label} names {len(found)} parts; " + how)
                    if found
                    else f"no part is {label}",
                    "sheets": sorted(sheet_of(k) for k in found),
                    "unique_ids": sorted(u for k in found for u in parts[k]["uids"]),
                }
            key = found[0]
            ids = parts[key]["part_ids"]
            if len(set(ids)) != len(ids):
                return {
                    "ok": False,
                    "reason": f"{label} is more than one part on "
                    f"{sheet_of(key)} (part {', '.join(ids)}): annotate first",
                }
            if key in wanted:
                return {"ok": False, "reason": f"{label} is renamed twice"}
            wanted[key] = to

        final = {k: wanted.get(k, p["name"]) for k, p in parts.items()}
        owners_after: dict[str, list[Key]] = {}
        for key, name in final.items():
            owners_after.setdefault(name.upper(), []).append(key)

        # A name the batch hands out must end on one part. Duplicates it does
        # not touch (copied sheets not yet annotated) are reported, not refused.
        def one_package(holders: list[Key]) -> bool:
            """Sub-parts that end with one name, at least one of them given
            it by the batch, on one sheet, of one symbol and with no part
            number twice: one chip (a sub-part joining an annotated one
            included)."""
            ids = [i for k in holders for i in parts[k]["part_ids"]]
            return (
                any(k in wanted for k in holders)
                and len({(k[0], k[2]) for k in holders}) == 1
                and len(set(ids)) == len(ids)
            )

        for key, to in wanted.items():
            holders = owners_after[to.upper()]
            if len(holders) > 1 and not one_package(holders):
                return {
                    "ok": False,
                    "reason": f"{to} would name {len(holders)} parts",
                    "designator": to,
                    "on": sorted(f"{parts[k]['name']} on {sheet_of(k)}" for k in holders),
                }
        duplicates = sorted(
            n for n, keys in owners_after.items() if len(keys) > 1 and not one_package(keys)
        )

        changed = [k for k, to in wanted.items() if to != parts[k]["name"]]
        plan = {
            "ok": True,
            "dry_run": dry_run,
            "sheets": total,
            "components": len(parts),
            "duplicates_left": duplicates,
            "changes": [
                {
                    "sheet": sheet_of(k),
                    "from": parts[k]["name"],
                    "to": wanted[k],
                    "parts": len(parts[k]["uids"]),
                    "unique_ids": parts[k]["uids"],
                    "part_ids": parts[k]["part_ids"],
                }
                for k in changed
            ],
        }
        if dry_run or not changed:
            return plan

        taken = set(owners_after) | {p["name"].upper() for p in parts.values()}
        temporary: dict[Key, str] = {}
        for key in changed:
            name = "TMP" + secrets.token_hex(4).upper()
            while name.upper() in taken:
                name = "TMP" + secrets.token_hex(4).upper()
            taken.add(name.upper())
            temporary[key] = name

        async def step(old: dict[Key, str], new: dict[Key, str]) -> dict[str, Any]:
            """Rename each changed part from old to new, then read back.

            Each symbol is written by its own UniqueId on its sheet, so a
            rename reaches exactly the symbols of the part it was asked
            for, never another part that shares its name and symbol."""
            ops = "~~".join(
                f"scope=doc:{parts[k]['doc']};object_type=eSchComponent;"
                f"filter=UniqueId={uid}|Designator={old[k]}|LibReference={parts[k]['lib']};"
                f"set=Designator={new[k]}"
                for k in changed
                for uid in dict.fromkeys(parts[k]["uids"])
            )
            reply: Any = None
            try:
                reply = await bridge.send_command_async(
                    "generic.batch_modify", {"operations": ops}, timeout=300.0
                )
            except Exception as exc:  # noqa: BLE001 - the write may have landed; the read says
                reply = {"error": str(exc)}
            after = await read()
            expected: dict[Key, list[str]] = {}
            for key, p in parts.items():
                want = new[key] if key in new else p["name"]
                expected.setdefault(key_for(p["doc"], want, p["lib"], p["uids"]), []).extend(
                    p["uids"]
                )
            good = len(after) == len(expected) and all(
                k in after and sorted(after[k]["uids"]) == sorted(uids)
                for k, uids in expected.items()
            )
            now: dict[str, list[str]] = {}
            for key, p in parts.items():
                if key in new:
                    label = p["name"] + (f" ({p['uids'][0]})" if "?" in p["name"] else "")
                    now[f"{label} on {sheet_of(key)}"] = sorted(
                        q["name"] for q in after.values() if set(q["uids"]) & set(p["uids"])
                    )
            return {"verified": good, "now": now, "reply": reply}

        original = {k: parts[k]["name"] for k in changed}
        try:
            first = await step(original, temporary)
            if not first["verified"]:
                return {**plan, "ok": False, "stage": "temporary", "temporary": first}
            second = await step(temporary, {k: wanted[k] for k in changed})
        except RuntimeError as exc:
            return {
                **plan,
                "ok": False,
                "stage": "read back",
                "reason": str(exc),
                "temporary_names": {
                    f"{parts[k]['name']} on {sheet_of(k)}": t for k, t in temporary.items()
                },
            }
        out = {
            **plan,
            "ok": second["verified"],
            "verified": second["verified"],
            "temporary": first,
            "final": second,
            "saved": False,
        }
        if not second["verified"]:
            out["stage"] = "final"
        return out

    @mcp.tool()
    async def sch_set_components_parameters(
        stamps: list[dict[str, str]],
        sheet_path: str = "",
    ) -> dict[str, Any]:
        """Bulk-update parameters on placed schematic components, in one
        call and one undo group. The follow-up to the parameter audits.

        Args:
            stamps: One dict per component: ``designator`` plus any
                parameter key/values, e.g. ``{"designator": "R1",
                "Value": "10k", "MPN": "..."}``. A parameter the part
                lacks is created, hidden, at the part. ``Value`` writes
                the part's Comment and also a Value parameter the part
                already has; ``Description`` writes the part's own
                description (as a parameter Altium dropped it on reload).
            sheet_path: Optional SchDoc path; default the focused one.

        Returns:
            ``{updated, failed, total}``; ``failed`` counts stamps that
            could not be applied (designator not found and the like).
            A ``Footprint`` key repoints the part's footprint model;
            ``footprints_applied`` counts the ones that read back the
            new name and ``footprints_not_applied`` lists designators
            whose part has no footprint model or did not take it.
        """
        # Encode the list-of-dicts into the Pascal handler's expected
        # wire format: stamps separated by `~~`, fields within a stamp
        # separated by `;`, key=value pairs.
        if not stamps:
            return {"ok": False, "reason": "stamps list is empty"}
        encoded_stamps = []
        for stamp in stamps:
            if "designator" not in stamp:
                return {"ok": False, "reason": f"stamp missing 'designator': {stamp}"}
            # The designator was interpolated RAW here while every other
            # value was escaped, so the one field guaranteed to come
            # from the caller was the one that could reshape the
            # payload. Both go through the shared sanitiser now; the
            # local copy also collapsed "~~" differently from
            # library.py, so identical input produced different output
            # depending on which tool sent it.
            fields = [f"designator={payload_safe(stamp['designator'])}"]
            for key, val in stamp.items():
                if key == "designator":
                    continue
                fields.append(f"{key}={payload_safe(val)}")
            encoded_stamps.append(";".join(fields))
        params: dict[str, str] = {"stamps": "~~".join(encoded_stamps)}
        if sheet_path:
            params["sheet_path"] = sheet_path
        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.set_sch_components_parameters", params, timeout=60.0
        )

    @mcp.tool()
    async def proj_replace_component(
        designator: str,
        new_lib_ref: str = "",
        new_library: str = "",
        library_path: str = "",
        allow_pin_changes: bool = False,
        design_item_id: str = "",
        vault: str = "",
        lib_identifier_kind: int | None = None,
    ) -> dict[str, Any]:
        """Replace a part on the active sheet with another library part.

        With ``library_path`` (a .SchLib) the symbol itself is swapped: the
        new symbol goes where the old one is, every pin's connection point
        is compared, and only then is the old part removed. The designator
        and UniqueId carry over, so the board keeps its link. A pin that
        would move or disappear refuses the swap with nothing changed
        (``PIN_MISMATCH``), unless ``allow_pin_changes``.

        Given a Design Item ID the part is swapped the same way for that
        Workspace (managed) item, loaded as sch_place_vault_components
        loads one, with its own parameters and revision; ``linked`` says
        it reads back its Workspace link.

        Without ``library_path`` only the library link changes
        (LibReference, DesignItemId, library name); the symbol, pins and
        graphics on the sheet stay the old part's, and the reply says
        ``symbol_replaced: false``.

        Args:
            designator: Component designator to replace (e.g., "U1", "R3")
            new_lib_ref: New library reference / component name
            new_library: New source library name for the relink (optional,
                keeps current if empty)
            library_path: .SchLib holding ``new_lib_ref``; swaps the symbol.
            allow_pin_changes: Swap even when pins move or disappear; the
                wires on those pins are then left unconnected.
            design_item_id: A Workspace item to swap the part for.
            vault: The Workspace name; usually read off managed parts on
                an open sheet. If refused, ask the user, don't invent it.
            lib_identifier_kind: Load kind, default 4 (VaultName).

        Returns:
            ``symbol_replaced``. After a swap: ``pins_kept``,
            ``pins_missing``, ``pins_moved``, ``pins_added``,
            ``parameters_not_on_new_symbol`` (old parameters the new
            symbol lacks, not copied), ``unique_id_kept``, and the new
            part's Design Item ID, ``vault_guid``, ``item_guid``,
            ``revision_guid`` and ``linked``.
        """
        if not new_lib_ref and not design_item_id:
            return {
                "ok": False,
                "reason": "give new_lib_ref, or design_item_id "
                "for a Workspace item; nothing was changed",
            }
        if design_item_id and library_path:
            return {
                "ok": False,
                "reason": "give library_path or design_item_id, not both; nothing was changed",
            }
        bridge = get_bridge()
        params: dict[str, Any] = {"designator": designator}
        if new_lib_ref:
            params["new_lib_ref"] = new_lib_ref
        if new_library:
            params["new_library"] = new_library
        if design_item_id:
            params["design_item_id"] = design_item_id
            params["allow_pin_changes"] = "true" if allow_pin_changes else "false"
            if vault:
                params["vault"] = vault
            if lib_identifier_kind is not None:
                params["lib_identifier_kind"] = str(int(lib_identifier_kind))
        if library_path:
            params["library_path"] = library_path
            params["allow_pin_changes"] = "true" if allow_pin_changes else "false"
        result = await bridge.send_command_async("generic.replace_component", params)
        return result

    @mcp.tool()
    async def sch_relink_components(
        designators: list[str],
        library_path: str = "",
        lib_ref: str = "",
        dblib_table: str = "",
        dblib_key: str = "",
        footprint: str = "",
        footprint_library: str = "",
        sheet_path: str = "",
        all_sheets: bool = False,
        dry_run: bool = False,
        verify: bool = True,
    ) -> dict[str, Any]:
        """Point placed parts at another library, without Altium's dialog.

        The kind follows ``library_path``: a .SchLib or .IntLib links the
        symbol (``lib_ref``) from that file; a .DbLib or .SVNDbLib links
        a database row (``dblib_table`` and ``dblib_key``, the row's key). ``footprint``
        and ``footprint_library`` repoint the current footprint model.
        Only the link changes: the symbol drawn on the sheet stays until
        Altium updates from the library (``app_update_from_libraries``);
        ``proj_replace_component`` swaps the symbol itself.

        Checked FIRST, so nothing changes on a bad target: a SchLib/IntLib
        given by full path must contain ``lib_ref``; the DbLib key must
        pick out one row, with the whole table read (else
        ``DBLIB_KEY_NOT_UNIQUE``), and that row's symbol and footprint
        fill ``lib_ref`` and
        ``footprint`` when they are not given. Every part is read back:
        ``parts`` has each one's link ``before`` and ``after``, and a
        field that did not take is named in ``not_applied``.

        Args:
            designators: the parts to relink, e.g. ["R1", "R2"].
            library_path: target .SchLib, .IntLib, .DbLib or .SVNDbLib
                (full path to verify; a bare file name is written without
                checking).
            lib_ref: the symbol name in that library.
            dblib_table: DbLib table.
            dblib_key: the row's key, which becomes the Design Item ID.
            footprint: footprint name for the current footprint model.
            footprint_library: .PcbLib the footprint model points at.
            sheet_path: open .SchDoc; empty = the focused sheet.
            all_sheets: every open schematic of the focused project.
            dry_run: report what would change, write nothing.
            verify: check the target before writing (default True).
        """
        import os

        names = [d.strip() for d in (designators or []) if str(d).strip()]
        if not names:
            return {"success": False, "error": "MISSING_PARAM", "reason": "designators is required"}
        if any("," in d for d in names):
            return {
                "success": False,
                "error": "BAD_PARAM",
                "reason": "a designator cannot contain a comma",
            }
        from ...library_db import is_dblib_path

        ext = os.path.splitext(library_path)[1].lower()
        kind = {".schlib": "schlib", ".intlib": "intlib"}.get(ext, "")
        if is_dblib_path(library_path):
            # An SVNDbLib links a part the same way: its file is the
            # library, a table and a row key name the part.
            kind = "dblib"
        if library_path and not kind:
            return {
                "success": False,
                "error": "BAD_PARAM",
                "reason": "library_path must be a .SchLib, .IntLib, .DbLib or .SVNDbLib",
            }
        if kind == "dblib" and not (dblib_table and dblib_key):
            return {
                "success": False,
                "error": "MISSING_PARAM",
                "reason": "a .DbLib or .SVNDbLib link needs dblib_table and dblib_key",
            }
        bridge = get_bridge()
        row = None
        if kind == "dblib" and verify and os.path.isabs(library_path):
            from ... import dblib_direct

            row = await dblib_direct.answer(
                dblib_direct.get_record, library_path, dblib_table, dblib_key
            )
            if row is None:
                row = await bridge.send_command_async(
                    "library.get_dblib_record",
                    {"library_path": library_path, "table": dblib_table, "key": dblib_key},
                    timeout=120.0,
                )
            if not (isinstance(row, dict) and row.get("found")):
                return {
                    "success": False,
                    "error": "DBLIB_ROW_NOT_FOUND",
                    "reason": (
                        f"{dblib_key!r} is not a row of "
                        f"{dblib_table!r} in {library_path}; "
                        f"nothing was changed"
                    ),
                    "lookup": row,
                }
            # The part would link to whichever row Altium found first: with
            # the key on several rows, or the table not read to its end,
            # that row is not known.
            rows_found, read_all = row.get("match_count"), row.get("scan_capped") is not True
            if rows_found != 1 or not read_all:
                why = (
                    f"{rows_found} rows have it"
                    if read_all
                    else "the lookup stopped before the end of the table"
                )
                return {
                    "success": False,
                    "error": "DBLIB_KEY_NOT_UNIQUE",
                    "reason": f"{dblib_key!r} in {dblib_table!r}: {why}; nothing was changed",
                    "lookup": row,
                }
            lib_ref = lib_ref or str(row.get("symbol_ref") or "")
            prints = row.get("footprints") or []
            if not footprint and prints:
                footprint = str(prints[0].get("ref") or "")
                footprint_library = footprint_library or str(prints[0].get("library") or "")
        params = {
            "designators": ",".join(names),
            "kind": kind,
            "library": library_path,
            "lib_ref": lib_ref,
            "design_item_id": dblib_key if kind == "dblib" else "",
            "table": dblib_table,
            "footprint": footprint,
            "footprint_library": footprint_library,
            "verify": "true" if verify else "false",
            "dry_run": "true" if dry_run else "false",
        }
        sheets = [sheet_path] if sheet_path else [""]
        if all_sheets:
            docs = await bridge.send_command_async("project.get_documents", {})
            docs = docs.get("documents", docs) if isinstance(docs, dict) else docs
            sheets = [
                d.get("file_path")
                for d in (docs or [])
                if isinstance(d, dict) and str(d.get("document_kind", "")).upper() == "SCH"
            ]
        replies, found = [], set()
        for sheet in sheets:
            try:
                reply = await bridge.send_command_async(
                    "generic.relink_components", {**params, "sheet_path": sheet or ""}
                )
            except Exception as exc:  # the error goes into the result
                if not all_sheets:
                    raise
                reply = {
                    "success": False,
                    "sheet_path": sheet,
                    "error": getattr(exc, "code", type(exc).__name__),
                    "reason": str(exc),
                }
            replies.append(reply)
            for part in (reply or {}).get("parts", []) or []:
                found.add(part.get("designator"))
        out = {
            "success": all(r.get("success") for r in replies) and bool(found),
            "dry_run": dry_run,
            "kind": kind or None,
            "lib_ref": lib_ref or None,
            "footprint": footprint or None,
            "matched": sum(int(r.get("matched", 0)) for r in replies),
            "changed": sum(int(r.get("changed", 0)) for r in replies),
            "failed": sum(int(r.get("failed", 0)) for r in replies),
            "footprint_models_added": sum(int(r.get("footprint_models_added", 0)) for r in replies),
            "not_found": [d for d in names if d not in found],
            "sheets": replies if all_sheets else None,
            "parts": [p for r in replies for p in (r.get("parts") or [])],
        }
        if row is not None:
            out["dblib_row"] = {
                k: row.get(k) for k in ("symbol_ref", "symbol_library", "footprints")
            }
        if not dry_run and out["changed"]:
            out["next_step"] = (
                "the link changed; app_update_from_libraries "
                "brings the sheet's symbol and parameters "
                "in line with it"
            )
        return out

    @mcp.tool()
    async def sch_clear_source_library(
        sheet_path: str = "",
        designators: list[str] | None = None,
        clear_source_library: bool = True,
        sync_design_item_id: bool = True,
    ) -> dict[str, Any]:
        """Unpin placed schematic components from a stale source library.

        After a library is renamed or moved, placed parts still point at it
        (``SourceLibraryName``, ``DesignItemId``) and show ``<Not Found>``.
        This clears the first and sets the second to LibReference, so
        Altium re-matches from the Available Libraries. DesignItemId is a
        property, not a parameter (for one part: ``obj_modify``).

        Args:
            sheet_path: absolute .SchDoc path; empty = the focused
                sheet. For a whole project, call once per sheet (see
                proj_list_documents).
            designators: restrict to these designators (whole-string,
                case-sensitive); None/empty = every component on the
                sheet.
            clear_source_library: clear ``SourceLibraryName``.
            sync_design_item_id: set ``DesignItemId`` = LibReference
                where they differ.

        Returns:
            {"total": inspected, "cleared_source_library": n,
             "synced_design_item_id": n}.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "sheet_path": sheet_path,
            "clear_source_library": "true" if clear_source_library else "false",
            "sync_design_item_id": "true" if sync_design_item_id else "false",
        }
        if designators:
            # The list rides a comma-separated field; a designator
            # containing a comma would arrive as two designators, and a
            # fragment like 'R1' can match a real component. Refuse
            # rather than strip: stripping can produce a different
            # valid designator.
            bad = [d for d in designators if "," in str(d)]
            if bad:
                return {
                    "ok": False,
                    "reason": f"designators {bad} contain a comma, which is "
                    "the wire-format separator; fragments could "
                    "match other components, so the call is refused",
                }
            params["designators"] = ",".join(designators)
        return await bridge.send_command_async("generic.clear_sch_source_library", params)

    @mcp.tool()
    async def sch_increment_designators(
        delta: int,
        prefix: str = "",
    ) -> dict[str, Any]:
        """Offset the trailing number of schematic designators by a delta.

        Adds ``delta`` to the numeric suffix of every component designator
        on the active sheet (delta=100 turns R5 into R105), optionally
        only those with a prefix.

        Args:
            delta: Non-zero integer added to each designator's number.
            prefix: If set (e.g. "R"), only designators with this letter
                prefix are changed.

        Returns:
            Dict with success, modified (count), delta.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"delta": str(delta)}
        if prefix:
            params["prefix"] = prefix
        return await bridge.send_command_async("generic.increment_designators", params)

    @mcp.tool()
    async def sch_toggle_pin_visibility(
        designator: str = "",
        show_name: bool | None = None,
        show_designator: bool | None = None,
    ) -> dict[str, Any]:
        """Show or hide pin name / designator labels on schematic symbols.

        Targets a single component (by ``designator``) or every component
        on the active sheet when ``designator`` is empty. Provide
        ``show_name`` and/or ``show_designator`` to set those flags; omit a
        flag to leave it unchanged.

        Args:
            designator: Component to target, or "" for all components.
            show_name: True/False to set pin-name visibility (optional).
            show_designator: True/False to set pin-designator visibility.

        Returns:
            Dict with success and pins_modified (count).
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if designator:
            params["designator"] = designator
        if show_name is not None:
            params["show_name"] = "true" if show_name else "false"
        if show_designator is not None:
            params["show_designator"] = "true" if show_designator else "false"
        return await bridge.send_command_async("generic.toggle_pin_visibility", params)

    @mcp.tool()
    async def sch_set_component_part_id(
        designator: str,
        part_id: int,
        location_x: float | None = None,
        location_y: float | None = None,
    ) -> dict[str, Any]:
        """Switch the active sub-part on a multi-part schematic component.

        Sets which gate (U1A, U1B, ...) a symbol shows; IDs are 1-based.
        Every gate of a device shares the designator (and unique id), so
        when it names several symbols, pass the location of the one you
        mean: without it the call refuses and lists the candidates with
        their locations and part ids.

        Args:
            designator: Component reference (e.g., "U1").
            part_id: Sub-part index, 1-based (1=A, 2=B, ...). A value
                above PartCount is accepted by Altium and does not take,
                so the result is read back and a mismatch is reported.
            location_x: Symbol X in mils, to choose one of several.
            location_y: Symbol Y in mils, to choose one of several.

        Returns:
            Dict with success, designator, part_id, the location written,
            ``changed`` (always 1, the one symbol written) and
            ``same_designator`` (how many carry it). On ambiguity,
            an AMBIGUOUS_DESIGNATOR error carrying `candidates`.
        """
        bridge = get_bridge()
        params: dict[str, str] = {"designator": designator, "part_id": str(part_id)}
        if location_x is not None:
            params["location_x"] = format_length(location_x)
        if location_y is not None:
            params["location_y"] = format_length(location_y)
        return await bridge.send_command_async(
            "generic.set_component_part_id",
            params,
        )

    @mcp.tool()
    async def sch_set_component_unique_id(
        designator: str,
        unique_id: str,
    ) -> dict[str, Any]:
        """Set UniqueId on every placed symbol with this designator.

        The gates of a multi-part device are one package only when they
        share UniqueId. Every matching symbol is stamped and read back;
        if any kept its old id the call fails and names it.

        Args:
            designator: Component reference as drawn (e.g. "U_COMP2B").
            unique_id: Target UniqueId, usually copied from the A unit.

        Returns:
            Dict with success, designator, unique_id, symbols_written,
            symbols_found, and per-symbol locations with the id each
            reads back.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.set_component_unique_id",
            {"designator": designator, "unique_id": unique_id},
        )

    @mcp.tool()
    async def sch_replicate_component(
        designator: str,
        part_id: int = 0,
        x: int | None = None,
        y: int | None = None,
        new_designator: str = "",
    ) -> dict[str, Any]:
        """Copy a placed schematic part and share the master's UniqueId.

        The gates of a multi-part device are one package only when they
        share UniqueId; the copy keeps the source's (written before it is
        placed, the only way it sticks). Optionally switches the part id
        and moves it.

        Args:
            designator: Source instance to copy (e.g. "U8").
            part_id: 1-based CurrentPartID for the copy. 0 = keep source.
            x, y: Placement in mils. Omit both to leave the replica
                where Replicate dropped it.
            new_designator: Designator for the copy. Empty keeps the
                source designator (required for multi-part packing).

        Returns:
            Dict with success, source/copy UniqueIds, part_id, and
            ``shared`` (true when the copy kept the master's UniqueId).
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"designator": designator}
        if part_id >= 1:
            params["part_id"] = str(part_id)
        if x is not None:
            params["x"] = str(x)
        if y is not None:
            params["y"] = str(y)
        if new_designator:
            params["new_designator"] = new_designator
        return await bridge.send_command_async(
            "generic.replicate_sch_component",
            params,
        )

    @mcp.tool()
    async def sch_add_datafile_link(
        designator: str,
        file_path: str,
        kind: str = "",
    ) -> dict[str, Any]:
        """Attach a datafile link to a component's current implementation.

        E.g. an IBIS or simulation model file.

        Args:
            designator: Component reference (e.g., "U1").
            file_path: Full path to the file being linked.
            kind: Optional implementation-specific type
                (e.g., "SimModel", "IBIS").

        Returns:
            Dict with success, designator, file_path.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "designator": designator,
            "file_path": file_path,
        }
        if kind:
            params["kind"] = kind
        return await bridge.send_command_async("generic.add_datafile_link", params)

    @mcp.tool()
    async def sch_place_components(
        placements: list[dict[str, Any]],
        document_path: str | None = None,
        allow_manual_layout: bool = False,
        tidy: bool = True,
    ) -> dict[str, Any]:
        """Place MANY schematic components from libraries in ONE call.

        NOT THE WAY TO DRAW A SCHEMATIC: four or more parts onto a sheet
        with two or fewer is refused. sch_draw_template draws a whole
        block from a template. Use this to add parts to an existing sheet.
        Parts land on the ACTIVE sheet unless ``document_path`` is given;
        a sheet just created is not focused, so always pass it.

        Args:
            placements: [{lib_reference (required), x, y (mils),
                library_path (empty: an open library), designator,
                rotation (0/90/180/270), footprint, part_id}]. With
                ``footprint`` naming one of the symbol's PCB models (any
                case), that model becomes current; ``part_id`` picks which
                part of a multi-part symbol goes down.
            document_path: .SchDoc to focus and place onto.
            allow_manual_layout: True places your own coordinates onto an
                empty sheet anyway; say why.
            tidy: Make each placed part match the sheet: its library
                link (a loaded part says "*", and Altium then will not
                change its Design Item ID), the parameters its models
                bring hidden, and the sheet's designator font. Listed
                per part in ``tidied``.

        Returns:
            Dict with placed, failed, total counts and footprints_chosen;
            footprint_issues lists a part whose symbol has no model of
            that name (with the models it has) or whose choice did not
            take. Such a part is placed on its library's model.
        """
        refusal = _unknown_keys_refusal(
            placements, PLACEMENT_KEYS, "place parts from a library path that never arrived"
        )
        if refusal is not None:
            return refusal

        op_strs: list[str] = []
        for p in placements:
            lib_ref = str(p.get("lib_reference", "")).strip()
            if not lib_ref:
                continue
            fields = [
                f"library_path={payload_safe(p.get('library_path', ''))}",
                f"lib_reference={payload_safe(lib_ref)}",
                f"x={_mils(p.get('x', 0))}",
                f"y={_mils(p.get('y', 0))}",
                f"rotation={int(p.get('rotation', 0))}",
            ]
            if p.get("designator"):
                fields.append(f"designator={p['designator']}")
            if p.get("footprint"):
                fields.append(f"footprint={payload_safe(p['footprint'])}")
            part_no = p.get("part_id")
            if part_no is not None:
                fields.append("part_id=" + str(int(part_no)))
            op_strs.append(";".join(fields))

        if not op_strs:
            return {"error": "No valid placements", "placed": 0}

        bridge = get_bridge()
        refusal = await _refuse_manual_sheet_layout(
            bridge, len(op_strs), document_path, allow_manual_layout
        )
        if refusal is None:
            refusal = await _focus_sheet(bridge, document_path)
        if refusal is not None:
            return refusal
        batch = {"placements": "~~".join(op_strs), "tidy": str(bool(tidy)).lower()}
        return await bridge.send_command_async("generic.place_sch_components_from_library", batch)

    @mcp.tool()
    async def sch_place_vault_components(
        placements: list[dict[str, Any]],
        vault: str = "",
        document_path: str | None = None,
        lib_identifier_kind: int | None = None,
        allow_manual_layout: bool = False,
    ) -> dict[str, Any]:
        """Place MANY managed (Workspace) components in ONE call.

        ``sch_place_components`` for Workspace parts, placed by Design
        Item ID and kept linked. The same hand-drawing rule applies (four
        or more parts onto a near-empty sheet is refused). Part numbers
        are not looked up; ``lib_get_vault_component`` checks an ID.

        Args:
            placements: dicts with "design_item_id" (required), ``x``,
                ``y`` (mils), optional ``designator``, ``rotation`` and
                ``part_id`` (which part of a multi-part component goes
                down; default 1, set before the part reaches the sheet).
            vault: The Workspace name; usually read off managed parts on
                an open sheet. If refused, ask the user, don't invent it.
            document_path: The .SchDoc to focus and place onto.
            lib_identifier_kind: Load kind, default 4 (VaultName).
            allow_manual_layout: Place onto a near-empty sheet anyway.

        Returns:
            ``placed``, ``linked`` (read back a VaultGUID and ItemGUID),
            ``failed``, ``total``, ``vault``, lib_identifier_kind,
            ``loader_callable``, ``note``, ``items`` (``part_id`` as read
            back; ``reason`` PLACED_WITHOUT_LINK, PART_REFUSED (on the
            sheet as another part), NOT_FOUND_IN_VAULT or LOAD_RAISED).
        """
        refusal = _unknown_keys_refusal(
            placements,
            MANAGED_PLACEMENT_KEYS,
            "place parts without what those keys were meant to say",
        )
        if refusal is not None:
            return refusal
        op_strs: list[str] = []
        for p in placements:
            item_id = str(p.get("design_item_id", "")).strip()
            if not item_id:
                continue
            fields = [
                f"design_item_id={payload_safe(item_id)}",
                f"x={_mils(p.get('x', 0))}",
                f"y={_mils(p.get('y', 0))}",
                f"rotation={int(p.get('rotation', 0))}",
            ]
            if p.get("designator"):
                fields.append(f"designator={payload_safe(p['designator'])}")
            if p.get("part_id") not in (None, ""):
                try:
                    fields.append(f"part_id={int(p['part_id'])}")
                except (TypeError, ValueError):
                    return {
                        "error": "BAD_PART_ID",
                        "reason": f"part_id {p['part_id']!r} is not a whole number; "
                        "nothing was placed",
                        "placed": 0,
                    }
            op_strs.append(";".join(fields))
        if not op_strs:
            return {"error": "No valid placements", "placed": 0}

        bridge = get_bridge()
        refusal = await _refuse_manual_sheet_layout(
            bridge, len(op_strs), document_path, allow_manual_layout
        )
        if refusal is None:
            refusal = await _focus_sheet(bridge, document_path)
        if refusal is not None:
            return refusal
        params: dict[str, Any] = {"placements": "~~".join(op_strs)}
        if vault:
            params["vault"] = vault
        if lib_identifier_kind is not None:
            params["lib_identifier_kind"] = int(lib_identifier_kind)
        return await bridge.send_command_async("generic.place_sch_vault_components", params)

    @mcp.tool()
    async def sim_attach_primitives(
        attachments: list[dict[str, str]],
    ) -> dict[str, Any]:
        """Attach SPICE primitives to MANY components in ONE call.

        For the ``needs_primitive`` list from `sim_get_readiness`, all in
        one call.

        Args:
            attachments: List of attach dicts, each with:
                - designator (str, required)
                - primitive  (str, required), R/L/C/V/I/D/Q/M/X
                - value      (str, optional), "10k", "100n",
                  "DC 5", "SIN(0 1 1k)", etc.
                - spice_model (str, optional), model name for
                  semi/sub-circuit parts
                - sim_kind   (str, optional), "General" /
                  "Subcircuit" / "Model"

        Returns:
            Dict with attached, failed, total counts.
        """
        op_strs: list[str] = []
        for a in attachments:
            desig = str(a.get("designator", "")).strip()
            prim = str(a.get("primitive", "")).strip().upper()
            if not desig or not prim:
                continue
            fields = [f"designator={desig}", f"primitive={prim}"]
            if a.get("value"):
                fields.append(f"value={a['value']}")
            if a.get("spice_model"):
                fields.append(f"spice_model={a['spice_model']}")
            if a.get("sim_kind"):
                fields.append(f"sim_kind={a['sim_kind']}")
            op_strs.append(";".join(fields))

        if not op_strs:
            return {"error": "No valid attachments", "attached": 0}

        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.attach_spice_primitives",
            {"attachments": "~~".join(op_strs)},
        )
