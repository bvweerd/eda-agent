# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Pydantic-backed schemas for the wire protocol.

Pydantic models on the Python side are the source of truth. JSON Schema
files are emitted into the workspace (``mcp_schemas/``) at startup so the
Pascal side can validate incoming requests against the same shape Python
serialises. Drift between Python and Pascal is impossible by construction:
both read the same generated artifact.
"""

from .envelope import PROTOCOL_VERSION, IPCError, IPCRequest, IPCResponse
from .registry import (
    CommandSpec,
    get_command_spec,
    list_commands,
    register_command,
    write_schemas_to,
)
from .scope import ScopeSchema

__all__ = [
    "PROTOCOL_VERSION",
    "CommandSpec",
    "IPCError",
    "IPCRequest",
    "IPCResponse",
    "ScopeSchema",
    "get_command_spec",
    "list_commands",
    "register_command",
    "write_schemas_to",
]
