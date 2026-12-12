# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Shared aiohttp.ClientSession helper for tool definitions.

Per the aiohttp docs ("Don't create a session per request"), reusing a single
``ClientSession`` across calls keeps the underlying connector pool and DNS
cache warm compared with the per-request ``async with ClientSession()``
pattern.

Sessions are bound to the running event loop, so we lazy-init per loop and
expose a ``close_http_sessions()`` coroutine for the FastAPI lifespan to call
at shutdown.
"""

from __future__ import annotations

import asyncio
import logging

import aiohttp

logger = logging.getLogger(__name__)


_coingecko_session: aiohttp.ClientSession | None = None
_defillama_session: aiohttp.ClientSession | None = None
_debank_session: aiohttp.ClientSession | None = None
_polymarket_session: aiohttp.ClientSession | None = None
_goplus_session: aiohttp.ClientSession | None = None
_session_lock: asyncio.Lock | None = None


def _get_session_lock() -> asyncio.Lock:
    global _session_lock
    if _session_lock is None:
        _session_lock = asyncio.Lock()
    return _session_lock


async def get_coingecko_session() -> aiohttp.ClientSession:
    """Return a shared aiohttp.ClientSession for CoinGecko calls.

    The session reuses connections (TCPConnector limit=20) and caches DNS
    lookups for 5 minutes, which is more than adequate for CoinGecko's
    handful of host names.
    """
    global _coingecko_session
    if _coingecko_session is not None and not _coingecko_session.closed:
        return _coingecko_session

    async with _get_session_lock():
        if _coingecko_session is not None and not _coingecko_session.closed:
            return _coingecko_session
        connector = aiohttp.TCPConnector(
            limit=20,
            ttl_dns_cache=300,
        )
        _coingecko_session = aiohttp.ClientSession(connector=connector, connector_owner=True)
        logger.debug("Initialised shared CoinGecko aiohttp session")
        return _coingecko_session


async def get_defillama_session() -> aiohttp.ClientSession:
    """Return a shared aiohttp.ClientSession for DeFiLlama calls."""
    global _defillama_session
    if _defillama_session is not None and not _defillama_session.closed:
        return _defillama_session

    async with _get_session_lock():
        if _defillama_session is not None and not _defillama_session.closed:
            return _defillama_session
        connector = aiohttp.TCPConnector(
            limit=10,
            ttl_dns_cache=300,
        )
        _defillama_session = aiohttp.ClientSession(connector=connector, connector_owner=True)
        logger.debug("Initialised shared DeFiLlama aiohttp session")
        return _defillama_session


async def get_debank_session() -> aiohttp.ClientSession:
    """Return a shared aiohttp.ClientSession for DeBank Cloud calls."""
    global _debank_session
    if _debank_session is not None and not _debank_session.closed:
        return _debank_session

    async with _get_session_lock():
        if _debank_session is not None and not _debank_session.closed:
            return _debank_session
        connector = aiohttp.TCPConnector(
            limit=10,
            ttl_dns_cache=300,
        )
        _debank_session = aiohttp.ClientSession(connector=connector, connector_owner=True)
        logger.debug("Initialised shared DeBank session")
        return _debank_session


async def get_polymarket_session() -> aiohttp.ClientSession:
    """Return a shared aiohttp.ClientSession for Polymarket Gamma API calls."""
    global _polymarket_session
    if _polymarket_session is not None and not _polymarket_session.closed:
        return _polymarket_session

    async with _get_session_lock():
        if _polymarket_session is not None and not _polymarket_session.closed:
            return _polymarket_session
        connector = aiohttp.TCPConnector(
            limit=10,
            ttl_dns_cache=300,
        )
        _polymarket_session = aiohttp.ClientSession(connector=connector, connector_owner=True)
        logger.debug("Initialised shared Polymarket session")
        return _polymarket_session


async def get_goplus_session() -> aiohttp.ClientSession:
    """Return a shared aiohttp.ClientSession for GoPlus Labs token-security calls."""
    global _goplus_session
    if _goplus_session is not None and not _goplus_session.closed:
        return _goplus_session

    async with _get_session_lock():
        if _goplus_session is not None and not _goplus_session.closed:
            return _goplus_session
        connector = aiohttp.TCPConnector(
            limit=10,
            ttl_dns_cache=300,
        )
        _goplus_session = aiohttp.ClientSession(connector=connector, connector_owner=True)
        logger.debug("Initialised shared GoPlus aiohttp session")
        return _goplus_session


async def close_http_sessions() -> None:
    """Close all shared aiohttp sessions. Safe to call multiple times."""
    global _coingecko_session, _defillama_session, _debank_session, _polymarket_session, _goplus_session
    if _coingecko_session is not None and not _coingecko_session.closed:
        try:
            await _coingecko_session.close()
        except Exception as exc:  # pragma: no cover — best-effort shutdown
            logger.warning("Error closing CoinGecko session: %s", exc)
    if _defillama_session is not None and not _defillama_session.closed:
        try:
            await _defillama_session.close()
        except Exception as exc:  # pragma: no cover — best-effort shutdown
            logger.warning("Error closing DeFiLlama session: %s", exc)
    if _debank_session is not None and not _debank_session.closed:
        try:
            await _debank_session.close()
        except Exception as exc:  # pragma: no cover — best-effort shutdown
            logger.warning("Error closing DeBank session: %s", exc)
    if _polymarket_session is not None and not _polymarket_session.closed:
        try:
            await _polymarket_session.close()
        except Exception as exc:  # pragma: no cover — best-effort shutdown
            logger.warning("Error closing Polymarket session: %s", exc)
    if _goplus_session is not None and not _goplus_session.closed:
        try:
            await _goplus_session.close()
        except Exception as exc:  # pragma: no cover — best-effort shutdown
            logger.warning("Error closing GoPlus session: %s", exc)
    _coingecko_session = None
    _defillama_session = None
    _debank_session = None
    _polymarket_session = None
    _goplus_session = None
