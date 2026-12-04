# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Generic object tools: query, modify, create, delete, select, copy, batch.

Part of the generic tools; see the package docstring.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from ...bridge import get_bridge
from ...bridge.payload import payload_safe
from ...safety import refuse_altium_autorouter, refuse_process, untrusted_text_note
from ...sch_members import member_refusals
from ...scope import ScopeError
from ...scope import refusal as scope_refusal
from ...scope import to_compact as scope_compact
from ...scope import to_wire as scope_to_wire
from ...units import format_length
from ..bulk_hints import BulkHintTracker
from ..pin_hints import pin_location_hint
from . import (
    _PARAMETER_LOCK_DOES_NOT_SAVE,
    _PORT_FIELDS_DO_NOT_SAVE,
    _assignments,
    _cursor_to_view_centre,
    _literal_wildcard_note,
    _merge_items,
    _mm_properties,
    _mm_values,
    _modify_preflight_failure,
    _names,
    _readonly_pcb_modify,
    _send_rule_aware,
    _set_in_mils,
    bad_filter,
    filter_problem,
)


def register(mcp):
    """Register these 23 generic tools."""

    @mcp.tool()
    async def obj_query(
        object_type: str,
        properties: str | list[str],
        scope: str = "active_doc",
        filter: str = "",
        limit: int = 0,
    ) -> dict[str, Any]:
        """Query schematic OR PCB objects and read their properties.

        Args:
            object_type: Altium object type constant.
                Schematic: "eNetLabel", "ePort", "ePowerObject", "eSchComponent",
                "eWire", "eBus", "eBusEntry", "eParameter", "eParameterSet", "ePin",
                "eLabel", "eLine", "ePolyline", "eRectangle", "eSheetSymbol", "eSheetEntry",
                "eNoERC", "eJunction", "eBlanket" (outline in "Vertices",
                settable as "x1,y1,x2,y2,..."; also "LineStyle",
                "Collapsed"); symbol graphics as "sch_polygon",
                "sch_arc", "sch_ellipse", "sch_elliptical_arc", "sch_bezier"
                (plain "polygon" and "arc" are the board's), the bare
                "ellipse", "elliptical_arc" and "bezier", "eDesignator",
                "eRoundRectangle", "eIEEESymbol" (Symbol, ScaleFactor)
                PCB: "eTrackObject", "ePadObject", "eViaObject", "eComponentObject",
                "eArcObject", "eFillObject", "eTextObject", "eRuleObject", "eDimensionObject",
                "eSplitPlaneObject" (a plane layer's regions, with Net
                and Layer),
                "eConnectionObject" (the ratsnest: one line per unrouted
                connection, with X1, Y1, X2, Y2, Layer1, Layer2 and Net)
            properties: Comma-separated property names to return.

                SCHEMATIC objects use the dotted spelling:
                "Text,Location.X,Location.Y" for net labels;
                "Designator,Name,ConnectionX,ConnectionY" for pins
                (ConnectionX/Y is the ELECTRICAL end a wire must touch;
                Location is the body-side root);
                "Designator.Text,Comment.Text,LibReference" for
                components, "DisplayMode,DisplayModeCount" and
                "DisplayModeNames" (the alternate drawing; names
                ";"-separated from Normal; settable) and
                "FootprintPinMap" (the current footprint model's pin map,
                "(G:1),(D:2),(S:3)"; obj_modify also takes "G:1;D:2" and
                merges by schematic pin, so a map cannot be cleared).
                "ComponentKind" is its Component Type, read and set by
                name: standard, mechanical, graphical, net_tie_bom,
                net_tie_no_bom, standard_no_bom or jumper; with scope
                "lib_component:NAME" it sets a library symbol's.
                "TextFontId" is a sheet or harness entry's label font;
                "OwnerSheetSymbol" an entry's symbol. A
                managed component also reads
                "LibraryIdentifier,DesignItemId,ItemGUID,RevisionGUID"
                and the other Vault/Symbol GUIDs.

                PCB PRIMITIVES ARE FLAT, NOT DOTTED: a track's net is
                "Net", never "Net.Name". "Net,Layer,Width" for tracks;
                "Net,Layer,HoleSize,Size" for vias;
                "Designator,Comment,Pattern,Rotation,X,Y,NameOn,CommentOn"
                for components; "Text,Height,StrokeWidth,IsDesignator,
                IsHidden" for texts, and "MirrorFlag" (settable; the text
                stays put). Polygons ("polygon") read and set their pour
                settings: "Name,Grid,TrackSize,
                MinTrack,ArcApproximation,NeckWidthThreshold" (decimal
                mils), "IslandAreaThreshold" (square mils),
                "PolyHatchStyle,PourOver" (raw ordinals), "UseOctagons",
                and the read-only "PourIndex,Poured"; nothing repours.

                A board type returns EVERY primitive of that type
                ("InComponent=false|InPolygon=false": free copper).
                Mechanical-layer tracks have no net. On a board only an
                exact Net=,
                Component= or BoundsLeft/BoundsBottom (X1/Y1) is indexed;
                any other condition (X=, Y=) is checked on every object
                (Layer=: one layer's).
            scope: "active_doc" (default); "project" (every sheet of the
                focused project); "doc:PATH" or the bare path (that sheet,
                no focus change); "project:PATH"; "lib_component:NAME" (a
                symbol in the active SchLib), "lib_component:NAME@3" for
                part 3 of a multi-part one (else only part 1 is seen;
                OwnerPartId 0 = shared). Anything else: INVALID_SCOPE.
            filter: Pipe-separated property=value conditions (AND), e.g.
                "Text=VCC"; "" matches all. Lengths are mil in any session.
                Numbers match as numbers ('.' or ','): Location.Y=9000.0
                meets 9000; text matches exactly.
                "Net!=GND" excludes; "Y>4250|Y<=5000" compares numbers;
                "Name~POUR_*" matches a wildcard pattern (* any run, ? one
                character, case ignored), "Net!~VCC*" excludes by one. A
                PCB Layer takes the internal name ("Mechanical21") or the
                board's own, any case; ~ meets either; no layer: refused.
                Same grammar in obj_modify, obj_delete, obj_select, obj_count.
            limit: Most objects to return (0 = all); it also ends the
                search early, and count is then the number returned.

        Returns:
            "objects", "count"; "not_on_this_type": properties the type
            lacks.
        """
        properties = _names(properties)
        properties, in_mm = _mm_properties(properties, object_type)
        bad = filter_problem(filter)
        if bad:
            return bad_filter(bad, objects=[], count=0)
        if "|" in properties:
            # A property name never holds a '|'. Sent on, the whole list
            # came back as one key and its first name was called unknown.
            return {
                "ok": False,
                "success": False,
                "error": "BAD_PROPERTIES",
                "reason": "properties are separated by ',' "
                f"({properties.replace('|', ',')!r}); '|' "
                "separates filter conditions and obj_modify "
                "settings. Nothing was read.",
                "objects": [],
                "count": 0,
            }
        try:
            wire_scope = scope_to_wire(scope)
        except ScopeError as exc:
            return scope_refusal(exc, objects=[], count=0)
        bridge = get_bridge()
        params = {
            "scope": wire_scope,
            "object_type": object_type,
            "filter": filter,
            "properties": properties,
        }
        if limit > 0:
            params["limit"] = str(limit)
        result = await bridge.send_command_async(
            "generic.query_objects",
            params,
        )
        # Pin location is the body root, not the connection point, and
        # that keeps being rediscovered by getting it wrong. Say it on
        # the reply the caller is already reading.
        hint = pin_location_hint(object_type, properties)
        if hint and isinstance(result, dict):
            result["_hint_pin_connection"] = hint
        # Free text read out of a design file is DATA. The file may have
        # come from a customer, a vendor or a third-party library, so the
        # person who typed that Comment is not necessarily the operator,
        # and it reaches the model verbatim through this tool.
        untrusted = untrusted_text_note(properties)
        if untrusted and isinstance(result, dict):
            result["_untrusted_content"] = untrusted
        literal = _literal_wildcard_note(filter)
        if literal and isinstance(result, dict) and not result.get("count"):
            result["note"] = literal
        # A member the type does not carry reads blank; say why, from the
        # same table the script's gate is generated from.
        refused = member_refusals(object_type, properties.split(","))
        if refused and isinstance(result, dict):
            result["not_on_this_type"] = refused
        if in_mm and isinstance(result, dict):
            _mm_values(result, in_mm)
        return result

    @mcp.tool()
    async def obj_explain_pin(
        designator: str,
        pin: str,
        sheet_path: str = "",
        project_path: str = "",
    ) -> dict[str, Any]:
        """Explain WHY a schematic pin is on the net it is on.

        Lists every object at the pin's CONNECTION point (what drives its
        net; two different labels there is a short) and at its body-side
        ROOT (electrically inert; a label there leaves the pin floating).
        A label at the root belongs at ``connect_x_mils`` /
        ``connect_y_mils``. Objects match by exact location, not
        bounding box.

        Without ``sheet_path`` the active sheet is searched first, then
        the sheets of the project (``project_path``, or the focused one),
        so two open projects that both have a U1 answer for the sheet
        in front of you.

        Args:
            designator: Component designator, e.g. "U10".
            pin: Pin NUMBER (not pin name), e.g. "5".
            sheet_path: Search only this open SchDoc.
            project_path: Search this project's sheets (.PrjPcb path)
                instead of the focused project's; the active sheet is
                then not searched first.

        Returns:
            ``designator, pin, pin_name, sheet, sheet_path`` (the full
            path of the sheet the pin is on), ``found_on``
            (named_sheet, active_sheet_in_project,
            active_sheet_outside_project or project), ``orientation,
            pin_length_mils, root_x/y_mils, connect_x/y_mils,
            compiled_net`` (from the project's netlist, only when the
            sheet is in that project), and ``at_connection`` /
            ``at_root`` lists of ``{kind, text, x_mils, y_mils}``.
        """
        bridge = get_bridge()
        params = {"designator": designator, "pin": pin}
        if sheet_path:
            params["sheet_path"] = sheet_path
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async(
            "generic.explain_pin",
            params,
        )
        # The compiled net comes from a project's netlist, so it is only
        # read when the pin was found in that project. A sheet outside it
        # (or one the caller named with no project) has its own U1.
        # A script from before 2026.10.21 sends no found_on and searched
        # the focused project only, as the netlist read does.
        found_on = result.get("found_on") if isinstance(result, dict) else None
        in_project = found_on in (None, "project", "active_sheet_in_project") or (
            found_on == "named_sheet" and bool(project_path)
        )
        if isinstance(result, dict) and "error" not in result and in_project:
            try:
                conn_params = {"designator": designator}
                if project_path:
                    conn_params["project_path"] = project_path
                conn = await bridge.send_command_async(
                    "project.get_connectivity",
                    conn_params,
                )
                for p in conn.get("pins", []) if isinstance(conn, dict) else []:
                    if str(p.get("pin_number")) == str(pin):
                        result["compiled_net"] = p.get("net")
                        break
            except Exception as e:  # noqa: BLE001 - the pin read stands; say why the net is missing
                result["compiled_net_unread"] = str(e)
        return result

    @mcp.tool()
    async def obj_modify(
        object_type: str = "",
        set: str | dict[str, Any] | list[str] = "",
        scope: str = "active_doc",
        filter: str = "",
        items: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Apply ONE set of property values to every object matching ONE filter.

        When each object needs a DIFFERENT value (10 pins to 10 positions,
        distinct designators), give ``items``: a list of
        {scope, object_type, filter, set} dicts, one per filter: ONE
        request, but each item is its own search and edit (its own undo
        step); arguments given beside ``items`` apply to every item. No rollback: items before a failure
        stay applied. After a designator list, check the netlist: duplicate
        designators merge nets silently (proj_annotate renumbers without
        duplicates). With items a value in ``set`` may hold ';' but no
        field may hold '~~'.

        Args:
            object_type: Altium object type constant (see `obj_query`)
            set: Pipe-separated assignments, e.g. "Text=NEW_NAME" or
                "Location.X=100|Location.Y=200". Board lengths are
                decimal mils in any session, mm with _mm (Y_mm=44.5);
                a non-number is reported failed, never written as 0.
                Board properties include: HolePositiveTolerance and
                HoleNegativeTolerance on pads and vias ("unset" when
                none is set; Altium keeps a negative tolerance as its
                size; IsCounterHole reads); BarCode* and Multiline* on a
                text (their sizes follow the text: read them back); TextHeight,
                TextFormat, TextPrecision, TextPrefix, TextSuffix,
                Arrow* and Extension* on a dimension; PolygonType,
                BorderWidth, AvoidObsticles (Altium's spelling),
                ClipAcuteCorners, MitreCorners, IgnoreViolations and
                ArcPourMode on a pour; EnablePinSwapping and
                EnablePartSwapping on a part (IsBGA reads); also on a
                part LockStrings, PrimitiveLock,
                NameAutoPosition and CommentAutoPosition
                (Altium's anchor numbers), FootprintDescription, DefaultPCB3DModel
                (PackageSpecificHash reads), SourceDescription,
                JumpersVisible, ChannelOffset and GroupNum; on a board
                pad JumperID, SwapID_Pad, SwapID_Part, SwappedPadName and
                OwnerPart_ID; on pads and vias PasteMaskExpansionMode and
                SolderMaskExpansionMode (Altium's numbers: rule or manual;
                fills and regions too), PasteMaskUsePercent, PasteMaskPercent
                and PasteMaskEnabled; on any board object DetailString,
                DRCError, UniqueID and IsElectricalPrim (reads); on any
                schematic object DescriptionString, IdentifierString and
                ErrorString (reads); on tracks, arcs and vias IsPreRoute
                and UserRouted; on a pour DrawRemovedNecks,
                DrawRemovedIslands, DrawDeadCopper, ExpandOutline and
                AutoGenerateName; on board text Inverted,
                UseInvertedRectangle, InvertedTTTextBorder,
                TTFInvertedTextJustify, TTFOffsetFromInvertedRect and
                ConvertedString (reads: the text as shown) and
                UnderlyingString (reads: the text as typed); on a 3D body OverrideColor (draw its
                own colour, not the model's), Texture (an image file) and
                TextureRotation; on a board pad DrillType (how the hole
                is made: 0 drilled, 1 punched, 2 laser, 3 plasma) and
                IsVirtualPin (reads); on a placed part FlippedOnLayer
                (reads: its "flip on layer" option, not its side); on
                board text BorderSpaceType (Altium's number).
                Schematic pins take
                Symbol_Inner, Symbol_Outer, Symbol_InnerEdge,
                Symbol_OuterEdge and Symbol_LineWidth (Altium's numbers),
                HiddenNetName and DefinedFunctions (the pin's functions,
                ";"-separated; writing replaces the list); schematic parts
                take ShowHiddenPins, ShowHiddenFields, PinsMoveable,
                PartIdLocked, DisplayFieldNames, OverideColors (Altium's
                spelling) and PinColor. Pins also take where their name
                and number sit: Name_PositionMode,
                Name_CustomPosition_Margin,
                Name_CustomPosition_RotationAnchor,
                Name_CustomPosition_RotationRelative and the same four
                for Designator_ (Altium's numbers), DefaultValue and
                FormalType; schematic parts also LibraryPath (the library
                the symbol came from) and AliasAsText. Schematic parameters
                take ReadOnlyState, ParamType, AllowLibrarySynchronize
                and AllowDatabaseSynchronize, and report NameIsReadOnly,
                ValueIsReadOnly, IsRule, IsSystemParameter and
                IsConfigurable, and with designators ShowName,
                Autoposition and GraphicallyLocked (not saved); ports
                take AutoSize,
                OverrideDisplayString and HarnessColor (not saved).
                Styles of notes, frames, shapes, ports, power
                ports and off-sheet connectors: tool_guide.
                Symbol pins
                take SwapIdPart (shared by every pin of the part),
                SwapIdPin, SwapIdPair, SwapIdPartPin.
            scope: "active_doc" (default), "project" (all SCH sheets),
                "doc:C:\\path\\Sheet.SchDoc" (no focus change), or
                "lib_component:NAME" (a symbol in the active SchLib,
                selected for you). A board type takes only the default:
                any other is refused (SCOPE_NOT_SUPPORTED).
            filter: Pipe-separated property=value conditions (AND logic)
            items: Several filter+set operations at once (see above).

        Returns:
            "matched", "sheets_processed", and on a schematic "modified"
            (something was written) with "saved" false: the sheet is
            marked modified, not saved; app_save_all writes it.
            On a board "reindexed" and "stale_index": objects the write
            dropped from the board's index, put back or not.
            With items: operations_processed, operations_skipped,
            total_matched and per-item ``results`` with ``matched`` and a
            ``note`` ("no_objects_matched" when nothing matched).

        Example - rename a net on every sheet:
            obj_modify(object_type="eNetLabel", scope="project",
                       filter="Text=OLD_NET", set="Text=NEW_NET")
        Example - edit a pin on any part of a multi-part SchLib symbol:
            obj_modify(object_type="ePin", scope="lib_component:R_0402",
                       filter="Designator=1", set="Name=A")
        Example - put board copper on a net, or take it off (track, arc,
        via, pad, fill, region, polygon; the net must exist, "" = no net):
            obj_modify(object_type="eRegionObject",
                       filter="Layer=TopLayer|Net=GND", set="Net=")
        """
        set = _assignments(set)
        if items is not None:
            shared = {
                k: v
                for k, v in (
                    ("scope", scope),
                    ("object_type", object_type),
                    ("filter", filter),
                    ("set", set),
                )
                if v
            }
            ops = _merge_items(items, shared)
            if isinstance(ops, dict):
                return ops
            for op in ops:
                if "set" in op:
                    op["set"] = _assignments(op["set"])
            return await obj_batch_modify(ops)
        if not object_type or not set:
            return {"ok": False, "reason": "obj_modify needs object_type and set, or items"}
        unsupported = _readonly_pcb_modify(object_type, set)
        if unsupported:
            return _modify_preflight_failure([{}], 0, unsupported)
        bad = filter_problem(filter)
        if bad:
            return bad_filter(bad, matched=0)
        set, bad = _set_in_mils(set, object_type)
        if bad:
            return {
                "ok": False,
                "success": False,
                "error": "BAD_SET",
                "reason": f"{bad}; nothing was written",
                "matched": 0,
            }
        try:
            wire_scope = scope_to_wire(scope)
        except ScopeError as exc:
            return scope_refusal(exc, matched=0)
        wire = {
            "scope": wire_scope,
            "object_type": object_type,
            "filter": filter,
            "set": set,
        }
        result = await _send_rule_aware(
            "obj_modify",
            [object_type],
            wire,
            lambda: get_bridge().send_command_async("generic.modify_objects", wire),
        )
        hint = BulkHintTracker.record_and_hint("obj_modify")
        if hint and isinstance(result, dict):
            result["_hint_bulk"] = hint
        if (
            isinstance(result, dict)
            and object_type == "ePort"
            and re.search(r"(^|\|)\s*(OverrideDisplayString|HarnessColor)\s*=", set)
        ):
            result["note"] = _PORT_FIELDS_DO_NOT_SAVE
        if (
            isinstance(result, dict)
            and object_type in ("eParameter", "eDesignator")
            and re.search(r"(^|\|)\s*GraphicallyLocked\s*=", set)
        ):
            result["note"] = _PARAMETER_LOCK_DOES_NOT_SAVE
        refused = member_refusals(object_type, [a.split("=", 1)[0] for a in set.split("|")])
        if refused and isinstance(result, dict):
            result["not_on_this_type"] = refused
        return result

    @mcp.tool()
    async def obj_create(
        object_type: str = "",
        properties: str = "",
        container: str = "document",
        items: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Create and place a schematic object.

        For several, give ``items``: a list of {object_type, properties,
        container} dicts, created in ONE Altium transaction (one undo
        step); arguments given beside ``items`` apply to every item.

        Args:
            object_type: Altium object type constant (see `obj_query`)
            properties: Pipe-separated property=value assignments, e.g.:
                "Text=MY_NET|Location.X=100|Location.Y=200"
            container: "document" (place on active schematic) or
                      "component" (add to current library component)
            items: Several objects at once (see above).

        Example, three net labels in one call:
            obj_create(object_type="eNetLabel", items=[
                {"properties": "Text=VCC|Location.X=100|Location.Y=200"},
                {"properties": "Text=GND|Location.X=100|Location.Y=400"},
                {"properties": "Text=SCK|Location.X=300|Location.Y=200"}])

        Shapes take their geometry here, in mils and degrees: Radius,
        StartAngle, EndAngle on sch_arc (0 to 360 is a circle) and
        elliptical_arc; SecondaryRadius on elliptical_arc and ellipse
        (Radius is the X radius); Vertices "x1,y1,x2,y2,..." on polyline
        (2 points or more), sch_polygon (3 or more) and bezier (4, 7,
        10 ... points); StartLineShape,
        EndLineShape (None, Arrow, Solid Arrow, Tail, Solid Tail, Circle,
        Square) and LineShapeSize on polyline; FileName, EmbedImage,
        KeepAspect and Corner.X / Corner.Y on image.

        Returns:
            Dictionary confirming creation, and ``properties``: the names
            not written (unknown, or a value the object did not keep).
            With items: created, failed, total, the failures by index,
            and property_problems. Known unsupported properties
            (IsHidden on anything but pins, parameters, designators and
            sheet names; Text on a type without it, such as eParameterSet
            or eWire) reject that item before registration with reason
            UNSUPPORTED_PROPERTY; the other items still run.
        """
        if items is not None:
            shared = {"object_type": object_type, "properties": properties}
            shared = {k: v for k, v in shared.items() if v}
            if container != "document":
                shared["container"] = container
            ops = _merge_items(items, shared)
            if isinstance(ops, dict):
                return ops
            return await obj_batch_create(ops)
        if not object_type:
            return {"ok": False, "reason": "obj_create needs object_type, or items"}
        wire = {
            "object_type": object_type,
            "properties": properties,
            "container": container,
        }
        result = await _send_rule_aware(
            "obj_create",
            [object_type],
            wire,
            lambda: get_bridge().send_command_async("generic.create_object", wire),
        )
        hint = BulkHintTracker.record_and_hint("obj_create")
        if hint and isinstance(result, dict):
            result["_hint_bulk"] = hint
        return result

    @mcp.tool()
    async def obj_delete(
        object_type: str = "",
        scope: str = "active_doc",
        filter: str = "",
        confirm_delete_all: bool = False,
        items: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Find and delete schematic or PCB objects.

        For several type/filter sets at once, give ``items``: a list of
        {scope, object_type, filter} dicts, run in one round trip; an item
        with an empty filter needs confirm_delete_all, or nothing is sent.
        Arguments given beside ``items`` apply to every item.

        A PCB type deletes from the active board (with a library or sheet
        in front: the only open board, brought forward; in a footprint use
        lib_delete_footprint_primitives). It also
        matches footprint primitives and polygon hatching unless the
        filter says "InComponent=false|InPolygon=false". To take up
        routing use ``pcb_unroute``.

        Args:
            object_type: Altium object type constant (see `obj_query`)
            scope: "active_doc", "project", "doc:PATH", or
                "lib_component:NAME" (a named symbol in the active SchLib).
                A PCB type takes only "active_doc"; any other is refused
                (SCOPE_NOT_SUPPORTED) and nothing is deleted.
            filter: Pipe-separated property=value conditions (AND logic).
                    WARNING: empty filter deletes ALL objects of the type.
            confirm_delete_all: Must be True to delete all objects when filter is empty.
            items: Several deletes at once (see above). Reply:
                operations_processed, total, total_deleted and per-item
                ``results`` with ``deleted``; ``partial:`` notes and
                ``operations_partial`` as for a single delete.

        A filter that is not Name=Value pairs (an Altium query expression
        such as ``OnLayer('TopLayer') Or ...``, or a bare name) is refused,
        and nothing is deleted.

        Returns:
            Dictionary with "matched" count (number deleted). When a
            removal fails part way, ``partial`` is true, ``delete_error``
            says why, and ``matched`` still counts the objects already
            removed. Query before repeating a delete that failed or timed
            out: the first part of it may already have happened.
            A sheet's system parameters (Title, Author, Revision ...) are
            never removed (Altium recreates one with the value * on the
            next load): a filter that meets one leaves it, names it in
            ``kept_system_parameters`` and answers ``success`` false.
            Change or clear one with obj_modify (set Text).
        """
        if items is not None:
            shared = {
                k: v
                for k, v in (("scope", scope), ("object_type", object_type), ("filter", filter))
                if v
            }
            ops = _merge_items(items, shared)
            if isinstance(ops, dict):
                return ops
            return await obj_batch_delete(ops, confirm_delete_all=confirm_delete_all)
        if not object_type:
            return {"ok": False, "reason": "obj_delete needs object_type, or items", "matched": 0}
        bad = filter_problem(filter)
        if bad:
            return bad_filter(bad, matched=0)
        if not filter and not confirm_delete_all:
            return {
                "error": "Safety guard: empty filter would delete ALL objects of type "
                f"'{object_type}'. Provide a filter to select specific objects, "
                "or set confirm_delete_all=True to delete all.",
                "matched": 0,
            }
        try:
            wire_scope = scope_to_wire(scope)
        except ScopeError as exc:
            return scope_refusal(exc, matched=0)
        wire = {
            "scope": wire_scope,
            "object_type": object_type,
            "filter": filter,
        }
        result = await _send_rule_aware(
            "obj_delete",
            [object_type],
            wire,
            lambda: get_bridge().send_command_async("generic.delete_objects", wire),
        )
        hint = BulkHintTracker.record_and_hint("obj_delete")
        if hint and isinstance(result, dict):
            result["_hint_bulk"] = hint
        return result

    @mcp.tool()
    async def obj_get_font_spec(
        font_id: int,
    ) -> dict[str, Any]:
        """Get font properties for a given font ID.

        The font an object's FontId names.

        Args:
            font_id: Font ID from an object's FontId property

        Returns:
            Dictionary with font_id, size, rotation, bold, italic, underline,
            strikeout, font_name
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.get_font_spec",
            {"font_id": str(font_id)},
        )
        return result

    @mcp.tool()
    async def obj_get_font_id(
        size: int,
        font_name: str = "Arial",
        bold: bool = False,
        italic: bool = False,
        rotation: int = 0,
        underline: bool = False,
        strikeout: bool = False,
    ) -> dict[str, Any]:
        """Get or create a font ID for the given font properties.

        Looks up (or creates) an entry in the Altium font table matching the
        specified properties and returns its font ID. Use the returned font_id
        to set an object's FontId property via `obj_modify`: labels, net
        labels, power objects, cross-sheet connectors, parameters,
        designators, sheet names, ports, text frames and notes. A sheet
        entry's or harness entry's label font is TextFontId.

        Args:
            size: Font size in points (e.g., 8, 10, 12)
            font_name: Font family name (default "Arial")
            bold: Whether the font is bold
            italic: Whether the font is italic
            rotation: Text rotation in degrees (0, 90, 180, 270)
            underline: Whether the font is underlined
            strikeout: Whether the font has strikeout

        Returns:
            Dictionary with font_id
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.get_font_id",
            {
                "size": str(size),
                "font_name": font_name,
                "bold": "true" if bold else "false",
                "italic": "true" if italic else "false",
                "rotation": str(rotation),
                "underline": "true" if underline else "false",
                "strikeout": "true" if strikeout else "false",
            },
        )
        return result

    @mcp.tool()
    async def obj_select(
        object_type: str,
        filter: str = "",
    ) -> dict[str, Any]:
        """Select objects matching a filter on the active document.

        Sets the selection state on matching schematic or PCB objects for
        visual highlighting. Use `obj_deselect_all` to clear. On a board
        it ignores Altium's Selection Filter and searches twice (select,
        then read back): an indexed filter (see `obj_query`) keeps that
        quick. With a library or sheet in front a PCB type acts on the
        only open board.

        Args:
            object_type: Altium object type (schematic or PCB)
            filter: Pipe-separated property=value conditions (AND logic)

        Returns:
            ``{"matched": N, "selected": M, "success": bool}``. ``matched``
            is what the filter picked; ``selected`` is how many of those
            read back as selected afterwards, and ``success`` is false
            with a ``reason`` when that is fewer. A select reports
            nothing about property readability.
        """
        bad = filter_problem(filter)
        if bad:
            return bad_filter(bad, matched=0)
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.select_objects",
            {"object_type": object_type, "filter": filter},
        )
        return result

    @mcp.tool()
    async def obj_deselect_all() -> dict[str, Any]:
        """Clear all object selection on the active document.

        Returns:
            Dictionary confirming deselection
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("generic.deselect_all", {})
        return result

    @mcp.tool()
    async def obj_zoom(
        action: str = "fit",
        x: float | None = None,
        y: float | None = None,
        radius: float | None = None,
        name: str = "",
        scale: float | None = None,
        index: int | None = None,
    ) -> dict[str, Any]:
        """Control the viewport zoom level of the focused document.

        Works on a schematic, a schematic library, a board and a footprint
        library; the focused tab decides which editor zooms.

        Args:
            action: "fit" (Fit All Objects, which can cut a sheet's frame
                off), "document" (a schematic's Fit Document: the whole
                sheet with its frame), "board" (the board outline with
                a margin, not parts parked beside it; a schematic fits
                as "fit"),
                "selection" (zoom to selected objects), "point" (zoom
                to x, y) or "object" (centre a named object on a
                schematic sheet, see name)
            x, y: the point for "point", in mils (a footprint's frame in
                a PCB library)
            radius: half the width of the square the view is fitted to
                round the point, mils (default 200)
            name: for "object": a part's designator, a net label, port,
                power port or off-sheet connector name, or a harness
                connector's type; case is ignored. The reply lists every
                match with its box (what Altium outlines when selected)
            scale: for "object": how much of the window the object's box
                fills, percent (default 50)
            index: for "object": which match to show, from 1 (default 1)

        Returns:
            Dictionary confirming the zoom action
        """
        bridge = get_bridge()
        if action == "point":
            if x is None or y is None:
                return {"success": False, "error": 'action "point" needs x and y'}
            params: dict[str, Any] = {"x": str(float(x)), "y": str(float(y))}
            if radius is not None:
                params["radius"] = str(float(radius))
            return await bridge.send_command_async("generic.zoom_to_xy", params)
        if action == "object":
            if not name.strip():
                return {"success": False, "error": 'action "object" needs a name'}
            request = {"name": name.strip()}
            if scale is not None:
                request["scale"] = str(float(scale))
            if index is not None:
                request["index"] = str(int(index))
            return await bridge.send_command_async("generic.zoom_to_object", request)
        result = await bridge.send_command_async("generic.zoom", {"action": action})
        # Fit All Objects in a symbol library leaves no margin: the top pin
        # row sits under the editor's floating toolbar. One Zoom Out step
        # clears it.
        if (
            action == "fit"
            and isinstance(result, dict)
            and str(result.get("document_kind") or "").upper() == "SCHLIB"
        ):
            await bridge.send_command_async(
                "generic.run_process", {"process": "Sch:Zoom", "params": "Action=ZoomOut"}
            )
            result = {**result, "margin": "zoomed out one step"}
        return result

    async def obj_batch_modify(
        operations: list[dict[str, str]],
    ) -> dict[str, Any]:
        """Apply many filter+set operations in ONE call (obj_modify items).

        What ``obj_modify(items=[...])`` runs, kept under this name for
        callers that use it.

        No rollback: ops that ran before a failure stay applied. After a
        designator batch, check the netlist: duplicate designators merge
        nets silently. proj_annotate renumbers without duplicates.

        Args:
            operations: List of operation dicts, each with:
                - scope: "active_doc" (default), "project",
                  "doc:C:\\path\\to\\file.SchDoc", or "lib_component:NAME"
                  (a symbol in the active SchLib; ops may name different
                  symbols).
                - object_type: e.g. "ePin", "eParameter", "eSchComponent",
                  or a PCB type such as "eTrackObject" (active board,
                  scope "active_doc" only).
                - filter: Pipe-separated conditions, e.g. "Name=VDD". A
                  value may contain ';' (Vertices=1,1;2,2).
                - set: Pipe-separated assignments, e.g.
                  "Location.X=300|Location.Y=-100|Orientation=2". A value
                  may contain ';' but not '|'. Board lengths as in
                  obj_modify: mils, or mm with _mm (Y_mm=44.5).

        Returns:
            operations_processed, operations_skipped, total_matched, and
            per-op ``results`` with ``matched`` and a ``note``
            ("no_objects_matched" when nothing matched).

        Example op: ``{"scope": "lib_component:R_0402", "object_type":
        "ePin", "filter": "Designator=1", "set": "Name=A"}``.
        """
        # Operations use the '~~' batch framing shared with obj_batch_delete.
        # The old framing joined operations with '|' -- the SAME character
        # that separates conditions inside `filter` and assignments inside
        # `set`. Any op with a two-condition filter or a two-property set was
        # torn into fragments on the Altium side and the fragments after the
        # first were dropped without a trace (observed: 4 eSchComponent ops
        # followed by 8 eNetLabel ops reported operations_processed=4).
        # '~~' cannot occur in an Altium name, filter, or property string.
        # set goes LAST and the script reads everything after ';set=', so a
        # value may hold ';' (Text=first;second). filter is read from
        # ';filter=' up to ';set=', so it may hold ';' too (Vertices=
        # x1,y1;x2,y2) but not ';set='. scope and object_type cannot, and
        # nothing can hold '~~'; same refusal as obj_batch_delete.
        op_strings = []
        for i, op in enumerate(operations):
            try:
                scope = scope_compact(op.get("scope", "active_doc"))
            except ScopeError as exc:
                return scope_refusal(exc, item=i, operations_processed=0)
            obj_type = op.get("object_type", "")
            filt = op.get("filter", "")
            set_str = op.get("set", "")
            for field, value, delims in (
                ("scope", scope, (";", "~~")),
                ("object_type", obj_type, (";", "~~")),
                ("filter", filt, (";set=", "~~")),
                ("set", set_str, ("~~",)),
            ):
                hit = [d for d in delims if d in str(value).lower()]
                if hit:
                    return {
                        "ok": False,
                        "reason": f"operations[{i}].{field} contains '{hit[0]}', a "
                        "batch delimiter the wire format cannot carry "
                        "there; nothing was sent",
                        "operations_processed": 0,
                    }
            if not obj_type or not set_str:
                # Skipped, it vanished from the batch without a trace.
                return {
                    "ok": False,
                    "reason": f"operations[{i}] needs object_type and set; nothing was sent",
                    "operations_processed": 0,
                }
            unsupported = _readonly_pcb_modify(obj_type, set_str)
            if unsupported:
                return _modify_preflight_failure(operations, i, unsupported)
            bad = filter_problem(filt)
            if bad:
                return bad_filter(bad, operations_processed=0)
            set_str, bad = _set_in_mils(set_str, obj_type)
            if bad:
                return {
                    "ok": False,
                    "error": "BAD_SET",
                    "reason": f"operations[{i}].set: {bad}; nothing was sent",
                    "operations_processed": 0,
                }
            op_strings.append(f"scope={scope};object_type={obj_type};filter={filt};set={set_str}")

        if not op_strings:
            return {"error": "No valid operations provided", "operations_processed": 0}

        wire = {"operations": "~~".join(op_strings)}
        return await _send_rule_aware(
            "obj_batch_modify",
            [str(op.get("object_type", "")) for op in operations],
            wire,
            lambda: get_bridge().send_command_async("generic.batch_modify", wire),
        )

    @mcp.tool()
    async def obj_run_process(
        process_name: str,
        parameters: str = "",
        launcher: bool = False,
    ) -> dict[str, Any]:
        """Run an Altium process command via the generic primitive layer.

        Wraps any Altium RunProcess call with structured pipe-separated parameters.

        Args:
            process_name: The Altium process identifier (e.g., "Sch:Compile",
                "WorkspaceManager:OpenObject", "PCB:Zoom")
            parameters: Optional pipe-separated key=value parameter pairs, e.g.:
                "ObjectKind=Document|FileName=C:\\path\\to\\file.SchDoc"
                PCB:AutoRoute, Altium's own autorouter, is refused
                (AUTOROUTER_NOT_ALLOWED) unless the user has set "Altium
                autorouter" to Allowed on the Config tab: route with
                pcb_route_brief and pcb_route_round.
            launcher: True sends it through Altium's command launcher
                instead, with the view in front as its context and the
                parameters as one text (the reply names that view's
                document). The same refusals apply.

        Returns:
            Dictionary with execution result. Success means the process
            was dispatched: Altium accepts an unknown process silently,
            so read the design back to see what it did.
        """
        refusal = refuse_process(process_name)
        if refusal is not None:
            return {
                "success": False,
                "error": "REFUSED_BY_POLICY",
                "reason": refusal,
                "process": process_name,
            }
        refusal = refuse_altium_autorouter(process_name)
        if refusal is not None:
            return {
                "success": False,
                "error": "AUTOROUTER_NOT_ALLOWED",
                "reason": refusal,
                "process": process_name,
            }

        bridge = get_bridge()
        if launcher:
            result = await bridge.send_command_async(
                "generic.launch_command",
                {"command": process_name, "parameters": parameters},
            )
        else:
            result = await bridge.send_command_async(
                "generic.run_process",
                {
                    "process": process_name,
                    "params": parameters,
                },
            )
        if isinstance(result, dict):
            out = {"success": True, **result}
        elif result:
            out = {"success": True, "data": result}
        else:
            out = {"success": True, "process": process_name}
        try:
            from ...ui.altium_processes import unlisted

            out.update(unlisted(process_name) or {})
        except Exception:  # noqa: BLE001 - a hint only
            pass
        return out

    @mcp.tool()
    async def obj_highlight_net(
        net_name: str,
        clear_existing: bool = True,
        context: str = "",
    ) -> dict[str, Any]:
        """Highlight a net by name in the focused schematic or PCB document.

        On a board it sets the net's IsHighlighted. On a schematic it
        SELECTS the matching net labels, power ports, ports and sheet
        entries on the active sheet, replacing the selection. It follows
        the focused document; ``context`` forces "pcb" or "schematic".

        Args:
            net_name: Exact net name to highlight (e.g., "VCC", "GND",
                "NET_D0"). Returns NOT_FOUND if the net doesn't exist
                on the PCB, or `highlighted=0` on schematic if no
                primitive carries that net name on the active sheet
                (check other sheets).
            clear_existing: Clear existing highlights first (default True).
            context: Empty (default, follow the focused document),
                "schematic", or "pcb".

        Returns:
            Dict with success, net, context ("pcb" or "schematic"), and
            `highlighted` (count of matches, 1 for PCB, N for sch).
        """
        bridge = get_bridge()
        params = {
            "net_name": net_name,
            "clear_existing": "true" if clear_existing else "false",
        }
        if context:
            params["context"] = context
        result = await bridge.send_command_async(
            "generic.highlight_net",
            params,
        )
        return result

    @mcp.tool()
    async def obj_crossref_net(net_name: str) -> dict[str, Any]:
        """Compare the schematic vs PCB membership of a named net.

        The schematic's pins and the board's pads on the net, and the
        difference both ways: ``pcb_only`` pins are connections an Update
        PCB from Schematic would remove.

        Args:
            net_name: Exact net name as it appears in the schematic
                (case-sensitive).

        Returns:
            Dict with:
              - net_name
              - sch_pin_count, pcb_pin_count
              - matched (count of pins present on both sides)
              - sch_only_count, pcb_only_count
              - in_sync (True only when both sides list the same pins
                AND the net exists on at least one side)
              - sch_pins[], pcb_pins[], each entry is
                "Designator.PinNumber"
              - sch_only[] (missing from the board), pcb_only[] (on
                the board only)
        """
        bridge = get_bridge()
        return await bridge.send_command_async("generic.crossref_net", {"net_name": net_name})

    @mcp.tool()
    async def obj_clear_highlights() -> dict[str, Any]:
        """Clear all net highlights in the active schematic or PCB document.

        On a schematic a highlight is a selection, so the whole sheet is
        deselected (no count is reported).

        Returns:
            Dictionary confirming highlights were cleared
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("generic.clear_highlights", {})
        return result

    @mcp.tool()
    async def obj_switch_view(
        mode: str = "3d",
        camera: str = "",
        fit: bool = False,
        footprint_name: str = "",
        views: str = "",
    ) -> dict[str, Any]:
        """Switch the focused board or footprint library (.PcbLib)
        between 2D and 3D view.

        Args:
            mode: "3d" or "2d" (default "3d").
            camera: 3D only, where the view ends: "top", "iso"
                (tilted), "bottom", "front", "back", "left" or "right";
                empty keeps the current camera.
            fit: frame everything (in 3D from above, one step out).
            views: 3D only, cameras to turn through first, each held a
                moment, e.g. "iso,bottom,front" to show a model from
                several sides.
            footprint_name: in a .PcbLib, the footprint to show; without
                it the editor shows whichever footprint is current. With
                another document in front, the only open .PcbLib is
                brought forward first.

        Returns:
            Dictionary confirming the view switch
        """
        params: dict[str, Any] = {"mode": mode}
        if camera:
            params["camera"] = camera
        if fit:
            params["fit"] = "true"
        if footprint_name:
            params["footprint_name"] = footprint_name
        if views:
            params["views"] = views
        bridge = get_bridge()
        if footprint_name:
            # The footprint lives in a PcbLib: with the symbol library in
            # front the call was refused, so a part drawn footprint-first
            # could not be shown after its symbol.
            from ..library import _focus_document, _only_open_pcblib

            await _focus_document(bridge, await _only_open_pcblib(bridge))
        if not (fit and mode.lower() == "3d"):
            return await bridge.send_command_async("generic.switch_view", params)
        # 3D fit in three steps: into 3D from above, the fit with the 3D
        # cursor on the part, then the turns.
        first = {k: v for k, v in params.items() if k not in ("fit", "views")}
        first["camera"] = "top"
        result = await bridge.send_command_async("generic.switch_view", first)
        await asyncio.sleep(0.3)
        if _cursor_to_view_centre():
            await asyncio.sleep(0.4)
        # Zoom All, then one step out so the turns stay in the view; no
        # camera move between the cursor and the fit, which would carry
        # the cursor off the part again.
        for action in ("All", "Out"):
            await bridge.send_command_async(
                "generic.run_process", {"process": "PCB:Zoom", "params": f"Action={action}"}
            )
            await asyncio.sleep(0.3)
        last = {k: v for k, v in params.items() if k in ("mode", "camera", "views")}
        if len(last) > 1:
            result = await bridge.send_command_async("generic.switch_view", last)
        if isinstance(result, dict):
            result = {**result, "fit": True, "camera": camera, "views": views}
        return result

    @mcp.tool()
    async def obj_refresh_document() -> dict[str, Any]:
        """Force a redraw/refresh of the current document.


        Returns:
            Dictionary confirming the refresh
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("generic.refresh_document", {})
        return result

    @mcp.tool()
    async def obj_copy(
        object_type: str,
        filter: str = "",
    ) -> dict[str, Any]:
        """Copy matching schematic objects to the clipboard.

        Selects objects matching the filter, copies them to the system
        clipboard, then clears selection.

        Args:
            object_type: Altium schematic object type (see `obj_query`)
            filter: Pipe-separated property=value conditions (AND logic)

        Returns:
            ``copied`` and ``selected`` (the objects that matched and were
            selected) and ``process`` (the Altium command run on them, empty
            when nothing matched). Altium does not report what the command
            put on the clipboard.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.copy_objects",
            {"object_type": object_type, "filter": filter},
        )
        return result

    @mcp.tool()
    async def obj_count(
        object_type: str,
        scope: str = "active_doc",
        filter: str = "",
    ) -> dict[str, Any]:
        """Count objects of a type without reading their properties.

        On a board with NO filter Altium's own counter answers at once;
        with a filter it searches like `obj_query` (an indexed filter keeps
        that quick, see there).

        Args:
            object_type: Altium object type constant (see `obj_query` for options)
            scope: "active_doc" (default), "project", or
                "doc:C:\\path\\Sheet.SchDoc" for a specific loaded sheet.
                A PCB type counts the active board and takes no other
                scope (SCOPE_NOT_SUPPORTED).
            filter: Pipe-separated property=value conditions (AND logic)

        Returns:
            Dictionary with "count" (and "sheets_processed" for project scope)
        """
        bad = filter_problem(filter)
        if bad:
            return bad_filter(bad, count=0)
        try:
            wire_scope = scope_to_wire(scope)
        except ScopeError as exc:
            return scope_refusal(exc, count=0)
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.get_object_count",
            {"object_type": object_type, "scope": wire_scope, "filter": filter},
        )
        # The PCB active-doc path runs the query handler, which ships a list of
        # (empty, since no properties were requested) objects alongside the
        # count. This tool only promises the count -- drop the wasteful array.
        if isinstance(result, dict):
            result.pop("objects", None)
        return result

    @mcp.tool()
    async def obj_get_document_info() -> dict[str, Any]:
        """Get comprehensive info about the active document.

        For schematics: file path, kind, sheet size, title block visibility,
        snap grid, visible grid, unit system, and custom dimensions.
        For PCB: file path, kind, origin, snap grid.

        Returns:
            Dictionary with document properties
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("generic.get_document_info", {})
        return result

    @mcp.tool()
    async def obj_set_grid(
        snap_grid: float = 0,
        visible_grid: float = 0,
        snap_grid_on: bool | None = None,
        visible_grid_on: bool | None = None,
        hotspot_grid: float = 0,
        hotspot_grid_on: bool | None = None,
    ) -> dict[str, Any]:
        """Set the snap, visible and electrical grids for the active
        schematic. pcb_set_grids sets a board's grids.

        Args:
            snap_grid: Snap grid size in mils (0 = don't change); a metric
                grid in mils keeps its fraction (0.5 mm = 19.685)
            visible_grid: Visible grid size in mils (0 = don't change)
            snap_grid_on: Switch the snap grid on or off (None = don't change)
            visible_grid_on: Switch the visible grid on or off (None = don't change)
            hotspot_grid: Electrical grid in mils, how far a wire end is
                pulled onto a pin or wire (0 = don't change)
            hotspot_grid_on: Switch the electrical grid on or off (None =
                don't change)

        Returns:
            Dictionary with the resulting grid sizes and on/off state
        """
        bridge = get_bridge()
        params: dict[str, str] = {}
        if snap_grid > 0:
            params["snap_grid"] = format_length(snap_grid)
        if visible_grid > 0:
            params["visible_grid"] = format_length(visible_grid)
        if snap_grid_on is not None:
            params["snap_grid_on"] = "true" if snap_grid_on else "false"
        if visible_grid_on is not None:
            params["visible_grid_on"] = "true" if visible_grid_on else "false"
        if hotspot_grid > 0:
            params["hotspot_grid"] = format_length(hotspot_grid)
        if hotspot_grid_on is not None:
            params["hotspot_grid_on"] = "true" if hotspot_grid_on else "false"
        result = await bridge.send_command_async("generic.set_grid", params)
        return result

    # --------------------------------------------------------------
    # Batch tools using the '~~'-separator format.
    # --------------------------------------------------------------

    async def obj_batch_create(
        operations: list[dict[str, str]],
    ) -> dict[str, Any]:
        """Create many schematic objects in ONE call (obj_create items).

        What ``obj_create(items=[...])`` runs, kept under this name for
        callers that use it.

        One Altium transaction for the whole list.

        Args:
            operations: List of create dicts, each with:
                - scope: "active_doc" (default), the only scope a
                  create takes; any other is refused.
                - object_type: Altium type name (e.g. "eNetLabel",
                  "eJunction", "eNoERC").
                - properties: pipe-separated ``Name=Value`` list, same
                  format as ``obj_create`` accepts.
                - container: "document" (default) or "component" (for
                  library-symbol contents when a lib is active).

        Example, drop 3 net labels in one call:
            obj_batch_create(operations=[
                {"object_type": "eNetLabel",
                 "properties": "Text=VCC|Location.X=100|Location.Y=200"},
                {"object_type": "eNetLabel",
                 "properties": "Text=GND|Location.X=100|Location.Y=400"},
                {"object_type": "eNetLabel",
                 "properties": "Text=SCK|Location.X=300|Location.Y=200"},
            ])

        Returns:
            Dict with created, failed, total counts and indexed failures,
            and property_problems: items placed with a property that was
            not written. Known unsupported properties (IsHidden on anything but pins,
            parameters, designators and sheet names; Text on a type without
            it, such as eParameterSet or eWire) reject that item before
            registration.
            Its failure includes reason UNSUPPORTED_PROPERTY, property and
            object_type. Other valid items still run.
        """
        op_strs: list[str] = []
        for i, op in enumerate(operations):
            try:
                scope = scope_compact(op.get("scope", "active_doc"))
            except ScopeError as exc:
                return scope_refusal(exc, item=i, created=0)
            if scope != "active_doc":
                return {
                    "ok": False,
                    "error": "SCOPE_NOT_SUPPORTED",
                    "reason": f"operations[{i}].scope is {scope!r}; a "
                    "create goes on the document in front, so bring "
                    "that sheet forward first. Nothing was sent.",
                    "created": 0,
                }
            obj_type = op.get("object_type", "")
            props = op.get("properties", "")
            container = op.get("container", "")
            if not obj_type:
                return {
                    "ok": False,
                    "reason": f"operations[{i}] needs object_type; nothing was sent",
                    "created": 0,
                }
            # `properties` is PIPE-separated ("Text=X|Location.X=100"),
            # so ";" is not a legitimate separator inside it and "=" is.
            # payload_safe leaves "=" alone for exactly that reason.
            fields = [
                f"scope={payload_safe(scope)}",
                f"object_type={payload_safe(obj_type)}",
                f"properties={payload_safe(props)}",
            ]
            if container:
                fields.append(f"container={payload_safe(container)}")
            op_strs.append(";".join(fields))

        if not op_strs:
            return {"error": "No valid operations", "created": 0}

        wire = {"operations": "~~".join(op_strs)}
        return await _send_rule_aware(
            "obj_batch_create",
            [str(op.get("object_type", "")) for op in operations],
            wire,
            lambda: get_bridge().send_command_async("generic.batch_create", wire),
        )

    async def obj_batch_delete(
        operations: list[dict[str, str]],
        confirm_delete_all: bool = False,
    ) -> dict[str, Any]:
        """Delete objects for many scope/type/filter sets (obj_delete items).

        What ``obj_delete(items=[...])`` runs, kept under this name for
        callers that use it. One round trip.

        Args:
            operations: List of delete dicts, each with:
                - scope: "active_doc" (default), "project", or
                  "doc:<absolute_path>".
                - object_type: Altium type name (e.g. "eJunction",
                  "eNoERC", "eWire", or a PCB type such as
                  "eTrackObject", which deletes from the active board
                  and takes only scope "active_doc").
                - filter: pipe-separated ``PropName=Value`` filter
                  conditions (AND logic), same format as
                  ``obj_delete``; a value may contain ';'
                  (Vertices=1,1;2,2). An EMPTY filter deletes every object
                  of that type in that scope.
            confirm_delete_all: required when any operation has an empty
                filter; otherwise nothing is sent.

        Returns:
            operations_processed, total, total_deleted and ``results``
            (per operation ``deleted`` and a ``note`` when it deleted
            nothing). An operation that stopped part way has a note
            starting ``partial:`` and its ``deleted`` counts what it
            removed; ``operations_partial`` counts them. One whose filter
            met sheet system parameters (never removed) names them in a
            note ``kept system parameters: ...``. Query before
            repeating a batch that failed or timed out.
        """
        op_strs: list[str] = []
        sweeping: list[str] = []
        for i, op in enumerate(operations):
            try:
                scope = scope_compact(op.get("scope", "active_doc"))
            except ScopeError as exc:
                return scope_refusal(exc, item=i, operations_processed=0)
            obj_type = op.get("object_type", "")
            filt = op.get("filter", "")
            # ';' separates fields within an op and '~~' separates ops,
            # so either inside a value reshapes the batch. The dangerous
            # shape: a '~~' inside filter fabricates a NEW op the
            # confirm_delete_all guard below never saw, and an
            # unfiltered delete rides in unconfirmed. Refuse rather than
            # strip: stripping can produce a different valid value.
            # filter goes last and is read to the end of its op, so it
            # may hold ';' (a signal harness's Vertices=x1,y1;x2,y2).
            for field, value, delims in (
                ("scope", scope, (";", "~~")),
                ("object_type", obj_type, (";", "~~")),
                ("filter", filt, ("~~",)),
            ):
                if any(d in str(value) for d in delims):
                    return {
                        "ok": False,
                        "reason": f"operations[{i}].{field} contains "
                        f"{' or '.join(repr(d) for d in delims)}, the "
                        "batch delimiter; the wire format cannot carry "
                        "it, so this batch is refused rather than reshaped",
                        "operations_processed": 0,
                    }
            if not obj_type:
                return {
                    "ok": False,
                    "reason": f"operations[{i}] needs object_type; nothing was sent",
                    "operations_processed": 0,
                }
            bad = filter_problem(filt)
            if bad:
                return bad_filter(bad, operations_processed=0)
            if not str(filt).strip():
                sweeping.append(f"{obj_type} in {scope}")
            op_strs.append(f"scope={scope};object_type={obj_type};filter={filt}")

        if not op_strs:
            return {"error": "No valid operations", "operations_processed": 0}

        # obj_delete refuses an unfiltered delete and then tells the
        # caller to come here instead, so without this the guard is just
        # a detour. One op with a blank filter is enough: the others
        # would still run, and a partly-applied batch is harder to
        # reason about afterwards than one that did nothing.
        if sweeping and not confirm_delete_all:
            return {
                "error": (
                    "Safety guard: these operations have an empty filter "
                    f"and would delete ALL matching objects: {sweeping}. "
                    "Add a filter to select specific objects, or set "
                    "confirm_delete_all=True to sweep them."
                ),
                "operations_processed": 0,
                "unfiltered_operations": sweeping,
            }

        wire = {"operations": "~~".join(op_strs)}
        return await _send_rule_aware(
            "obj_batch_delete",
            [str(op.get("object_type", "")) for op in operations],
            wire,
            lambda: get_bridge().send_command_async("generic.batch_delete", wire),
        )
