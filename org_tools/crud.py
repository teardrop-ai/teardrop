# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""CRUD operations for the org-tool registry.

create / get / list / update / delete custom webhook tools, with per-org quotas,
unique-name enforcement, and audit + cache invalidation side-effects.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from org_tools.base import (
    _VALID_TOOL_CATEGORIES,
    OrgTool,
    _encrypt_header,
    _get_pool,
    _record_event,
    _row_to_org_tool,
    normalize_tool_tags,
)
from org_tools.cache import invalidate_org_tools_cache
from shared.db_pool import UniqueViolation
from teardrop.config import get_settings

logger = logging.getLogger(__name__)


async def create_org_tool(
    org_id: str,
    *,
    name: str,
    description: str,
    input_schema: dict[str, Any],
    webhook_url: str | None,
    auth_header_name: str | None,
    auth_header_value: str | None,
    timeout_seconds: int,
    actor_id: str,
    output_schema: dict[str, Any] | None = None,
    category: str = "",
    tags: list[str] | None = None,
    base_price_usdc: int | None = None,
    mcp_server_id: str | None = None,
    mcp_tool_name: str | None = None,
) -> OrgTool:
    """Insert a new custom tool.  Raises on duplicate name or quota exceeded."""
    pool = _get_pool()
    settings = get_settings()

    # Quota check
    count = await pool.fetchval(
        "SELECT COUNT(*) FROM org_tools WHERE org_id = $1 AND is_active = TRUE",
        org_id,
    )
    if count >= settings.max_org_tools:
        raise ValueError(f"Organisation tool limit reached ({settings.max_org_tools})")

    tool_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    auth_enc: str | None = None
    if auth_header_value:
        auth_enc = _encrypt_header(auth_header_value)

    if mcp_server_id is None and mcp_tool_name is not None:
        raise ValueError("mcp_tool_name requires mcp_server_id")
    if mcp_server_id is not None and not mcp_tool_name:
        raise ValueError("mcp_server_id requires mcp_tool_name")
    if webhook_url is None and mcp_server_id is None:
        raise ValueError("Either webhook_url or mcp_server_id is required")

    if category not in _VALID_TOOL_CATEGORIES:
        raise ValueError("Invalid tool category")
    normalized_tags = normalize_tool_tags(tags)

    try:
        await pool.execute(
            "INSERT INTO org_tools"
            " (id, org_id, name, description, input_schema, output_schema,"
            "  webhook_url, webhook_method, mcp_server_id, mcp_tool_name,"
            "  auth_header_name, auth_header_enc,"
            "  timeout_seconds, is_active,"
            "  category, base_price_usdc,"
            "  created_at, updated_at, last_schema_changed_at, tags)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, TRUE, $14, $15, $16, $16, $16, $17)",
            tool_id,
            org_id,
            name,
            description,
            json.dumps(input_schema),
            json.dumps(output_schema) if output_schema is not None else None,
            webhook_url,
            "GET",
            mcp_server_id,
            mcp_tool_name,
            auth_header_name,
            auth_enc,
            timeout_seconds,
            category,
            base_price_usdc,
            now,
            normalized_tags,
        )
    except UniqueViolation:
        raise ValueError(f"Tool '{name}' already exists for this organisation")

    await _record_event(org_id, tool_id, name, "created", actor_id)
    await invalidate_org_tools_cache(org_id)

    return OrgTool(
        id=tool_id,
        org_id=org_id,
        name=name,
        description=description,
        input_schema=input_schema,
        output_schema=output_schema,
        webhook_url=webhook_url,
        webhook_method="GET",
        mcp_server_id=mcp_server_id,
        mcp_tool_name=mcp_tool_name,
        has_auth=auth_header_name is not None,
        timeout_seconds=timeout_seconds,
        is_active=True,
        category=category,
        tags=normalized_tags,
        base_price_usdc=base_price_usdc,
        last_schema_changed_at=now,
        created_at=now,
        updated_at=now,
    )


async def get_org_tool(tool_id: str, org_id: str) -> OrgTool | None:
    """Return a single tool scoped to the org, or None."""
    pool = _get_pool()
    row = await pool.fetchrow(
        "SELECT * FROM org_tools WHERE id = $1 AND org_id = $2",
        tool_id,
        org_id,
    )
    if row is None:
        return None
    return _row_to_org_tool(row)


async def list_org_tools(org_id: str, *, active_only: bool = True) -> list[OrgTool]:
    """List all custom tools for an org."""
    pool = _get_pool()
    query = "SELECT * FROM org_tools WHERE org_id = $1"
    if active_only:
        query += " AND is_active = TRUE"
    query += " ORDER BY name"
    rows = await pool.fetch(query, org_id)
    return [_row_to_org_tool(r) for r in rows]


async def update_org_tool(
    tool_id: str,
    org_id: str,
    *,
    actor_id: str,
    description: str | None = None,
    input_schema: dict[str, Any] | None = None,
    output_schema: dict[str, Any] | None = None,
    webhook_url: str | None = None,
    auth_header_name: str | None = ...,  # type: ignore[assignment]
    auth_header_value: str | None = ...,  # type: ignore[assignment]
    timeout_seconds: int | None = None,
    is_active: bool | None = None,
    category: str | None = None,
    tags: list[str] | None = None,
    base_price_usdc: int | None = ...,  # type: ignore[assignment]
) -> OrgTool | None:
    """Partial-update a tool.  Returns updated OrgTool or None if not found."""
    pool = _get_pool()

    # Fetch current row to verify ownership and build update SET clause.
    row = await pool.fetchrow(
        "SELECT * FROM org_tools WHERE id = $1 AND org_id = $2",
        tool_id,
        org_id,
    )
    if row is None:
        return None

    sets: list[str] = []
    params: list[Any] = []
    idx = 1

    def _add(col: str, val: Any) -> None:
        nonlocal idx
        sets.append(f"{col} = ${idx}")
        params.append(val)
        idx += 1

    if description is not None:
        _add("description", description)
    if input_schema is not None:
        _add("input_schema", json.dumps(input_schema))
        _add("last_schema_changed_at", datetime.now(timezone.utc))
    if output_schema is not None:
        _add("output_schema", json.dumps(output_schema))
    if webhook_url is not None:
        _add("webhook_url", webhook_url)
    if timeout_seconds is not None:
        _add("timeout_seconds", timeout_seconds)
    if is_active is not None:
        _add("is_active", is_active)
    if category is not None:
        if category not in _VALID_TOOL_CATEGORIES:
            raise ValueError("Invalid tool category")
        _add("category", category)
    if tags is not None:
        _add("tags", normalize_tool_tags(tags))
    if base_price_usdc is not ...:
        _add("base_price_usdc", base_price_usdc)

    # Handle auth header updates (sentinel ... means "not provided")
    if auth_header_name is not ...:
        _add("auth_header_name", auth_header_name)
    if auth_header_value is not ...:
        if auth_header_value is not None:
            _add("auth_header_enc", _encrypt_header(auth_header_value))
        else:
            _add("auth_header_enc", None)

    if not sets:
        return _row_to_org_tool(row)

    _add("updated_at", datetime.now(timezone.utc))
    params.append(tool_id)
    params.append(org_id)

    query = f"UPDATE org_tools SET {', '.join(sets)} WHERE id = ${idx} AND org_id = ${idx + 1} RETURNING *"
    updated = await pool.fetchrow(query, *params)

    await _record_event(org_id, tool_id, row["name"], "updated", actor_id)
    await invalidate_org_tools_cache(org_id)

    # Clear circuit breaker state on FALSE → TRUE transition so the tool
    # starts with a clean failure window after manual re-enable.
    if is_active is True and row["is_active"] is False:
        try:
            from tools.health import clear_breaker

            await clear_breaker(tool_id)
        except Exception:  # pragma: no cover
            logger.debug("clear_breaker failed during re-enable", exc_info=True)

    return _row_to_org_tool(updated) if updated else None


async def delete_org_tool(tool_id: str, org_id: str, *, actor_id: str) -> bool:
    """Soft-delete a tool (set is_active=False).  Returns True if found."""
    pool = _get_pool()
    result = await pool.execute(
        "UPDATE org_tools SET is_active = FALSE, updated_at = NOW() WHERE id = $1 AND org_id = $2 AND is_active = TRUE",
        tool_id,
        org_id,
    )
    deleted = result.split()[-1] != "0"  # "UPDATE N"
    if deleted:
        # Fetch name for audit
        row = await pool.fetchrow("SELECT name FROM org_tools WHERE id = $1", tool_id)
        name = row["name"] if row else tool_id
        await _record_event(org_id, tool_id, name, "deleted", actor_id)
        await invalidate_org_tools_cache(org_id)

        # Clear breaker state so a future re-creation starts fresh.
        try:
            from tools.health import clear_breaker

            await clear_breaker(tool_id)
        except Exception:  # pragma: no cover
            logger.debug("clear_breaker failed during delete", exc_info=True)
    return deleted
