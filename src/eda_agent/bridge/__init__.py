# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Altium Bridge - Communication layer between Python and Altium Designer."""

from .altium_bridge import PROTOCOL_VERSION, AltiumBridge, get_bridge, reset_bridge
from .exceptions import (
    AltiumCommandError,
    AltiumError,
    AltiumNotRunningError,
    AltiumProtocolError,
    AltiumTimeoutError,
    InternalError,
    InvalidParameterError,
    NotFoundError,
    OperationFailedError,
    PreconditionError,
    ScriptNotLoadedError,
    raise_for_code,
)
from .process_manager import AltiumProcessManager
from .script_launcher import ScriptLauncher

__all__ = [
    "PROTOCOL_VERSION",
    "AltiumBridge",
    "AltiumCommandError",
    "AltiumError",
    "AltiumNotRunningError",
    "AltiumProcessManager",
    "AltiumProtocolError",
    "AltiumTimeoutError",
    "InternalError",
    "InvalidParameterError",
    "NotFoundError",
    "OperationFailedError",
    "PreconditionError",
    "ScriptLauncher",
    "ScriptNotLoadedError",
    "get_bridge",
    "raise_for_code",
    "reset_bridge",
]
