# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""EasyEDA library: symbols, footprints, devices and searches.

Part of the easyeda tools; see the package docstring.
"""

from __future__ import annotations

import json
from typing import Any

from . import (
    _DRAWABLE_PASSIVES,
    _FOOTPRINT_LAYER_TO_EASYEDA,
    _FOOTPRINT_SHAPE_TO_EASYEDA,
    _NUMBER_KEYS,
    _PIN_TYPE_FROM_DISCIPLINE,
    _READBACK_TOL_MILS,
    _call,
    _easyeda_pad_rows,
    _save_export,
    _sch,
    _schematic_scope,
    _search_params,
)


def register(mcp):
    """Register these 48 easyeda tools; return them by name."""

    @mcp.tool()
    async def easyeda_get_pads() -> dict[str, Any]:
        """Pads on the current PCB."""
        return _call("pcb.pads")

    @mcp.tool()
    async def easyeda_link_3d_model(
        uuid: str = "", library_uuid: str = "",
        model_uuid: str = "", model_library_uuid: str = "",
        footprint_uuid: str = "", symbol_uuid: str = "",
    ) -> dict[str, Any]:
        """Bind a 3D model, footprint or symbol to a device.

        The EasyEDA counterpart to ``lib_link_3d_model`` on the Altium
        side. ``lib_Device.modify`` takes an ``association`` object
        carrying ``model3D``, ``footprint`` and ``symbol``, each as a
        uuid plus the library holding it, and that is how a 3D model
        reaches a part here.

        Recorded previously as a gap on the assumption the extension API
        might not expose it. It does, and ``LIB_3DModel`` carries a full
        create, get, search, modify, copy and delete surface besides.
        Find a model with ``easyeda_search_3d_models``.

        ONLY WHAT YOU NAME IS SENT. The footprint and model slots are
        explicitly nullable in the API, so passing a blank one would
        UNBIND that part while reporting success. Omitted arguments are
        left out of the call entirely rather than sent empty.

        Args:
            uuid: the device to bind to.
            library_uuid: the library holding the device. Also the
                default library for any binding whose own library is
                not given.
            model_uuid: the 3D model to attach.
            model_library_uuid: its library, if it differs.
            footprint_uuid: rebind the footprint, in the device's
                library unless another is implied.
            symbol_uuid: rebind the symbol, likewise.

        Returns:
            Dict with ``linked`` and ``bound``, the slots written.
        """
        if not str(uuid).strip():
            return {"ok": False, "reason": "uuid is required"}
        if not str(library_uuid).strip():
            return {"ok": False, "reason": (
                "library_uuid is required: lib_Device.modify takes the "
                "device's library as its second argument")}

        params: dict[str, Any] = {"uuid": uuid, "library_uuid": library_uuid}
        if str(model_uuid).strip():
            params["model_3d"] = {
                "uuid": model_uuid,
                "library_uuid": (str(model_library_uuid).strip()
                                 or library_uuid),
            }
        if str(footprint_uuid).strip():
            params["footprint"] = {"uuid": footprint_uuid}
        if str(symbol_uuid).strip():
            params["symbol"] = {"uuid": symbol_uuid}
        if len(params) == 2:
            return {"ok": False, "reason": (
                "give model_uuid, footprint_uuid or symbol_uuid. An empty "
                "association would report success while binding nothing")}
        return _call("lib.link_device_parts", params, timeout=60.0)

    @mcp.tool()
    async def easyeda_search_3d_models(
        query: str = "", library_uuid: str = "", page: int = 1,
        items_of_page: int = 0,
    ) -> dict[str, Any]:
        """Search the editor's 3D model library.

        A footprint without a model leaves a hole in the assembled view,
        which is where mechanical clashes are actually spotted.

        TEN PER PAGE, AND THERE ARE MORE PAGES. Ten is the editor's
        default page size, not a ceiling: the documented signature
        carries ``itemsOfPage`` and ``page``, which this backend never
        used to pass. ``more_likely`` in the reply means a full page
        came back, and ``next_page`` says which page to ask for.

        Args:
            query: Substring matched by the editor's own search. Empty
                returns the editor's default first page rather than
                nothing.
            library_uuid: Restrict to one library. Read the reachable
                uuids from ``easyeda_list_libraries``.

        Returns:
            Dict with ``models``, ``result_count``, ``page``,
            ``capped`` and ``library_uuid``.
        """
        return _call("lib.search_3d_models",
                     _search_params(query, library_uuid, page,
                                    items_of_page))

    @mcp.tool()
    async def easyeda_get_schematic_pins() -> dict[str, Any]:
        """Every schematic pin, with its part and the net it sits on.

        Built from the NETLIST, and that is a measured decision rather
        than a preference.

        sch_PrimitivePin.getAll() returns only pins placed loose on a
        sheet, which is a symbol-editor thing: a live schematic with 89
        components reported zero. The per-component route the board
        side uses does not work here either. Measured:
        sch_PrimitiveComponent.getAllPinsByPrimitiveId,
        .getComponentDetail, .get and sch_PrimitivePin.getAllPrimitiveId
        ALL failed on a live schematic, the last of those taking no
        argument at all, so it is not a question of passing the wrong
        id. Only getAll() works on that class.

        The netlist has what those cannot give: each entry carries
        ``pins`` as pin number to net name, alongside the props that
        hold the designator. That is the whole of what a connectivity
        review needs.

        A pin on no net is reported with an empty net rather than
        dropped, because an unconnected pin is the finding.
        """
        reply = _call("sch.netlist", timeout=60.0)
        if not reply.get("ok"):
            return reply

        raw = reply.get("netlist")
        if isinstance(raw, str):
            # The editor hands this back as a JSON STRING, not an
            # object. Anything treating it as a dict sees nothing.
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError) as exc:
                return {"ok": False, "reason": (
                    f"the netlist did not parse as JSON: {exc}")}
        if not isinstance(raw, dict) or not raw:
            # No netlist means this is not a schematic. A SYMBOL
            # document holds its pins directly, and that is the read
            # for it, so the parity audit can compare a symbol's pins
            # against a footprint's pads.
            loose = _call("sch.pins", timeout=60.0)
            if not loose.get("ok"):
                return loose
            rows = [p for p in (loose.get("pins") or [])
                    if isinstance(p, dict)]
            return {
                "ok": True,
                "verified_live": loose.get("verified_live"),
                "source": "sch.pins",
                "pins": rows,
                "pin_count": len(rows),
                "note": ("read from the open document's own pins, which "
                         "is what a symbol carries; a schematic's part "
                         "pins come from the netlist instead"),
            }

        pins: list[dict[str, Any]] = []
        without_designator = 0
        for unique_id, entry in raw.items():
            if not isinstance(entry, dict):
                continue
            props = entry.get("props") if isinstance(entry.get("props"),
                                                     dict) else {}
            designator = str(props.get("Designator") or "").strip()
            if not designator:
                without_designator += 1
            table = entry.get("pins")
            if not isinstance(table, dict):
                continue
            for number, net in table.items():
                pins.append({
                    "designator": designator or "(unnamed)",
                    "pin": str(number),
                    "net": str(net or ""),
                    "unique_id": str(unique_id),
                })

        pins.sort(key=lambda row: (row["designator"], row["pin"]))
        unconnected = [p for p in pins if not p["net"]]
        result = {
            "ok": True,
            "verified_live": reply.get("verified_live"),
            "source": "netlist",
            "pins": pins,
            "pin_count": len(pins),
            "parts_in_netlist": len(raw),
            "unconnected_count": len(unconnected),
            "unconnected": unconnected,
        }
        result.update(_schematic_scope())
        if without_designator:
            result["parts_without_a_designator"] = without_designator
        return result

    @mcp.tool()
    async def easyeda_list_libraries() -> dict[str, Any]:
        """Libraries available in the editor: system, personal, project.

        THE ENUMERATION IS EMPTY. ``getAllLibrariesList`` returns no
        entries even against an editor holding a populated system
        library, so ``libraries`` being empty says nothing about what is
        installed. ``enumeration_empty`` flags that, rather than letting
        an empty list read as an empty workspace.

        What does work is ``known_library_uuids``, which carries the
        four uuids the named getters answer with. Those are what a
        search scopes to.

        Returns:
            Dict with ``libraries``, ``enumeration_empty`` and
            ``known_library_uuids`` (system, personal, project,
            favorite).
        """
        return _call("lib.list_libraries")

    @mcp.tool()
    async def easyeda_search_devices(
        query: str = "", library_uuid: str = "", page: int = 1,
        items_of_page: int = 0,
    ) -> dict[str, Any]:
        """Search the editor's device libraries.

        A device is symbol plus footprint plus metadata, which is what
        you place. Searching symbols alone finds drawings that may have
        no land pattern behind them.

        TEN RESULTS, ALWAYS. See ``easyeda_search_footprints``.

        Args:
            query: Substring matched by the editor's own search. Empty
                returns the editor's default first page rather than
                nothing.
            library_uuid: Restrict to one library. Read the reachable
                uuids from ``easyeda_list_libraries``.

        Returns:
            Dict with ``devices``, ``result_count``, ``page``,
            ``capped`` and ``library_uuid``.
        """
        return _call("lib.search_devices",
                     _search_params(query, library_uuid, page,
                                    items_of_page))

    @mcp.tool()
    async def easyeda_get_devices_by_lcsc(lcsc_ids: str = "") -> dict[str, Any]:
        """Look devices up by LCSC part number.

        The one lookup that starts from a number on a BOM rather than
        from a name someone chose.

        NOT ENOUGH TO PLACE A PART. Measured against a live library:
        each entry carries ``uuid``, ``symbolUuid`` and
        ``footprintUuid`` and NO ``libraryUuid``, while placing needs
        the library and device pair. So this identifies a part and
        cannot position one; search by MPN when the next step is
        placement.

        A part the library does not hold is named in ``missing`` rather
        than left as a gap in a shorter list. Asking for three and
        receiving two tells a caller nothing about which BOM line
        failed, and quietly resolving a BOM one part short is how a
        board gets built without it.

        Args:
            lcsc_ids: comma-separated LCSC ids, for example "C25804,C1525".
        """
        ids = [i.strip() for i in str(lcsc_ids).split(",") if i.strip()]
        if not ids:
            return {"ok": False, "reason": (
                "lcsc_ids is required, comma separated, for example "
                "'C25804,C1525'")}
        reply = _call("lib.devices_by_lcsc", {"lcsc_ids": ids})
        if not reply.get("ok"):
            return reply

        devices = reply.get("devices")
        found = len(devices) if isinstance(devices, list) else 0
        reply["requested"] = ids
        reply["requested_count"] = len(ids)
        reply["found_count"] = found
        if found < len(ids):
            # The editor answers with devices and no echo of the id that
            # produced each, so which specific id failed can only be
            # narrowed when exactly one is missing.
            reply["missing_count"] = len(ids) - found
            reply["missing"] = (
                [i for i in ids] if found == 0 else None)
            reply["partial_warning"] = (
                f"{len(ids)} ids requested and {found} devices returned. "
                f"The editor does not say which id produced which device, "
                f"so look each one up on its own to find the gap")
        if isinstance(devices, list) and devices and not any(
                d.get("libraryUuid") for d in devices
                if isinstance(d, dict)):
            reply["placement_note"] = (
                "these entries carry no libraryUuid, so they cannot be "
                "passed to easyeda_place_schematic_component. Search by "
                "MPN to get the library and device pair placement needs")
        return reply

    @mcp.tool()
    async def easyeda_search_symbols(
        query: str, library_uuid: str = "", page: int = 1,
        items_of_page: int = 0,
    ) -> dict[str, Any]:
        """Search the editor's symbol libraries.

        THE ONLY SEARCH THAT NEEDS A QUERY. The device, footprint and 3D
        model searches answer an empty one with a default page.
        ``lib_Symbol.search`` does not answer it at all: measured twice,
        the editor accepted the call and never returned. So the query is
        required here, and refusing it early is what keeps a blank
        search from hanging the connection.

        TEN RESULTS, ALWAYS. See ``easyeda_search_footprints``.

        Args:
            query: What to search for. Required.
            library_uuid: Restrict to one library. Read the reachable
                uuids from ``easyeda_list_libraries``.

        Returns:
            Dict with ``symbols``, ``result_count``, ``page``,
            ``capped`` and ``library_uuid``.
        """
        if not str(query).strip():
            return {"ok": False, "reason": (
                "query is required: lib_Symbol.search does not answer an "
                "empty query, and the call hangs rather than being "
                "refused")}
        return _call("lib.search_symbols",
                     _search_params(query, library_uuid, page,
                                    items_of_page))

    @mcp.tool()
    async def easyeda_search_footprints(
        query: str = "", library_uuid: str = "", page: int = 1,
        items_of_page: int = 0,
    ) -> dict[str, Any]:
        """Search the editor's footprint libraries.

        TEN PER PAGE, AND THERE ARE MORE PAGES. Ten is the default page
        size, not a ceiling. The earlier note that no page argument
        exists came from a numeric SECOND argument matching nothing,
        and the second argument is a library uuid; paging sits further
        along the signature. Ask for ``next_page`` when ``more_likely``
        is true, or raise ``items_of_page``.

        Args:
            query: What to search for. Empty returns the editor's
                default first page rather than nothing.
            library_uuid: Restrict to one library. Read the reachable
                uuids from ``easyeda_list_libraries``.

        Returns:
            Dict with ``footprints``, ``result_count``, ``page``,
            ``capped`` and ``library_uuid``.
        """
        return _call("lib.search_footprints",
                     _search_params(query, library_uuid, page,
                                    items_of_page))

    @mcp.tool()
    async def easyeda_get_symbol_image(
        uuid: str = "", library_uuid: str = "", sub_part_name: str = "",
    ) -> dict[str, Any]:
        """Render one symbol to an image.

        Worth using rather than skipping: geometry that scores well and
        looks wrong is a recurring failure in this project's own library
        work, and a picture is the only thing that catches it.

        BOTH UUIDS ARE REQUIRED. ``getRenderImage`` takes one source
        object, ``{symbolUuid, libraryUuid}``, and cannot resolve a
        symbol from its own uuid alone. Passing a bare uuid was recorded
        as the editor never answering, and the call was written off on
        that basis; the ids were good and the argument was the wrong
        shape. Both uuids come back on every search hit.

        Args:
            uuid: the symbol's identifier, from a search result.
            library_uuid: the library holding it, from the same hit.
            sub_part_name: one part of a multi-part symbol. Optional.
        """
        if not str(uuid).strip():
            return {"ok": False, "reason": "uuid is required"}
        if not str(library_uuid).strip():
            return {"ok": False, "reason": (
                "library_uuid is required: getRenderImage takes "
                "{symbolUuid, libraryUuid} and cannot find a symbol from "
                "its uuid alone. easyeda_search_symbols reports both")}
        params: dict[str, Any] = {"uuid": uuid, "library_uuid": library_uuid}
        if str(sub_part_name).strip():
            params["sub_part_name"] = sub_part_name
        return _call("lib.symbol_image", params, timeout=60.0)

    @mcp.tool()
    async def easyeda_get_footprint_image(
        uuid: str = "", library_uuid: str = "",
    ) -> dict[str, Any]:
        """Render one footprint to an image.

        Check it against the manufacturer land pattern before trusting
        it, the same way ``lib_audit_footprint_vs_datasheet`` does on the
        Altium side. A rendered footprint is evidence of what was drawn,
        not of what is correct.

        BOTH UUIDS ARE REQUIRED, for the same reason as
        ``easyeda_get_symbol_image``: the call takes one source object,
        ``{footprintUuid, libraryUuid}``. A bare uuid was mistaken for
        the editor refusing to answer.

        Args:
            uuid: the footprint's identifier, from a search result.
            library_uuid: the library holding it, from the same hit.
        """
        if not str(uuid).strip():
            return {"ok": False, "reason": "uuid is required"}
        if not str(library_uuid).strip():
            return {"ok": False, "reason": (
                "library_uuid is required: getRenderImage takes "
                "{footprintUuid, libraryUuid} and cannot find a footprint "
                "from its uuid alone. easyeda_search_footprints reports "
                "both")}
        return _call("lib.footprint_image",
                     {"uuid": uuid, "library_uuid": library_uuid},
                     timeout=60.0)

    @mcp.tool()
    async def easyeda_search_circuit_blocks(
        query: str = "", library_uuid: str = "", page: int = 1,
        items_of_page: int = 0,
    ) -> dict[str, Any]:
        """Find reusable circuit blocks in the libraries.

        A circuit block (EasyEDA calls it 复用模块) is a saved piece of
        schematic placed into a design. It is what this editor has
        INSTEAD of hierarchy: schematic pages here are siblings with an
        order, and nothing exposes a sheet symbol or a parent link, so
        reuse happens by placing a block rather than by nesting a sheet.

        Pair with ``easyeda_place_circuit_block``.

        Args:
            query: free text. Empty lists what the library holds.
            library_uuid: scope to one library.
            page: which page of results, from 1.
            items_of_page: results per page. The editor's default is
                ten when this is left at 0.
        """
        params = _search_params(query, library_uuid, page, items_of_page)
        return _call("lib.search_cbb", params, timeout=60.0)

    @mcp.tool()
    async def easyeda_add_arc(
        start_x: float, start_y: float, end_x: float, end_y: float,
        angle: float, layer: str = "TOP_SILKSCREEN", net: str = "",
        width: float | None = None,
    ) -> dict[str, Any]:
        """Draw one arc on the current PCB.

        The arc runs from start to end sweeping ``angle`` degrees, so the
        two endpoints and the angle together fix the radius. A full
        circle is not expressible as one arc: draw two of 180.

        Args:
            start_x: start x.
            start_y: start y.
            end_x: end x.
            end_y: end y.
            angle: swept angle in degrees. Sign sets the direction.
            layer: layer name.
            net: net, if the arc is copper.
            width: line width. The editor's default when omitted.
        """
        params: dict[str, Any] = {
            "start_x": start_x, "start_y": start_y,
            "end_x": end_x, "end_y": end_y,
            "angle": angle, "layer": layer, "net": net,
        }
        if width is not None:
            params["width"] = width
        return _call("pcb.add_arc", params)

    @mcp.tool()
    async def easyeda_add_text(
        text: str, x: float, y: float,
        font_size: float = 1.0, width: float = 0.15,
        layer: str = "TOP_SILKSCREEN", align: str = "LEFT_BOTTOM",
        rotation: float = 0.0, font: str = "NotoSans",
        mirror: bool = False, locked: bool = False,
    ) -> dict[str, Any]:
        """Place one text string on the current PCB.

        Args:
            text: the string to place.
            x: anchor x. Which corner of the text this is depends on
                ``align``.
            y: anchor y.
            font_size: text height, in mils.
            width: stroke width.
            layer: layer name, e.g. TOP_SILKSCREEN.
            align: one of LEFT_TOP, LEFT_MIDDLE, LEFT_BOTTOM, CENTER_TOP,
                CENTER, CENTER_BOTTOM, RIGHT_TOP, RIGHT_MIDDLE,
                RIGHT_BOTTOM.
            rotation: degrees.
            font: font family name.
            mirror: mirror the text. What bottom-side text needs so it
                reads correctly from the bottom.
            locked: lock against interactive edits.
        """
        return _call("pcb.add_text", {
            "text": text, "x": x, "y": y,
            "font_size": font_size, "width": width,
            "layer": layer, "align": align, "rotation": rotation,
            "font": font, "mirror": mirror, "locked": locked,
        })

    @mcp.tool()
    async def easyeda_add_schematic_text(
        text: str, x: float, y: float, font_size: float | None = None,
        rotation: float = 0.0, font: str = "",
        bold: bool = False, italic: bool = False, underline: bool = False,
    ) -> dict[str, Any]:
        """Place a text note on the current schematic.

        Args:
            text: the string to place.
            x: anchor x, in mils.
            y: anchor y, in mils.
            font_size: text size. The editor's default when omitted.
            rotation: degrees.
            font: font family. The editor's default when empty.
            bold: bold.
            italic: italic.
            underline: underline.
        """
        params: dict[str, Any] = {
            "text": text, "x": _sch(x), "y": _sch(y), "rotation": rotation,
            "bold": bold, "italic": italic, "underline": underline,
        }
        if font:
            params["font"] = font
        if font_size is not None:
            params["font_size"] = font_size
        return _call("sch.add_text", params)

    @mcp.tool()
    async def easyeda_add_schematic_rectangle(
        x: float, y: float, width: float, height: float,
        corner_radius: float = 0.0, rotation: float = 0.0,
    ) -> dict[str, Any]:
        """Draw a rectangle on the current schematic.

        Used to box a functional block on a sheet, the same job the
        Altium side's ``sch_place_rectangle`` does.

        Args:
            x: TOP-LEFT corner x, in mils. Not a centre and not a
                bottom-left corner. Reading it as either puts the box a
                full height from where it was asked for, which still
                looks like a deliberate drawing.
            y: top-left corner y, in mils.
            width: width, in mils.
            height: height, in mils.
            corner_radius: rounded corner radius, in mils. Square when 0.
            rotation: degrees.
        """
        return _call("sch.add_rectangle", {
            "x": _sch(x), "y": _sch(y),
            "width": _sch(width), "height": _sch(height),
            "corner_radius": _sch(corner_radius), "rotation": rotation,
        })

    @mcp.tool()
    async def easyeda_export_pads(save_to: str = "") -> dict[str, Any]:
        """The design in PADS format.

        Args:
            save_to: where to write the exported file. Required in
                practice: the editor returns whole-file data, and
                without a destination the tool refuses rather than
                returning megabytes of base64.
        """
        return _save_export(_call("export.pads", timeout=180.0), save_to)

    @mcp.tool()
    async def easyeda_add_schematic_polygon(
        points: list[list[float]],
    ) -> dict[str, Any]:
        """Draw a closed polygon on the current schematic.

        Args:
            points: at least three ``[x, y]`` pairs, in mils.
        """
        if len(points) < 3:
            return {"ok": False, "reason": (
                "points must be at least 3 [x, y] pairs")}
        return _call("sch.add_polygon", {
            "points": [[_sch(p[0]), _sch(p[1])] for p in points],
        })

    # ---- cross-checks over what the editor reports -------------------
    #
    # These two compute rather than forward, which the rest of this
    # module deliberately avoids. The line is whether the editor has an
    # answer of its own: DRC and ERC do, and a second opinion competing
    # with the tool on screen would be worse than none. Neither of these
    # exists in EasyEDA's API at all, so there is nothing to disagree
    # with, and the alternative is the caller doing the same arithmetic
    # less carefully.

    @mcp.tool()
    async def easyeda_get_unconnected_pins() -> dict[str, Any]:
        """Which pins on the current PCB sit on no net.

        The shared ``review_design`` reports how many; this names them,
        which is the difference between knowing there is a problem and
        being able to go and look at it.

        A pin with no net is not automatically a fault. A mechanical
        mounting pad, a no-connect leg and a genuinely forgotten
        connection all look identical here, so this reports and does not
        judge.
        """
        snapshot = _call("design.snapshot", timeout=120.0)
        if not snapshot.get("ok"):
            return snapshot

        pins = snapshot.get("pins") or []
        unconnected = [
            {"designator": p.get("designator", ""), "pin": p.get("pin", "")}
            for p in pins if not (p.get("net") or "").strip()
        ]
        by_part: dict[str, int] = {}
        for entry in unconnected:
            by_part[entry["designator"]] = by_part.get(
                entry["designator"], 0) + 1

        return {
            "ok": True,
            "command": "design.snapshot",
            "verified_live": snapshot.get("verified_live"),
            "unconnected_count": len(unconnected),
            "total_pins": len(pins),
            "unconnected_pins": unconnected,
            "by_designator": dict(sorted(by_part.items())),
        }

    # ---- authoring library items ------------------------------------

    @mcp.tool()
    async def easyeda_create_symbol(
        library_uuid: str, name: str, description: str = "",
    ) -> dict[str, Any]:
        """Create an empty symbol in a library, and return its uuid.

        A drawing, not a placeable part. Placing needs a DEVICE, which
        binds a symbol to a footprint: see
        ``easyeda_create_device``. Creating symbols and footprints and
        stopping there leaves a library nobody can place from, which
        looks like progress.

        Args:
            library_uuid: which library, from
                ``easyeda_list_libraries``. There is no default: a part
                created in the wrong library is found by nobody looking
                for it.
            name: the symbol name.
            description: free text.
        """
        if not library_uuid.strip():
            return {"ok": False, "reason": "library_uuid is required"}
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        params: dict[str, Any] = {
            "library_uuid": library_uuid, "name": name}
        if description:
            params["description"] = description
        return _call("lib.create_symbol", params, timeout=60.0)

    @mcp.tool()
    async def easyeda_create_footprint(
        library_uuid: str, name: str, description: str = "",
    ) -> dict[str, Any]:
        """Create an empty footprint in a library, and return its uuid.

        Args:
            library_uuid: which library.
            name: the footprint name.
            description: free text.
        """
        if not library_uuid.strip():
            return {"ok": False, "reason": "library_uuid is required"}
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        params: dict[str, Any] = {
            "library_uuid": library_uuid, "name": name}
        if description:
            params["description"] = description
        return _call("lib.create_footprint", params, timeout=60.0)

    @mcp.tool()
    async def easyeda_create_device(
        library_uuid: str, name: str,
        symbol_uuid: str = "", footprint_uuid: str = "",
        model_3d_uuid: str = "", description: str = "",
        symbol_library_uuid: str = "", footprint_library_uuid: str = "",
        model_3d_library_uuid: str = "",
    ) -> dict[str, Any]:
        """Bind a symbol and a footprint into a placeable device.

        This is the object the rest of this backend places. It is also
        where this project's atomic-parts standard lands: symbol,
        footprint and 3D model bound at the part level, so the BOM and
        the layout come out complete on the first pass rather than
        needing a footprint chosen again later.

        Refused with neither a symbol nor a footprint. The API accepts
        that and returns a uuid, so the empty shell would read as a
        created part until somebody tried to place it.

        Args:
            library_uuid: which library the device goes in.
            name: the device name.
            symbol_uuid: the symbol to bind.
            footprint_uuid: the footprint to bind.
            model_3d_uuid: the 3D model to bind.
            description: free text.
            symbol_library_uuid: the symbol's library, when it differs
                from the device's.
            footprint_library_uuid: likewise for the footprint.
            model_3d_library_uuid: likewise for the 3D model.
        """
        if not library_uuid.strip():
            return {"ok": False, "reason": "library_uuid is required"}
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        if not symbol_uuid.strip() and not footprint_uuid.strip():
            return {"ok": False, "reason": (
                "give at least symbol_uuid or footprint_uuid; a device "
                "bound to neither cannot be placed and would still "
                "report success")}
        params: dict[str, Any] = {
            "library_uuid": library_uuid, "name": name}
        for key, value in (
            ("symbol_uuid", symbol_uuid),
            ("footprint_uuid", footprint_uuid),
            ("model_3d_uuid", model_3d_uuid),
            ("description", description),
            ("symbol_library_uuid", symbol_library_uuid),
            ("footprint_library_uuid", footprint_library_uuid),
            ("model_3d_library_uuid", model_3d_library_uuid),
        ):
            if value:
                params[key] = value
        return _call("lib.create_device", params, timeout=60.0)

    @mcp.tool()
    async def easyeda_add_polyline(
        points: list[list[float]], layer: str = "TOP", net: str = "",
        width: float | None = None, locked: bool = False,
    ) -> dict[str, Any]:
        """Draw a connected run of segments on the current PCB.

        One call instead of a line per segment, which matters for a
        routed run: every extra round trip is a chance for the board to
        be half-drawn if something fails partway.

        Args:
            points: at least two ``[x, y]`` pairs, in mils.
            layer: layer name.
            net: net the run belongs to.
            width: line width. The editor's default when omitted.
            locked: lock against interactive edits.
        """
        if len(points) < 2:
            return {"ok": False, "reason": (
                "points must be at least 2 [x, y] pairs")}
        params: dict[str, Any] = {
            "points": [list(p) for p in points],
            "layer": layer, "net": net, "locked": locked,
        }
        if width is not None:
            params["width"] = width
        return _call("pcb.add_polyline", params)

    @mcp.tool()
    async def easyeda_tune_length(
        net: str,
        add_length: float,
        x: float,
        y: float,
        layer: str = "TOP",
        amplitude: float = 40.0,
        pitch: float = 20.0,
        width: float = 6.0,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Add routed length to a net with a square serpentine.

        For matching a bus or a differential pair to a target length: a
        meander is laid at the point you choose, sized to add roughly
        the length you asked for, and the net's length is reported
        before and after.

        OPEN LOOP AND NOT DRC CHECKED, exactly as the Altium
        counterpart is, and for the same reason: neither editor offers
        a scriptable interactive tuner, so this is the approximation
        that is available rather than the tool anyone would design. You
        pick the spot; run a DRC afterwards.

        THE LENGTH IT ADDS IS NOT THE LENGTH YOU ASK FOR. A serpentine
        adds length in whole teeth, so the result is quantised to
        2*amplitude a tooth. Both numbers are reported, requested and
        achieved, because a tuner that silently rounds is a tuner that
        quietly misses a matching window.

        DRY RUN BY DEFAULT. This draws copper on a routed board.

        Args:
            net: the net to lengthen.
            add_length: how much to add, in mils. Achieved to the
                nearest tooth.
            x, y: where the meander starts.
            layer: layer to draw on.
            amplitude: how far each tooth reaches. Bigger teeth mean
                fewer of them and a coarser result.
            pitch: spacing between teeth along the run.
            width: track width. Match the net's existing width, or the
                meander is an impedance discontinuity.
            dry_run: report the geometry without drawing. On by default.
        """
        if not str(net or "").strip():
            return {"ok": False, "reason": "net is required"}
        if add_length <= 0:
            return {"ok": False, "reason": "add_length must be positive"}
        if amplitude <= 0 or pitch <= 0:
            return {"ok": False,
                    "reason": "amplitude and pitch must be positive"}
        if width <= 0:
            return {"ok": False, "reason": "width must be positive"}

        # One tooth is up, across, down, across. Against the straight
        # line it replaces, that is 2*amplitude of extra copper.
        per_tooth = 2.0 * amplitude
        teeth = int(round(add_length / per_tooth))
        if teeth < 1:
            return {"ok": False, "reason": (
                f"add_length={add_length} is less than one tooth of "
                f"{per_tooth} mils. Reduce the amplitude to tune more "
                f"finely")}
        achieved = teeth * per_tooth

        points: list[list[float]] = [[x, y]]
        cursor = x
        for index in range(teeth):
            reach = y + amplitude if index % 2 == 0 else y - amplitude
            points.append([cursor, reach])
            cursor += pitch
            points.append([cursor, reach])
        points.append([cursor, y])

        before = _call("pcb.net_length", {"net": net}, timeout=30.0)
        length_before = None
        if before.get("ok"):
            for key in ("length", "net_length", "total"):
                value = before.get(key)
                if isinstance(value, (int, float)):
                    length_before = float(value)
                    break

        result = {
            "ok": True,
            "net": net,
            "requested_add": add_length,
            "achieved_add": achieved,
            "teeth": teeth,
            "amplitude": amplitude,
            "pitch": pitch,
            "span": round(cursor - x, 4),
            "points": points,
            "length_before": length_before,
            "applied": False,
        }
        if abs(achieved - add_length) > 1e-9:
            result["note"] = (
                f"a serpentine adds length in whole teeth, so this adds "
                f"{achieved} rather than the {add_length} requested. "
                f"Reduce amplitude for a finer step")
        if dry_run:
            result["dry_run"] = True
            result["next"] = "re-run with dry_run=False to draw it"
            return result

        drawn = await easyeda_add_polyline(
            points=points, layer=layer, net=net, width=width)
        if not drawn.get("ok"):
            return dict(result, ok=False, apply_result=drawn)

        after = _call("pcb.net_length", {"net": net}, timeout=30.0)
        length_after = None
        if after.get("ok"):
            for key in ("length", "net_length", "total"):
                value = after.get(key)
                if isinstance(value, (int, float)):
                    length_after = float(value)
                    break
        result["applied"] = True
        result["length_after"] = length_after
        result["apply_result"] = drawn
        if length_before is not None and length_after is not None:
            result["measured_add"] = round(length_after - length_before, 4)
        result["check"] = (
            "not DRC checked: the meander was placed where you asked, "
            "not where it fits. Run a DRC")
        return result

    @mcp.tool()
    async def easyeda_open_symbol(
        uuid: str, library_uuid: str,
    ) -> dict[str, Any]:
        """Open a library symbol for editing, and make it the active
        document.

        This is how a symbol gets its geometry on this backend. There is
        no separate library-drawing API: open the symbol, then use the
        ordinary schematic drawing tools (``easyeda_add_wire``,
        ``easyeda_add_schematic_rectangle``, and the rest), which now
        act on the symbol rather than on a sheet.

        It changes what every other tool is looking at, so anything sent
        straight after may land on a document still loading.

        Args:
            uuid: the symbol.
            library_uuid: the library it lives in.
        """
        if not uuid.strip() or not library_uuid.strip():
            return {"ok": False, "reason": (
                "uuid and library_uuid are both required")}
        return _call("lib.open_symbol",
                     {"uuid": uuid, "library_uuid": library_uuid},
                     timeout=60.0)

    @mcp.tool()
    async def easyeda_open_footprint(
        uuid: str, library_uuid: str,
    ) -> dict[str, Any]:
        """Open a library footprint for editing.

        The PCB counterpart of ``easyeda_open_symbol``: open it, then
        the ordinary PCB drawing tools act on the footprint.

        Args:
            uuid: the footprint.
            library_uuid: the library it lives in.
        """
        if not uuid.strip() or not library_uuid.strip():
            return {"ok": False, "reason": (
                "uuid and library_uuid are both required")}
        return _call("lib.open_footprint",
                     {"uuid": uuid, "library_uuid": library_uuid},
                     timeout=60.0)

    @mcp.tool()
    async def easyeda_rename_symbol(
        uuid: str, library_uuid: str,
        name: str = "", description: str = "",
    ) -> dict[str, Any]:
        """Rename a library symbol or change its description.

        Args:
            uuid: the symbol.
            library_uuid: the library it lives in.
            name: the new name. Left alone when empty.
            description: the new description. Left alone when empty.
        """
        if not uuid.strip() or not library_uuid.strip():
            return {"ok": False, "reason": (
                "uuid and library_uuid are both required")}
        if not name.strip() and not description.strip():
            return {"ok": False, "reason": (
                "give a name or a description; an empty change reports "
                "success while doing nothing")}
        return _call("lib.modify_symbol", {
            "uuid": uuid, "library_uuid": library_uuid,
            "name": name, "description": description,
        })

    @mcp.tool()
    async def easyeda_rename_footprint(
        uuid: str, library_uuid: str,
        name: str = "", description: str = "",
    ) -> dict[str, Any]:
        """Rename a library footprint or change its description.

        Args:
            uuid: the footprint.
            library_uuid: the library it lives in.
            name: the new name. Left alone when empty.
            description: the new description. Left alone when empty.
        """
        if not uuid.strip() or not library_uuid.strip():
            return {"ok": False, "reason": (
                "uuid and library_uuid are both required")}
        if not name.strip() and not description.strip():
            return {"ok": False, "reason": (
                "give a name or a description; an empty change reports "
                "success while doing nothing")}
        return _call("lib.modify_footprint", {
            "uuid": uuid, "library_uuid": library_uuid,
            "name": name, "description": description,
        })

    @mcp.tool()
    async def easyeda_copy_symbol(
        uuid: str, library_uuid: str, target_library_uuid: str,
        new_name: str = "",
    ) -> dict[str, Any]:
        """Copy a symbol into another library.

        The usual way to start from a vendor part rather than a blank
        one: copy it into your own library first, then edit the copy, so
        the original stays as shipped.

        Args:
            uuid: the symbol to copy.
            library_uuid: the library it currently lives in.
            target_library_uuid: where the copy goes.
            new_name: name for the copy. Keeps the original name when
                empty.
        """
        if not uuid.strip() or not library_uuid.strip():
            return {"ok": False, "reason": (
                "uuid and library_uuid are both required")}
        if not target_library_uuid.strip():
            return {"ok": False, "reason": (
                "target_library_uuid is required")}
        return _call("lib.copy_symbol", {
            "uuid": uuid, "library_uuid": library_uuid,
            "target_library_uuid": target_library_uuid,
            "new_name": new_name,
        }, timeout=60.0)

    @mcp.tool()
    async def easyeda_copy_footprint(
        uuid: str, library_uuid: str, target_library_uuid: str,
        new_name: str = "",
    ) -> dict[str, Any]:
        """Copy a footprint into another library.

        Args:
            uuid: the footprint to copy.
            library_uuid: the library it currently lives in.
            target_library_uuid: where the copy goes.
            new_name: name for the copy. Keeps the original name when
                empty.
        """
        if not uuid.strip() or not library_uuid.strip():
            return {"ok": False, "reason": (
                "uuid and library_uuid are both required")}
        if not target_library_uuid.strip():
            return {"ok": False, "reason": (
                "target_library_uuid is required")}
        return _call("lib.copy_footprint", {
            "uuid": uuid, "library_uuid": library_uuid,
            "target_library_uuid": target_library_uuid,
            "new_name": new_name,
        }, timeout=60.0)

    @mcp.tool()
    async def easyeda_add_schematic_arc(
        start_x: float, start_y: float,
        reference_x: float, reference_y: float,
        end_x: float, end_y: float,
    ) -> dict[str, Any]:
        """Draw an arc on the current schematic, through three points.

        Three points on the curve, NOT a centre and a sweep. The middle
        pair is a point the arc passes through. Passing a centre there
        draws a plausible-looking curve in the wrong place, which is the
        kind of mistake that survives a glance at the sheet.

        Args:
            start_x: start x, in mils.
            start_y: start y, in mils.
            reference_x: x of a point the arc passes THROUGH.
            reference_y: y of that point.
            end_x: end x, in mils.
            end_y: end y, in mils.
        """
        return _call("sch.add_arc", {
            "start_x": _sch(start_x), "start_y": _sch(start_y),
            "reference_x": _sch(reference_x),
            "reference_y": _sch(reference_y),
            "end_x": _sch(end_x), "end_y": _sch(end_y),
        })

    @mcp.tool()
    async def easyeda_get_library_classifications(
        library_uuid: str, kind: str = "SYMBOL",
    ) -> dict[str, Any]:
        """The category tree of one library.

        Worth reading before creating a part: a symbol or footprint made
        with no classification lands uncategorised, where it is found
        only by someone who already knows its name.

        Args:
            library_uuid: which library.
            kind: what the library holds: CBB, SYMBOL, DEVICE,
                FOOTPRINT, MODEL or PANEL_LIBRARY.
        """
        if not library_uuid.strip():
            return {"ok": False, "reason": "library_uuid is required"}
        return _call("lib.classifications",
                     {"library_uuid": library_uuid, "kind": kind})

    @mcp.tool()
    async def easyeda_get_device(
        uuid: str, library_uuid: str,
    ) -> dict[str, Any]:
        """One library device: what it is and what it is bound to.

        THE 3D MODEL IS NOT IN THE DEVICE RECORD. ``lib_Device.get``
        returns an association carrying only symbol, footprint and
        images, while ``lib_Device.search`` reports ``model3DUuid`` for
        the same uuid. Read straight, the record says every device is
        unmodelled. So the model is looked up separately and reported as
        ``model_3d``, with ``model_3d_source`` saying where it came
        from:

        - ``get``: the record carried it after all.
        - ``search``: recovered from the search row. ``model_3d`` of
          None here means the device genuinely has no model.
        - ``unresolved``: the search did not reach this device, because
          searches cap at ten results and a common name hides the row.
          ``model_3d`` of None here means UNKNOWN, not absent, and must
          not be reported as a missing model.

        Args:
            uuid: the device.
            library_uuid: the library it lives in.

        Returns:
            Dict with ``device``, ``model_3d`` and ``model_3d_source``.
        """
        if not uuid.strip() or not library_uuid.strip():
            return {"ok": False, "reason": (
                "uuid and library_uuid are both required")}
        return _call("lib.get_device",
                     {"uuid": uuid, "library_uuid": library_uuid})

    @mcp.tool()
    async def easyeda_copy_device(
        uuid: str, library_uuid: str, target_library_uuid: str,
        new_name: str = "",
    ) -> dict[str, Any]:
        """Copy a device into another library.

        The usual way to adopt a vendor part: copy it into your own
        library, then edit the copy, so the original stays as shipped
        and an update to the vendor library cannot silently change your
        board.

        The device is what gets placed, so copying only its symbol and
        footprint leaves nothing placeable behind.

        Args:
            uuid: the device to copy.
            library_uuid: the library it currently lives in.
            target_library_uuid: where the copy goes.
            new_name: name for the copy. Keeps the original when empty.
        """
        if not uuid.strip() or not library_uuid.strip():
            return {"ok": False, "reason": (
                "uuid and library_uuid are both required")}
        if not target_library_uuid.strip():
            return {"ok": False, "reason": (
                "target_library_uuid is required")}
        return _call("lib.copy_device", {
            "uuid": uuid, "library_uuid": library_uuid,
            "target_library_uuid": target_library_uuid,
            "new_name": new_name,
        }, timeout=60.0)

    @mcp.tool()
    async def easyeda_delete_device(
        uuid: str, library_uuid: str, confirm: bool = False,
    ) -> dict[str, Any]:
        """Remove a device from a library.

        DESTRUCTIVE. Refused unless ``confirm`` is true, and the
        extension refuses independently.

        It does not touch boards already using the part: those keep the
        placed copy, so a design can keep working while the library
        entry it came from no longer exists.

        Args:
            uuid: the device.
            library_uuid: the library it lives in.
            confirm: must be true for anything to happen.
        """
        if not uuid.strip() or not library_uuid.strip():
            return {"ok": False, "reason": (
                "uuid and library_uuid are both required")}
        if not confirm:
            return {"ok": False, "reason": (
                "delete_device removes the part from the library. Pass "
                "confirm=True if that is intended.")}
        return _call("lib.delete_device", {
            "uuid": uuid, "library_uuid": library_uuid, "confirm": True,
        })

    @mcp.tool()
    async def easyeda_add_pad(
        pad_number: str, x: float, y: float,
        width: float, height: float | None = None,
        shape: str = "ELLIPSE", layer: str = "TOP", net: str = "",
        rotation: float = 0.0, corner_radius: float = 0.0,
        sides: int = 0,
        hole_diameter: float = 0.0, hole_length: float = 0.0,
    ) -> dict[str, Any]:
        """Place a pad on the current PCB or footprint.

        The piece that makes footprint authoring real: open a footprint
        with ``easyeda_open_footprint`` and the drawing tools give it an
        outline and silkscreen, but only pads give it something to
        solder.

        SMD or through-hole is decided by ``hole_diameter``. Leave it at
        zero for surface mount. A through-hole pad usually wants
        ``layer="MULTI"`` so its copper reaches both sides; putting a
        drilled pad on TOP alone leaves the bottom unconnected, which
        looks right on screen and fails on the board.

        Args:
            pad_number: what ties this pad to a symbol pin. Required and
                a string, because "0" and "" are different pads and an
                unnumbered pad is copper the netlist cannot reach.
            x: centre x, in mils.
            y: centre y, in mils.
            width: pad width. For REGULAR_POLYGON this is the diameter.
            height: pad height. Square with the width when omitted.
            shape: ELLIPSE, RECTANGLE, OBLONG or REGULAR_POLYGON.
            layer: TOP, BOTTOM, or MULTI for a through-hole pad.
            net: net the pad belongs to.
            rotation: degrees.
            corner_radius: rounded corners, RECTANGLE only.
            sides: number of sides, REGULAR_POLYGON only. Must exceed 2.
            hole_diameter: drill diameter. Zero means surface mount.
            hole_length: for a slotted hole, the slot length. Ignored
                when it does not exceed the diameter, which is how a
                round hole is asked for.
        """
        if not pad_number:
            return {"ok": False, "reason": "pad_number is required"}
        if width <= 0:
            return {"ok": False, "reason": "width must be positive"}
        if shape.upper() == "REGULAR_POLYGON" and sides <= 2:
            return {"ok": False, "reason": (
                "a regular polygon needs sides greater than 2")}
        if hole_diameter and hole_diameter >= width:
            # The drill would consume the pad, leaving a hole with no
            # annular ring: unmanufacturable, and it renders as a pad.
            return {"ok": False, "reason": (
                f"hole_diameter ({hole_diameter}) must be smaller than "
                f"the pad ({width}), or there is no annular ring")}

        params: dict[str, Any] = {
            "pad_number": pad_number, "x": x, "y": y,
            "width": width, "shape": shape, "layer": layer, "net": net,
            "rotation": rotation, "corner_radius": corner_radius,
        }
        if height is not None:
            params["height"] = height
        if sides:
            params["sides"] = sides
        if hole_diameter:
            params["hole_diameter"] = hole_diameter
        if hole_length:
            params["hole_length"] = hole_length
        return _call("pcb.add_pad", params)

    @mcp.tool()
    async def easyeda_add_pin(
        pin_number: str, x: float, y: float,
        name: str = "", pin_type: str = "UNDEFINED",
        rotation: float = 0.0, length: float | None = None,
    ) -> dict[str, Any]:
        """Place a pin on the current symbol.

        The symbol counterpart of ``easyeda_add_pad``, and the piece
        that makes a symbol connectable rather than merely drawn. Open a
        symbol with ``easyeda_open_symbol`` first; on an ordinary sheet
        this places a loose pin.

        Args:
            pin_number: what ties this pin to a footprint pad. Required
                and a string, since "0" and "" are different pins and a
                symbol whose pins carry no numbers cannot be matched to
                a package.
            x: the ELECTRICAL end, in mils, which is where a wire
                connects. Not the end at the symbol body: getting them
                the wrong way round leaves wires attaching to thin air
                at a point that looks like a pin.
            y: electrical end y, in mils.
            name: the pin's name, e.g. VCC or RESET.
            pin_type: BI, GROUND, HIZ, IN, OPEN_COLLECTOR, OPEN_EMITTER,
                OUT, PASSIVE, POWER, TERMINATOR or UNDEFINED. This is
                what ERC checks, and it does not change how the pin
                draws: two outputs tied together look exactly like an
                output driving an input.
            rotation: degrees. Which way the pin points out of the body.
            length: pin length. The editor's default when omitted.
        """
        if not pin_number:
            return {"ok": False, "reason": "pin_number is required"}
        params: dict[str, Any] = {
            "pin_number": pin_number,
            "x": _sch(x), "y": _sch(y),
            "name": name, "pin_type": pin_type, "rotation": rotation,
        }
        if length is not None:
            params["length"] = _sch(length)
        return _call("sch.add_pin", params)

    @mcp.tool()
    async def easyeda_add_fill(
        points: list[list[float]], layer: str = "TOP", net: str = "",
        width: float | None = None, locked: bool = False,
    ) -> dict[str, Any]:
        """Fill a polygon with solid copper on the current PCB.

        Different from a poured zone: a fill is solid and does not flow
        around what it meets, so it will short anything inside it that
        is on another net. Use a zone (``easyeda_add_zone``) for a
        ground plane that has to keep clearance; use a fill for a
        deliberate slab, a thermal pad or a shield.

        Args:
            points: the outline, as at least three ``[x, y]`` pairs in
                mils.
            layer: layer name.
            net: net the copper belongs to.
            width: outline width. The editor's default when omitted.
            locked: lock against interactive edits.
        """
        if len(points) < 3:
            return {"ok": False, "reason": (
                "points must be at least 3 [x, y] pairs")}
        params: dict[str, Any] = {
            "points": [list(p) for p in points],
            "layer": layer, "net": net, "locked": locked,
        }
        if width is not None:
            params["width"] = width
        return _call("pcb.add_fill", params)

    @mcp.tool()
    async def easyeda_add_pins(
        pins: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Place many pins on the current symbol in one call.

        A symbol is the worst case for one-call-per-primitive: an SOIC-8
        costs eight round trips and a 100-ball BGA costs a hundred.

        Coordinates are the ELECTRICAL end in mils, the same as the
        single-pin tool, converted once here.

        Stops at the first failure and marks the rest skipped, so a
        half-pinned symbol is never mistaken for a finished one.

        Args:
            pins: a list of ``{"pin_number": ..., "x": ..., "y": ...,
                "name": ..., "pin_type": ..., "rotation": ...,
                "length": ...}``.
        """
        if not pins:
            return {"ok": False, "reason": "pins must not be empty"}
        prepared = []
        for index, pin in enumerate(pins):
            if not isinstance(pin, dict):
                return {"ok": False, "reason": f"entry {index} is not an object"}
            number = str(pin.get("pin_number") or "").strip()
            if not number:
                return {"ok": False, "reason": (
                    f"entry {index} has no pin_number, which is what ties "
                    f"a symbol pin to a footprint pad")}
            try:
                x = _sch(float(pin["x"]))
                y = _sch(float(pin["y"]))
            except (KeyError, TypeError, ValueError):
                return {"ok": False, "reason": (
                    f"entry {index} has no usable x and y")}
            entry: dict[str, Any] = {
                "pin_number": number, "x": x, "y": y,
                "name": str(pin.get("name") or ""),
                "pin_type": str(pin.get("pin_type") or "UNDEFINED").upper(),
                "rotation": float(pin.get("rotation") or 0.0),
            }
            length = pin.get("length")
            if isinstance(length, (int, float)):
                entry["length"] = _sch(float(length))
            prepared.append(entry)
        return _call("sch.add_pins", {"pins": prepared}, timeout=300.0)

    async def _easyeda_amplifier_symbol(library_uuid: str, name: str,
                                        description: str,
                                        part: dict) -> dict[str, Any]:
        """Triangle amplifier symbol: create, open, pins, triangle, marks."""
        import math

        created = await easyeda_create_symbol(
            library_uuid=library_uuid, name=name, description=description)
        if not created.get("ok"):
            return created
        uuid = str(created.get("uuid") or created.get("value") or "").strip()
        if not uuid:
            return {"ok": False, "reason": (
                "the editor created the symbol but returned no uuid, so "
                "it cannot be opened to draw into"), "created": created}
        opened = await easyeda_open_symbol(uuid=uuid,
                                           library_uuid=library_uuid)
        if not opened.get("ok"):
            return {"ok": False, "reason": (
                "the symbol was created but could not be opened, so "
                "nothing was drawn into it"), "created": created,
                "opened": opened}
        batch = []
        for pin in part["pins"]:
            length = float(pin["length"])
            # symbol_gen gives the BODY end; the editor wants the
            # ELECTRICAL end, one pin length along the pin's direction,
            # which here includes straight up and straight down.
            a = math.radians(float(pin["rotation"]))
            discipline = str(pin.get("electrical_type") or "passive").lower()
            batch.append({
                "pin_number": pin["designator"], "name": pin["name"],
                "x": float(pin["x"]) + round(length * math.cos(a)),
                "y": float(pin["y"]) + round(length * math.sin(a)),
                "rotation": float(pin["rotation"]), "length": length,
                "pin_type": _PIN_TYPE_FROM_DISCIPLINE.get(
                    discipline, "UNDEFINED"),
            })
        placed = await easyeda_add_pins(pins=batch)
        if not placed.get("ok"):
            return {"ok": False, "reason": (
                "the symbol was created but its pins were not placed, so "
                "it exists and is unusable"), "pins": placed}
        drawn = [await easyeda_add_schematic_polygon(
            points=[[float(x), float(y)] for x, y in poly["points"]])
            for poly in part["polygons"]]
        for t in part["texts"]:
            drawn.append(await easyeda_add_schematic_text(
                text=t["text"], x=float(t["x"]), y=float(t["y"])))
        return {"ok": True, "name": name, "uuid": uuid, "body": "amplifier",
                "pin_count": len(batch),
                "steps": {"created": created, "pins": placed,
                          "body": drawn}}

    @mcp.tool()
    async def easyeda_create_ic_symbol(
        library_uuid: str = "",
        name: str = "",
        left_pins: list[dict[str, Any]] | None = None,
        right_pins: list[dict[str, Any]] | None = None,
        description: str = "",
        body: str = "auto",
    ) -> dict[str, Any]:
        """Create a COMPLETE IC symbol in one call.

        STANDARD SYMBOLS FIRST: a single op-amp, comparator, current-sense
        or instrumentation amplifier is drawn as a TRIANGLE (inputs left
        with + and -, output at the apex, supplies top and bottom) when
        ``body="auto"`` and the pin names form IN+/IN-/OUT. A dual or quad
        stays a rectangle here, and the reply says so; multi-part symbols
        are drawn as triangles on the Altium side. ``body="rectangle"``
        forces the box.

        You decide the functional grouping, inputs and power on the
        LEFT, outputs on the RIGHT. This lays the pins out on the grid,
        sizes the body to clear the pin names, and emits the whole
        symbol: create, then every pin in one batch, then the body.

        The geometry comes from the SAME module the Altium side uses, so
        a symbol drawn here follows the same discipline rules and the
        two backends cannot drift apart on what a good symbol looks
        like.

        Args:
            library_uuid: the library to create it in, from
                ``easyeda_list_libraries``.
            name: the component name.
            left_pins: pins on the left, top to bottom. Each a dict with
                ``designator``, ``name`` and optional
                ``electrical_type`` (input, output, power, passive and
                so on).
            right_pins: pins on the right, top to bottom, same shape.
            description: the component description.
        """
        from eda_agent.design.symbol_gen import generate_ic_symbol

        if not str(library_uuid).strip():
            return {"ok": False, "reason": (
                "library_uuid is required; list them with "
                "easyeda_list_libraries")}
        if not str(name).strip():
            return {"ok": False, "reason": "name is required"}
        left = list(left_pins or [])
        right = list(right_pins or [])
        if not left and not right:
            return {"ok": False, "reason": (
                "a symbol needs at least one pin on one side")}

        from eda_agent.design.symbol_gen import (
            generate_amplifier_symbol,
            looks_like_amplifier,
        )

        wanted_body = str(body or "auto").strip().lower()
        amp = None
        amp_note = ""
        if wanted_body == "auto" and looks_like_amplifier(left + right,
                                                          description):
            try:
                candidate = generate_amplifier_symbol(left + right)
            except ValueError:
                candidate = None
            if candidate is not None and candidate.part_count == 1:
                amp = candidate
            elif candidate is not None:
                amp_note = (
                    f"{candidate.part_count - 1} amplifier units need one "
                    "triangle per part, which is drawn on the Altium side; "
                    "drew a rectangle here")
        if amp is not None:
            return await _easyeda_amplifier_symbol(
                str(library_uuid).strip(), str(name).strip(),
                str(description or ""), amp.parts[0])

        try:
            geometry = generate_ic_symbol(left, right)
        except ValueError as exc:
            # Duplicate or missing pin designators. Caught before
            # anything is created, so a rejected symbol leaves no
            # half-built component behind.
            return {"ok": False, "reason": str(exc)}

        created = await easyeda_create_symbol(
            library_uuid=str(library_uuid).strip(), name=str(name).strip(),
            description=str(description or ""))
        if not created.get("ok"):
            return created

        # Pins and the body land on whatever is OPEN, not on whatever
        # was just created. Skipping this draws a correct symbol onto
        # the wrong document, which is worse than failing: the new part
        # stays empty and something else acquires eight stray pins.
        uuid = str(created.get("uuid") or created.get("value") or "").strip()
        if not uuid:
            return {"ok": False, "reason": (
                "the editor created the symbol but returned no uuid, so "
                "it cannot be opened to draw into"), "created": created}
        opened = await easyeda_open_symbol(
            uuid=uuid, library_uuid=str(library_uuid).strip())
        if not opened.get("ok"):
            return {"ok": False, "reason": (
                "the symbol was created but could not be opened, so "
                "nothing was drawn into it"), "created": created,
                "opened": opened}

        batch = []
        for pin in geometry.pins:
            length = float(pin["length"])
            # symbol_gen gives the BODY end; the editor wants the
            # ELECTRICAL end. A left pin (rotation 180) reaches back by
            # its own length, a right pin (rotation 0) reaches forward.
            reach = -length if float(pin["rotation"]) == 180 else length
            discipline = str(pin.get("electrical_type") or "passive").lower()
            batch.append({
                "pin_number": pin["designator"],
                "name": pin["name"],
                "x": float(pin["x"]) + reach,
                "y": float(pin["y"]),
                "rotation": float(pin["rotation"]),
                "length": length,
                "pin_type": _PIN_TYPE_FROM_DISCIPLINE.get(
                    discipline, "UNDEFINED"),
            })

        placed = await easyeda_add_pins(pins=batch)
        if not placed.get("ok"):
            return {"ok": False, "reason": (
                "the symbol was created but its pins were not placed, so "
                "it exists and is unusable"), "pins": placed}

        # symbol_gen gives two corners with y1 ABOVE y2, since it works
        # in a y-up frame. The rectangle tool wants a top-left corner
        # plus extents, so the height is the drop from y1 down to y2.
        body = geometry.body
        drawn = await easyeda_add_schematic_rectangle(
            x=float(body["x1"]), y=float(body["y1"]),
            width=abs(float(body["x2"]) - float(body["x1"])),
            height=abs(float(body["y1"]) - float(body["y2"])))

        return {
            **({"note": amp_note} if amp_note else {}),
            "ok": True,
            "name": str(name).strip(),
            "uuid": uuid,
            "pin_count": len(batch),
            "width_mils": geometry.width_mils,
            "height_mils": geometry.height_mils,
            "body": dict(body),
            "steps": {"created": created, "pins": placed, "body": drawn},
        }

    @mcp.tool()
    async def easyeda_create_passive_symbol(
        library_uuid: str = "", name: str = "", kind: str = "",
        description: str = "",
    ) -> dict[str, Any]:
        """Create a complete 2-pin passive symbol in one call.

        The companion to ``easyeda_create_ic_symbol``, using the same
        shared geometry module, so a resistor drawn here matches one
        drawn on the Altium side.

        ONLY resistor and inductor for now, and the reason is a genuine
        limit rather than unfinished work. EasyEDA's schematic
        primitives are arc, circle, polygon, rectangle, text, wire, pin
        and bus, with no LINE among them. A resistor is a rectangle and
        an inductor is a row of arcs. A capacitor is two plates, a diode a bar, a crystal
        two plates and a fuse a lead through a body, and every one of
        those is an open segment.

        A wire would draw the shape and would also be electrical, so the
        symbol would carry connectivity nobody asked for and the fault
        would surface later as a net joining two unrelated things.

        Args:
            library_uuid: the library to create it in, from
                ``easyeda_list_libraries``.
            name: the component name.
            kind: resistor or inductor. The other kinds
                ``generate_passive_symbol`` knows are refused here with
                an explanation.
            description: the component description.
        """
        from eda_agent.design.symbol_gen import generate_passive_symbol

        if not str(library_uuid).strip():
            return {"ok": False, "reason": (
                "library_uuid is required; list them with "
                "easyeda_list_libraries")}
        if not str(name).strip():
            return {"ok": False, "reason": "name is required"}

        wanted = str(kind or "").strip().lower()
        if not wanted:
            return {"ok": False, "reason": (
                f"kind is required, one of: "
                f"{', '.join(_DRAWABLE_PASSIVES)}")}

        try:
            geometry = generate_passive_symbol(wanted)
        except (ValueError, KeyError) as exc:
            return {"ok": False, "reason": str(exc)}

        if geometry.lines:
            return {"ok": False, "reason": (
                f"a {wanted} glyph is drawn with {len(geometry.lines)} "
                f"open line segment(s), and EasyEDA's schematic API has "
                f"no line primitive. Drawing them as wires would give "
                f"the symbol electrical connections it should not have. "
                f"Drawable kinds here: "
                f"{', '.join(_DRAWABLE_PASSIVES)}")}

        created = await easyeda_create_symbol(
            library_uuid=str(library_uuid).strip(), name=str(name).strip(),
            description=str(description or ""))
        if not created.get("ok"):
            return created

        uuid = str(created.get("uuid") or "").strip()
        if not uuid:
            return {"ok": False, "reason": (
                "the editor created the symbol but returned no uuid, so "
                "it cannot be opened to draw into"), "created": created}
        opened = await easyeda_open_symbol(
            uuid=uuid, library_uuid=str(library_uuid).strip())
        if not opened.get("ok"):
            return {"ok": False, "reason": (
                "the symbol was created but could not be opened, so "
                "nothing was drawn into it"), "created": created,
                "opened": opened}

        batch = []
        for pin in geometry.pins:
            length = float(pin["length"])
            # Same body-end to electrical-end conversion the IC symbol
            # makes, and the same consequence for getting it wrong.
            reach = -length if float(pin["rotation"]) == 180 else length
            discipline = str(pin.get("electrical_type") or "passive").lower()
            batch.append({
                "pin_number": pin["designator"],
                "name": pin["name"],
                "x": float(pin["x"]) + reach,
                "y": float(pin["y"]),
                "rotation": float(pin["rotation"]),
                "length": length,
                "pin_type": _PIN_TYPE_FROM_DISCIPLINE.get(
                    discipline, "UNDEFINED"),
            })

        placed = await easyeda_add_pins(pins=batch)
        if not placed.get("ok"):
            return {"ok": False, "reason": (
                "the symbol was created but its pins were not placed, so "
                "it exists and is unusable"), "pins": placed}

        drawn = []
        for rect in geometry.rectangles:
            drawn.append(await easyeda_add_schematic_rectangle(
                x=float(rect["x1"]), y=float(rect["y1"]),
                width=abs(float(rect["x2"]) - float(rect["x1"])),
                height=abs(float(rect["y1"]) - float(rect["y2"]))))
        for poly in geometry.polygons:
            drawn.append(await easyeda_add_schematic_polygon(
                points=[[float(x), float(y)] for x, y in poly["points"]]))
        # Arcs (an inductor's turns) go as three points on the curve, the
        # form easyeda_add_schematic_arc takes: start, middle, end.
        import math
        for arc in geometry.arcs:
            cx, cy, r = float(arc["x"]), float(arc["y"]), float(arc["radius"])
            pts = [(cx + r * math.cos(math.radians(a)),
                    cy + r * math.sin(math.radians(a)))
                   for a in (arc["start"], (arc["start"] + arc["end"]) / 2,
                             arc["end"])]
            drawn.append(await easyeda_add_schematic_arc(
                start_x=pts[0][0], start_y=pts[0][1],
                reference_x=pts[1][0], reference_y=pts[1][1],
                end_x=pts[2][0], end_y=pts[2][1]))

        return {
            "ok": True,
            "name": str(name).strip(),
            "uuid": uuid,
            "kind": wanted,
            "pin_count": len(batch),
            "shapes_drawn": len(drawn),
            "steps": {"created": created, "pins": placed, "shapes": drawn},
        }

    @mcp.tool()
    async def easyeda_add_pads(
        pads: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Place many pads on the current PCB or footprint in one call.

        A QFP-64 is sixty-four pads, and one call each is sixty-four
        round trips over a socket.

        Coordinates are in mils and take NO conversion. The PCB canvas
        already counts in mils, unlike the schematic canvas, which is
        the difference this backend keeps having to be careful about.

        Stops at the first failure and marks the rest skipped, so a
        part-padded footprint is never mistaken for a finished one.

        Args:
            pads: a list of ``{"pad_number": ..., "x": ..., "y": ...,
                "width": ..., "height": ..., "shape": ..., "layer": ...,
                "rotation": ..., "hole_diameter": ...}``.
        """
        if not pads:
            return {"ok": False, "reason": "pads must not be empty"}
        prepared = []
        for index, pad in enumerate(pads):
            if not isinstance(pad, dict):
                return {"ok": False, "reason": f"entry {index} is not an object"}
            number = str(pad.get("pad_number") or "").strip()
            if not number:
                return {"ok": False, "reason": (
                    f"entry {index} has no pad_number, which is what ties "
                    f"a pad to a symbol pin")}
            try:
                x = float(pad["x"])
                y = float(pad["y"])
                width = float(pad["width"])
            except (KeyError, TypeError, ValueError):
                return {"ok": False, "reason": (
                    f"entry {index} needs x, y and width as numbers")}
            height = pad.get("height")
            prepared.append({
                "pad_number": number, "x": x, "y": y, "width": width,
                "height": float(height) if isinstance(height, (int, float))
                          else width,
                "shape": str(pad.get("shape") or "ELLIPSE").upper(),
                "layer": str(pad.get("layer") or "TOP").upper(),
                "net": str(pad.get("net") or ""),
                "rotation": float(pad.get("rotation") or 0.0),
                "hole_diameter": float(pad.get("hole_diameter") or 0.0),
                "hole_length": float(pad.get("hole_length") or 0.0),
                "corner_radius": float(pad.get("corner_radius") or 0.0),
            })
        return _call("pcb.add_pads", {"pads": prepared}, timeout=300.0)

    @mcp.tool()
    async def easyeda_create_standard_footprint(
        library_uuid: str = "", name: str = "", family: str = "",
        pin_count: int = 0, pitch: float = 50.0,
        pad_width: float = 24.0, pad_height: float = 30.0,
        row_span: float = 0.0, corner_radius: float = 0.0,
        hole_diameter: float = 0.0, description: str = "",
        rows: int = 0, cols: int = 0, skip: "list[str] | None" = None,
        tab_width: float = 0.0, tab_height: float = 0.0,
        exposed_pad: float = 0.0, courtyard: float = 10.0,
        body_width: float = 0.0, body_height: float = 0.0,
    ) -> dict[str, Any]:
        """Create a COMPLETE standard footprint in one call.

        The board-side companion to ``easyeda_create_ic_symbol``, using
        the same shared geometry module the Altium backend uses, so a
        land pattern generated here matches one generated there.

        Emits the pads in one batch, then the silkscreen outline and the
        courtyard.

        THIS IS A STARTING POINT, NOT A LAND PATTERN FROM A DATASHEET.
        It computes a regular geometry from the numbers given; it does
        not know the part. Check it against the manufacturer's
        recommended land pattern before using it on a board.

        Args:
            library_uuid: the library to create it in, from
                ``easyeda_list_libraries``.
            name: the footprint name.
            family: chip, sip, dual, header, tab, quad or bga.
            pin_count: total pads; the signal pins for tab; ignored for
                bga, whose count is rows x cols.
            pitch: centre-to-centre within a row, in mils.
            pad_width: pad width, in mils. The shared generator's pad_w,
                with its two meanings kept: the pad's X size in every
                family but quad (so ACROSS the row in dual), and ALONG
                the row in quad. For a land pattern from a package
                drawing use easyeda_create_footprint_from_package.
            pad_height: pad height, in mils.
            row_span: centre-to-centre between opposing rows, in mils.
                Required for dual and quad.
            corner_radius: rounding for rectangular pads, in mils. The
                shared geometry asks for a roundrect and EasyEDA carries
                the rounding separately, so the radius is chosen here
                rather than invented.
            hole_diameter: drill diameter, in mils. Zero means surface
                mount. A header is through-hole by nature and comes out
                unsolderable without this, so it is not optional in
                practice for the header family.
            description: the footprint description.
            rows, cols: the ball grid, for bga.
            skip: ball names to leave out of a bga, e.g. ["A1"].
            tab_width, tab_height: the tab pad, for tab, in mils; the
                tab takes the next number after the signal pins.
            exposed_pad: a square centre pad for quad, in mils; 0 for
                none. It takes the next number after the pins.
            courtyard: courtyard clearance past the pads, in mils; 0
                leaves the courtyard out.
            body_width, body_height: the body for the silkscreen
                outline, in mils; 0 draws it round the pads.
        """
        from eda_agent.design.footprint_gen import generate_footprint

        if not str(library_uuid).strip():
            return {"ok": False, "reason": (
                "library_uuid is required; list them with "
                "easyeda_list_libraries")}
        if not str(name).strip():
            return {"ok": False, "reason": "name is required"}
        fam = str(family or "").strip().lower()
        # A bga is sized by rows and cols; demanding a pin count as well
        # refused every bga before the generator was reached.
        if pin_count <= 0 and fam != "bga":
            return {"ok": False, "reason": "pin_count must be positive"}

        try:
            # Every shape the generator takes is passed through. Without
            # tab_w/tab_h, rows/cols and exposed_pad, tab and bga were
            # refused on every call and a quad could not have its thermal
            # pad, though the Altium twin builds all three.
            geometry = generate_footprint(
                fam, int(pin_count),
                pitch=float(pitch), pad_w=float(pad_width),
                pad_h=float(pad_height), row_span=float(row_span),
                hole=float(hole_diameter), rows=int(rows or 0),
                cols=int(cols or 0), skip=list(skip or []),
                tab_w=float(tab_width or 0.0),
                tab_h=float(tab_height or 0.0),
                exposed_pad=float(exposed_pad or 0.0),
                courtyard=float(courtyard),
                body_w=float(body_width or 0.0),
                body_h=float(body_height or 0.0))
        except (ValueError, KeyError) as exc:
            return {"ok": False, "reason": str(exc)}

        created = await easyeda_create_footprint(
            library_uuid=str(library_uuid).strip(), name=str(name).strip(),
            description=str(description or ""))
        if not created.get("ok"):
            return created

        uuid = str(created.get("uuid") or "").strip()
        if not uuid:
            return {"ok": False, "reason": (
                "the editor created the footprint but returned no uuid, "
                "so it cannot be opened to draw into"), "created": created}
        opened = await easyeda_open_footprint(
            uuid=uuid, library_uuid=str(library_uuid).strip())
        if not opened.get("ok"):
            return {"ok": False, "reason": (
                "the footprint was created but could not be opened, so "
                "nothing was drawn into it"), "created": created,
                "opened": opened}

        batch = []
        for pad in geometry.pads:
            hole = float(pad.get("hole_size") or 0.0)
            batch.append({
                "pad_number": str(pad["designator"]),
                # No conversion: this canvas is already mils.
                "x": float(pad["x"]), "y": float(pad["y"]),
                "width": float(pad["x_size"]), "height": float(pad["y_size"]),
                "shape": _FOOTPRINT_SHAPE_TO_EASYEDA.get(
                    str(pad.get("shape") or "").lower(), "RECTANGLE"),
                # A drilled pad needs copper on both sides. TOP alone
                # leaves the underside unconnected, which looks right on
                # screen and fails on the board.
                "layer": "MULTI" if hole > 0 else "TOP",
                "hole_diameter": hole,
                "corner_radius": float(corner_radius or 0.0),
            })

        placed = await easyeda_add_pads(pads=batch)
        if not placed.get("ok"):
            return {"ok": False, "reason": (
                "the footprint was created but its pads were not placed, "
                "so it exists and cannot be soldered"), "pads": placed}

        drawn = []
        unknown_layers = set()
        for track in geometry.all_tracks():
            source_layer = str(track.get("layer") or "")
            layer = _FOOTPRINT_LAYER_TO_EASYEDA.get(source_layer)
            if layer is None:
                # Named a layer with no EasyEDA counterpart. Silently
                # dropping it would leave a footprint missing its
                # courtyard with nothing to say so.
                unknown_layers.add(source_layer)
                continue
            drawn.append(await easyeda_add_polyline(
                points=[[float(track["x1"]), float(track["y1"])],
                        [float(track["x2"]), float(track["y2"])]],
                layer=layer, width=float(track.get("width") or 6.0)))

        return {
            "ok": True,
            "name": str(name).strip(),
            "uuid": uuid,
            "family": fam,
            "pad_count": len(batch),
            "tracks_drawn": len(drawn),
            "unmapped_layers": sorted(unknown_layers),
            "width_mils": geometry.width_mils,
            "height_mils": geometry.height_mils,
            "note": ("a computed land pattern, not one from a datasheet; "
                     "check it against the manufacturer's recommendation"),
            "steps": {"created": created, "pads": placed},
        }

    @mcp.tool()
    async def easyeda_create_footprint_from_package(
        library_uuid: str = "", package: Any = None, name: str = "",
        density: str = "", description: str = "",
        courtyard_layer: str = "DOCUMENT",
        drafting: "dict | None" = None,
    ) -> dict[str, Any]:
        """Create a COMPLETE footprint from a datasheet package drawing.

        The EasyEDA twin of ``lib_create_footprint_from_package``, from the
        same engine: the lands come from IPC-7351B for the package's
        terminal dimensions and tolerances, not from a pad list typed in.
        Draws the pads (rounded rectangles with their corner radius,
        circles, ovals, holes and slots), silkscreen kept clear of copper
        with a pin 1 dot, the body outline and a reference text on
        TOP_ASSEMBLY, the courtyard, and paste windows over an exposed
        pad on TOP_PASTE_MASK. Then it reads the pads back from the
        editor and compares count, centres and sizes.

        What the extension cannot express is REFUSED before anything is
        created, not drawn wrong: a non-plated hole (its pad call passes
        no plating flag) and a manual paste or mask expansion. The
        exposed pad's own full paste opening cannot be closed from here
        either; the reply says so and names the pad.

        DATASHEET DISCIPLINE: transcribe the package from the
        manufacturer's drawing fetched in this conversation, each
        dimension as min/nom/max with its page, and name the datasheet
        in ``source``.

        Args:
            library_uuid: the library, from ``easyeda_list_libraries``.
            package: the PackageSpec as an object or JSON text, in mm.
                The same schema as lib_create_footprint_from_package:
                ``family`` plus the dimensions it needs; two-row parts
                have their rows left and right, ``lead_span_x`` across
                them, ``lead_length`` the terminal along the span and
                ``lead_width`` across it.
            name: footprint name; default the package's name.
            density: L, N or M; default the package's own (N).
            description: appended to the generated description.
            courtyard_layer: where the courtyard goes. DOCUMENT by
                default, where easyeda_create_standard_footprint puts it;
                nothing readable on this backend reports a courtyard, so
                pick another layer only if your library uses one.
            drafting: drafting rule overrides, as for the Altium tool.

        Returns:
            ``{ok, name, uuid, pad_count, drawn, readback, layers,
            warnings, notes, steps}``. Coordinates go to the editor in
            mils, converted from the model's mm.
        """
        import math

        from eda_agent.design.landpattern.emit import (
            easyeda_plan,
            model_from_package,
        )
        from eda_agent.design.landpattern.spec import SpecError
        from eda_agent.units import MM_PER_MIL

        if not str(library_uuid).strip():
            return {"ok": False, "reason": (
                "library_uuid is required; list them with "
                "easyeda_list_libraries")}
        try:
            model = model_from_package(package, density=density, name=name,
                                       description=description,
                                       drafting=drafting)
        except SpecError as exc:
            return {"ok": False, "reason": str(exc)}
        plan = easyeda_plan(model, courtyard_layer=courtyard_layer)
        if plan["unsupported"]:
            return {"ok": False, "created": False, "reason": (
                "this footprint needs what the EasyEDA extension cannot "
                "draw, so nothing was created: "
                + "; ".join(plan["unsupported"])),
                "warnings": model.warnings}

        lib = str(library_uuid).strip()
        created = await easyeda_create_footprint(
            library_uuid=lib, name=model.name, description=model.description)
        if not created.get("ok"):
            return created
        uuid = str(created.get("uuid") or "").strip()
        if not uuid:
            return {"ok": False, "reason": (
                "the editor created the footprint but returned no uuid, "
                "so it cannot be opened to draw into"), "created": created}
        opened = await easyeda_open_footprint(uuid=uuid, library_uuid=lib)
        if not opened.get("ok"):
            return {"ok": False, "reason": (
                "the footprint was created but could not be opened, so "
                "nothing was drawn into it"), "created": created,
                "opened": opened}

        steps: dict[str, Any] = {"created": created, "opened": opened}

        def incomplete(what: str, reply: Any) -> dict[str, Any]:
            return {"ok": False, "name": model.name, "uuid": uuid,
                    "reason": (f"{what} failed; the footprint exists and is "
                               "incomplete"),
                    "failed_reply": reply, "steps": steps}

        placed = await easyeda_add_pads(pads=plan["pads"])
        steps["pads"] = placed
        if not placed.get("ok") or int(placed.get("placed") or 0) != len(
                plan["pads"]):
            return incomplete("placing the pads", placed)

        drawn = {"polylines": 0, "fills": 0, "arcs": 0, "texts": 0}
        for line in plan["polylines"]:
            reply = await easyeda_add_polyline(
                points=line["points"], layer=line["layer"],
                width=line["width"])
            if not reply.get("ok"):
                return incomplete(f"a polyline on {line['layer']}", reply)
            drawn["polylines"] += 1
        for fill in plan["fills"]:
            reply = await easyeda_add_fill(points=fill["points"],
                                           layer=fill["layer"])
            if not reply.get("ok"):
                return incomplete(f"a fill on {fill['layer']}", reply)
            drawn["fills"] += 1
        for arc in plan["arcs"]:
            reply = await easyeda_add_arc(
                start_x=arc["start_x"], start_y=arc["start_y"],
                end_x=arc["end_x"], end_y=arc["end_y"], angle=arc["angle"],
                layer=arc["layer"], width=arc["width"])
            if not reply.get("ok"):
                return incomplete(f"an arc on {arc['layer']}", reply)
            drawn["arcs"] += 1
        for text in plan["texts"]:
            reply = await easyeda_add_text(
                text=text["text"], x=text["x"], y=text["y"],
                font_size=text["font_size"], width=text["width"],
                layer=text["layer"], align=text["align"])
            if not reply.get("ok"):
                return incomplete(f"the text on {text['layer']}", reply)
            drawn["texts"] += 1

        # Read the pads back from the open footprint and compare.
        back = _call("pcb.pads")
        steps["readback"] = {"ok": back.get("ok"),
                             "count": len(back.get("pads") or [])}
        mismatches: list[dict] = []
        if not back.get("ok") or not isinstance(back.get("pads"), list):
            mismatches.append({"check": "readback", "read": back.get("reason")})
            rows: list[dict] = []
        else:
            rows = _easyeda_pad_rows(back["pads"])
        if rows and len(rows) != len(plan["pads"]):
            mismatches.append({"check": "pad_count",
                               "expected": len(plan["pads"]),
                               "read": len(rows)})
        tol_mm = _READBACK_TOL_MILS * MM_PER_MIL
        unused = list(range(len(rows)))
        for want in plan["pads"]:
            cands = [i for i in unused
                     if rows[i]["name"] == str(want["pad_number"])]
            if not cands:
                if rows:
                    mismatches.append({"check": "pad_missing",
                                       "pad": want["pad_number"]})
                continue
            wx, wy = want["x"] * MM_PER_MIL, want["y"] * MM_PER_MIL
            i = min(cands, key=lambda k: math.hypot(
                rows[k]["x_mm"] - wx, rows[k]["y_mm"] - wy))
            unused.remove(i)
            got = rows[i]
            for key, value in (("x_mm", wx), ("y_mm", wy),
                               ("w_mm", want["width"] * MM_PER_MIL),
                               ("h_mm", want["height"] * MM_PER_MIL)):
                if abs(got[key] - value) > tol_mm:
                    mismatches.append({"check": key, "pad": want["pad_number"],
                                       "expected": round(value, 6),
                                       "read": round(got[key], 6)})
        for i in unused:
            mismatches.append({"check": "pad_extra", "pad": rows[i]["name"]})
        return {
            "ok": not mismatches,
            "name": model.name,
            "uuid": uuid,
            "family": model.family,
            "density": model.density,
            "description": model.description,
            "pad_count": len(plan["pads"]),
            "drawn": drawn,
            "readback": {"ok": not mismatches, "tolerance_mils":
                         _READBACK_TOL_MILS, "mismatches": mismatches},
            "layers": plan["layers"],
            "warnings": model.warnings,
            "notes": plan["notes"],
            "steps": steps,
        }

    @mcp.tool()
    async def easyeda_audit_device_pin_parity(
        uuid: str = "", library_uuid: str = "",
    ) -> dict[str, Any]:
        """Do a device's symbol and footprint agree on their connections?

        ``easyeda_create_device`` refuses a device bound to neither
        half, but nothing checks the two against each other. An 8-pin
        symbol bound to a 4-pad footprint binds without complaint and
        fails at the netlist or at assembly.

        Compares pin NUMBERS, not counts. A symbol with pins 1 to 8 and
        a footprint with pads 1 to 7 plus 9 has matching counts and is
        wrong.

        REPORTS, does not judge. A footprint legitimately carries
        mounting pads, thermal pads and shield tabs that no symbol pin
        stands behind, so an extra pad is often correct. A pin with no
        pad is the direction that is nearly always a fault: it is a
        connection the schematic makes and the board cannot.

        CHANGES THE OPEN DOCUMENT. Counting means opening the symbol and
        then the footprint, and the footprint is left open when this
        returns. That side effect is the reason this is a separate tool
        rather than a check inside create_device.

        Args:
            uuid: the device's uuid.
            library_uuid: the library holding it.
        """
        if not str(uuid).strip() or not str(library_uuid).strip():
            return {"ok": False, "reason": (
                "both uuid and library_uuid are required; find them with "
                "easyeda_search_devices")}

        device = await easyeda_get_device(
            uuid=str(uuid).strip(), library_uuid=str(library_uuid).strip())
        if not device.get("ok"):
            return device

        detail = device.get("device")
        if not isinstance(detail, dict):
            return {"ok": False, "reason": (
                "the editor returned no device detail, so there is "
                "nothing to read the two halves from"), "device": device}

        def _uuid_for(*keys: str) -> str:
            for key in keys:
                found = detail.get(key)
                if isinstance(found, str) and found.strip():
                    return found.strip()
            return ""

        symbol_uuid = _uuid_for("symbolUuid", "symbol_uuid", "symbol")
        footprint_uuid = _uuid_for(
            "footprintUuid", "footprint_uuid", "footprint")
        if not symbol_uuid or not footprint_uuid:
            return {"ok": False, "reason": (
                "this device is not bound to both a symbol and a "
                "footprint, so there are not two halves to compare"),
                "symbol_uuid": symbol_uuid,
                "footprint_uuid": footprint_uuid}

        def _numbers(items, label: str):
            """Numbers read from a list of pins or pads, plus the misses."""
            found, unreadable = [], 0
            for item in items or []:
                if not isinstance(item, dict):
                    continue
                for key in _NUMBER_KEYS:
                    value = item.get(key)
                    if isinstance(value, (str, int)) and str(value).strip():
                        found.append(str(value).strip())
                        break
                else:
                    # No spelling matched. Counting it as absent would
                    # report a connection missing that was never looked
                    # for, so it is counted apart.
                    unreadable += 1
            return found, unreadable

        opened = await easyeda_open_symbol(
            uuid=symbol_uuid, library_uuid=str(library_uuid).strip())
        if not opened.get("ok"):
            return {"ok": False, "reason": (
                "the symbol could not be opened, so its pins could not "
                "be counted"), "opened": opened}
        pins_reply = await easyeda_get_schematic_pins()
        if not pins_reply.get("ok"):
            return pins_reply
        pins, pins_unreadable = _numbers(pins_reply.get("pins"), "pin")

        opened = await easyeda_open_footprint(
            uuid=footprint_uuid, library_uuid=str(library_uuid).strip())
        if not opened.get("ok"):
            return {"ok": False, "reason": (
                "the footprint could not be opened, so its pads could "
                "not be counted"), "opened": opened}
        pads_reply = await easyeda_get_pads()
        if not pads_reply.get("ok"):
            return pads_reply
        pads, pads_unreadable = _numbers(pads_reply.get("pads"), "pad")

        pin_set, pad_set = set(pins), set(pads)
        pins_without_pads = sorted(pin_set - pad_set)
        pads_without_pins = sorted(pad_set - pin_set)
        duplicate_pins = sorted({n for n in pins if pins.count(n) > 1})
        duplicate_pads = sorted({n for n in pads if pads.count(n) > 1})

        return {
            "ok": True,
            "verified_live": pins_reply.get("verified_live"),
            "symbol_uuid": symbol_uuid,
            "footprint_uuid": footprint_uuid,
            "pin_count": len(pins),
            "pad_count": len(pads),
            "pins_unreadable": pins_unreadable,
            "pads_unreadable": pads_unreadable,
            "duplicate_pins": duplicate_pins,
            "duplicate_pads": duplicate_pads,
            "pins_without_pads": pins_without_pads,
            "pads_without_pins": pads_without_pins,
            "matched": not pins_without_pads and not pads_without_pins,
            # The agreed field across every audit, so one summariser
            # reads them all. This tool needed a DECISION rather than a
            # rename: pin_count and pad_count are the two sides of a
            # comparison, not a problem count. What is wrong with a
            # device is each pin the board cannot reach, each pad the
            # schematic never mentions, and each number appearing twice
            # on either side, since a duplicate makes the mapping
            # ambiguous even when the totals agree.
            "violation_count": (len(pins_without_pads)
                                + len(pads_without_pins)
                                + len(duplicate_pins)
                                + len(duplicate_pads)),
            "note": ("a pad with no pin is often a mounting or thermal "
                     "pad and correct; a PIN with no pad is a connection "
                     "the schematic makes and the board cannot"),
        }

    @mcp.tool()
    async def easyeda_delete_symbol(
        uuid: str = "", library_uuid: str = "", confirm: bool = False,
    ) -> dict[str, Any]:
        """Remove a symbol from a library.

        DESTRUCTIVE. Refused unless ``confirm`` is true, and the
        extension refuses independently.

        A symbol can be BOUND to a device, and deleting it leaves that
        device pointing at a drawing that no longer exists. Nothing
        readable on this backend reports which devices use which symbol,
        so this cannot check and does not pretend to. Delete the device
        first if the whole part is going.

        Boards already using the part keep their placed copies, so a
        design keeps working while the library entry is gone.

        Args:
            uuid: the symbol.
            library_uuid: the library it lives in.
            confirm: must be true for anything to happen.
        """
        if not str(uuid).strip() or not str(library_uuid).strip():
            return {"ok": False, "reason": (
                "uuid and library_uuid are both required")}
        if not confirm:
            return {"ok": False, "reason": (
                "delete_symbol removes the drawing from the library, and "
                "any device bound to it will point at nothing. Pass "
                "confirm=True if that is intended.")}
        return _call("lib.delete_symbol", {
            "uuid": uuid, "library_uuid": library_uuid, "confirm": True,
        })

    @mcp.tool()
    async def easyeda_delete_footprint(
        uuid: str = "", library_uuid: str = "", confirm: bool = False,
    ) -> dict[str, Any]:
        """Remove a footprint from a library.

        DESTRUCTIVE. Refused unless ``confirm`` is true, and the
        extension refuses independently.

        The same warning as ``easyeda_delete_symbol``: a footprint bound
        to a device leaves that device pointing at a land pattern that
        is gone, and nothing readable here reports the binding.

        Args:
            uuid: the footprint.
            library_uuid: the library it lives in.
            confirm: must be true for anything to happen.
        """
        if not str(uuid).strip() or not str(library_uuid).strip():
            return {"ok": False, "reason": (
                "uuid and library_uuid are both required")}
        if not confirm:
            return {"ok": False, "reason": (
                "delete_footprint removes the land pattern from the "
                "library, and any device bound to it will point at "
                "nothing. Pass confirm=True if that is intended.")}
        return _call("lib.delete_footprint", {
            "uuid": uuid, "library_uuid": library_uuid, "confirm": True,
        })

    @mcp.tool()
    async def easyeda_rename_device(
        uuid: str = "", library_uuid: str = "",
        name: str = "", description: str = "",
    ) -> dict[str, Any]:
        """Rename a library device or change its description.

        The device is the placeable object, so this is the name a
        designer searches for. Renaming the symbol and the footprint
        leaves that name unchanged, which is why the matrix needed this
        one to be complete.

        Args:
            uuid: the device.
            library_uuid: the library it lives in.
            name: the new name. Left alone when empty.
            description: the new description. Left alone when empty.
        """
        if not str(uuid).strip() or not str(library_uuid).strip():
            return {"ok": False, "reason": (
                "uuid and library_uuid are both required")}
        if not str(name).strip() and not str(description).strip():
            return {"ok": False, "reason": (
                "give a name or a description; an empty change reports "
                "success while doing nothing")}
        return _call("lib.modify_device", {
            "uuid": uuid, "library_uuid": library_uuid,
            "name": name, "description": description,
        })

    return {k: v for k, v in locals().items() if callable(v)}
