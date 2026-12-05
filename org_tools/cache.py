# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Caching for the org-tool registry.

Per-org TTL cache (Redis → in-process fallback) for active org tools.
Invalidation hooks are called after every mutation in :mod:`org_tools.crud`.
"""

from __future__ import annotations

import json

from org_tools.base import OrgTool
from teardrop.cache import TTLCache
from teardrop.config import get_settings

# ─── Per-org TTL cache ────────────────────────────────────────────────────────

_org_tool_caches: dict[str, TTLCache[list[OrgTool]]] = {}


def _should_cache_org_tools(tools: list[OrgTool] | None) -> bool:
    """Cache only non-empty results so newly created tools appear immediately.

    Empty snapshots are especially harmful in multi-worker deployments: a worker
    that caches [] can keep hiding a tool created on another worker until the TTL
    expires even though Redis invalidation succeeded.
    """
    return bool(tools)


def _load_org_tools(org_id: str):
    """Loader for the per-org TTL cache (lazy import avoids a crud↔cache cycle)."""
    from org_tools.crud import list_org_tools

    return list_org_tools(org_id, active_only=True)


def _get_org_tool_cache(org_id: str) -> TTLCache[list[OrgTool]]:
    if org_id not in _org_tool_caches:
        _org_tool_caches[org_id] = TTLCache(
            name=f"org_tools:{org_id}",
            redis_key=f"teardrop:org_tools:{org_id}",
            ttl_seconds_fn=lambda: get_settings().org_tools_cache_ttl_seconds,
            loader=lambda: _load_org_tools(org_id),
            serialize=lambda tools: json.dumps([t.model_dump(mode="json") for t in tools]),
            deserialize=lambda raw: [OrgTool(**item) for item in json.loads(raw)],
            cache_when=_should_cache_org_tools,
        )
    return _org_tool_caches[org_id]


async def get_org_tools_cached(org_id: str) -> list[OrgTool]:
    """Return active org tools with a TTL cache (Redis → in-process fallback)."""
    return await _get_org_tool_cache(org_id).get() or []


async def invalidate_org_tools_cache(org_id: str) -> None:
    """Clear the cache for a specific org.  Called after any mutation."""
    await _get_org_tool_cache(org_id).invalidate()
