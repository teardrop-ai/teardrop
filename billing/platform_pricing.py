# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Platform-owned tool price cache (platform_tool_prices, atomic USDC per call)."""

from __future__ import annotations

from billing.context import _get_pool
from teardrop.cache import TTLCache
from teardrop.config import get_settings

_platform_tool_caches: dict[str, TTLCache[int | None]] = {}


async def _load_platform_tool_price(tool_name: str) -> int | None:
    pool = _get_pool()
    row = await pool.fetchrow(
        "SELECT base_price_usdc FROM platform_tool_prices WHERE tool_name = $1 AND is_active = TRUE",
        tool_name,
    )
    if row is None:
        return None
    return int(row["base_price_usdc"])


def _get_platform_tool_cache(tool_name: str) -> TTLCache[int | None]:
    if tool_name not in _platform_tool_caches:
        _platform_tool_caches[tool_name] = TTLCache(
            name=f"platform_tool_price:{tool_name}",
            redis_key=f"teardrop:platform_tool_price:{tool_name}",
            ttl_seconds_fn=lambda: get_settings().pricing_cache_ttl_seconds,
            loader=lambda: _load_platform_tool_price(tool_name),
            serialize=lambda v: str(v),
            deserialize=lambda raw: int(raw),
            stale_default=None,
        )
    return _platform_tool_caches[tool_name]


async def _invalidate_platform_tool_cache() -> None:
    """Drop platform tool price caches (in-process + Redis)."""
    for cache in _platform_tool_caches.values():
        await cache.invalidate()
    _platform_tool_caches.clear()


async def get_platform_tool_price(tool_name: str) -> int | None:
    """Return base_price_usdc for an active platform tool, or None when unpriced."""
    return await _get_platform_tool_cache(tool_name).get()
