# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Request-scoped trusted caller org id for MCP tool execution.

The gateway sets this only from authenticated request state. Tool-supplied
values are never accepted.
"""

from __future__ import annotations

from contextvars import ContextVar, Token

_caller_org_id: ContextVar[str] = ContextVar("mcp_caller_org_id", default="")


def set_caller_org_id(org_id: str | None) -> Token[str]:
    """Bind the trusted org id for the current request; returns a reset token."""
    return _caller_org_id.set(org_id or "")


def reset_caller_org_id(token: Token[str]) -> None:
    _caller_org_id.reset(token)


def get_caller_org_id() -> str:
    return _caller_org_id.get()
