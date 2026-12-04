# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Fill a normalized snapshot from the live Altium design.

The review tools work on a :class:`DesignSnapshot`, not on bridge
replies; :class:`AltiumBackend` reads one from Altium.
"""

from __future__ import annotations

from typing import Any

from .snapshot import DesignSnapshot


class BackendUnavailableError(RuntimeError):
    """Altium is not reachable (not running, the bridge is down)."""


class AltiumBackend:
    name = "altium"

    async def _bridge(self):
        from ..bridge import get_bridge
        from ..bridge.exceptions import AltiumError
        bridge = get_bridge()
        return bridge, AltiumError

    async def health(self) -> dict[str, Any]:
        bridge, AltiumError = await self._bridge()
        try:
            return await bridge.send_command_async("application.ping", {})
        except AltiumError as e:
            raise BackendUnavailableError(str(e)) from None

    async def snapshot(self) -> DesignSnapshot:
        bridge, AltiumError = await self._bridge()
        try:
            # One BOM read carries designators, values, footprints, library
            # references and every pin's net -- a complete snapshot.
            bom = await bridge.send_command_async(
                "project.get_bom", {"limit": "5000"})
        except AltiumError as e:
            raise BackendUnavailableError(str(e)) from None
        parts: list[dict[str, Any]] = []
        pins: list[dict[str, Any]] = []
        unconnected = 0
        for comp in (bom or {}).get("components", []):
            ref = str(comp.get("designator", ""))
            parts.append({
                "refdes": ref,
                "value": comp.get("comment", ""),
                "footprint": comp.get("footprint", ""),
                "lib_ref": comp.get("lib_ref", ""),
            })
            for pin in comp.get("pins", []):
                net = str(pin.get("net", "") or "").strip()
                pins.append({"refdes": ref, "pin": pin.get("pin", ""),
                             "net": net})
                if not net:
                    unconnected += 1
        project = str((bom or {}).get("project_path", "") or "")
        parts_from = f"the BOM of {project}" if project else "the project BOM"
        if not parts:
            # A board outside the compiled project (a placement study) has
            # parts the project's BOM does not list: read them off the board.
            try:
                board = await bridge.send_command_async("pcb.get_components", {})
            except AltiumError:
                board = None
            for comp in (board or {}).get("components", []) or []:
                parts.append({"refdes": str(comp.get("designator", "")),
                              "value": comp.get("comment", ""),
                              "footprint": comp.get("footprint", ""),
                              "layer": comp.get("layer")})
            if parts:
                parts_from = ("the board in front (the project BOM lists no parts; "
                              "nets are not read from a board)")
        return DesignSnapshot.build(
            "altium", parts, pins,
            board_name=project,
            unconnected_pad_count=unconnected,
            raw_stats={"parts_from": parts_from},
        )

    async def run_drc(self) -> dict[str, Any]:
        bridge, AltiumError = await self._bridge()
        try:
            raw = await bridge.send_command_async("pcb.run_drc", {}, timeout=120.0)
            raw = raw or {}
            from ..export.drc_rules import enrich_drc
            await enrich_drc(bridge, raw)
        except AltiumError as e:
            raise BackendUnavailableError(str(e)) from None
        violations = raw.get("violations", []) or []
        out = {
            "ok": True,
            "source": "altium",
            "violation_count": raw.get("violation_count", len(violations)),
            "violations": violations[:200],
        }
        for key in ("drc_confirmed", "report_counts", "report_rules",
                    "report_stopped_at_limit", "rules", "verdict", "verdict_reason"):
            if key in raw:
                out[key] = raw[key]
        return out

    async def run_erc(self) -> dict[str, Any]:
        bridge, AltiumError = await self._bridge()
        try:
            raw = await bridge.send_command_async(
                "generic.run_erc", {"limit": "200"})
            # A script from before 2026.10.21 answers the run with a
            # message only; the list is read separately there.
            if not isinstance(raw, dict) or "violation_count" not in raw:
                raw = await bridge.send_command_async(
                    "generic.get_erc_violations", {"limit": "200"})
        except AltiumError as e:
            raise BackendUnavailableError(str(e)) from None
        raw = raw or {}
        violations = raw.get("violations", raw.get("items", [])) or []
        count = raw.get("violation_count", len(violations))
        return {
            "ok": True,
            "source": "altium",
            "violation_count": count,
            "violations": violations[:200],
            "truncated": len(violations[:200]) < count,
        }

