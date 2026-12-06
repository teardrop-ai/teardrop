# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""MCP Streamable-HTTP session pool with SSRF-pinned outbound connections."""

from __future__ import annotations

import asyncio
import time
from contextlib import AsyncExitStack
from typing import Any

from mcp_client.base import (
    OrgMcpServer,
    _decrypt_token,
    _get_pool,
    _record_event,
    logger,
)
from teardrop.config import get_settings


class _PooledSession:
    """A cached ClientSession plus the owner task that owns its cancel scopes."""

    __slots__ = ("session", "stop", "owner", "expires_at")

    def __init__(
        self,
        session: Any,
        stop: asyncio.Event,
        owner: asyncio.Task[Any],
        expires_at: float,
    ) -> None:
        self.session = session
        self.stop = stop  # set by the pool to tell the owner to close the session
        self.owner = owner
        self.expires_at = expires_at


_sessions: dict[str, _PooledSession] = {}
# Key: server_id → pooled entry; only the owner task touches the session's scopes.


def _ssrf_safe_mcp_http_client(
    headers: dict[str, str] | None = None,
    timeout: Any = None,
) -> Any:
    """Build an httpx2 client that pins every connection to SSRF-safe IPs.

    Re-validates and pins every connection (including redirects) to an IP that
    passed the SSRF blocklist, closing the DNS-rebinding TOCTOU window for
    outbound MCP traffic.
    """
    import httpx2

    from tools.definitions.http_fetch import make_ssrf_safe_httpx2_transport

    kwargs: dict[str, Any] = {
        "follow_redirects": True,
        "transport": make_ssrf_safe_httpx2_transport(),
    }
    if timeout is not None:
        kwargs["timeout"] = timeout
    if headers is not None:
        kwargs["headers"] = headers
    return httpx2.AsyncClient(**kwargs)


def _drop_self(server_id: str) -> None:
    """Remove this server's pool entry if it still belongs to this owner task."""
    entry = _sessions.get(server_id)
    if entry is not None and entry.owner is asyncio.current_task():
        _sessions.pop(server_id, None)


async def _session_owner(
    server: OrgMcpServer,
    headers: dict[str, str],
    stop: asyncio.Event,
    ready: asyncio.Future,
) -> None:
    """Own one pooled MCP session for its whole lifetime.

    The streamable-HTTP transport and ClientSession enter anyio task groups
    whose cancel scopes are bound to the task that entered them. Running the
    whole lifetime in this dedicated task keeps those scopes exit-able
    (same task, LIFO): request tasks only await the returned session and
    never inherit scopes, and the pool signals ``stop`` instead of closing
    the stack from a foreign task. Never raises — failures travel through
    ``ready``.
    """
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    connect_timeout = float(get_settings().mcp_client_connect_timeout_seconds)
    exit_stack = AsyncExitStack()
    try:
        http_client = await exit_stack.enter_async_context(
            _ssrf_safe_mcp_http_client(
                headers=headers or None,
                timeout=httpx2.Timeout(connect_timeout, read=300.0),
            )
        )
        transport = await exit_stack.enter_async_context(
            streamable_http_client(
                url=server.url,
                http_client=http_client,
            )
        )
        read_stream, write_stream = transport
        session = await exit_stack.enter_async_context(ClientSession(read_stream, write_stream))
        # Wait for initialization. We use a generous timeout here to avoid flaky CI connections.
        await asyncio.wait_for(session.initialize(), timeout=connect_timeout)
    except BaseException as exc:
        # Unwind with the propagating exception so anyio can absorb its own
        # cancellation and surface the child task's real failure (a transport
        # child dying — connection refused/reset — cancels this task inside
        # session.initialize()). A bare aclose() would skip that absorption
        # and let the raw cancellation escape to the ASGI layer as an
        # unhandled ExceptionGroup.
        try:
            await exit_stack.__aexit__(type(exc), exc, exc.__traceback__)
        except BaseException as close_exc:
            exc = close_exc
        if isinstance(exc, Exception):
            await _record_event(
                server.org_id,
                server.id,
                server.name,
                "connection_failed",
                detail=str(exc)[:200],
            )
        if not ready.done():
            ready.set_exception(
                exc if isinstance(exc, Exception) else RuntimeError("MCP session setup was aborted by cancellation")
            )
        return

    if not ready.done():
        ready.set_result(session)
    try:
        await stop.wait()
    except BaseException as exc:
        # A transport child died after setup, cancelling this task; unwind
        # the same way so the cancellation is absorbed here, not by callers.
        try:
            await exit_stack.__aexit__(type(exc), exc, exc.__traceback__)
        except Exception:
            logger.debug("Error closing MCP session %s", server.id, exc_info=True)
        _drop_self(server.id)
        return
    try:
        await exit_stack.aclose()
    except Exception:
        logger.debug("Error closing MCP session %s", server.id, exc_info=True)
    _drop_self(server.id)


class _SessionPool:
    """Manages cached Streamable-HTTP MCP sessions per server."""

    async def _build_auth_headers(self, server: OrgMcpServer) -> dict[str, str]:
        headers: dict[str, str] = {}
        if not server.has_auth:
            return headers

        pool = _get_pool()
        row = await pool.fetchrow(
            "SELECT auth_type, auth_token_enc, auth_header_name FROM org_mcp_servers WHERE id = $1",
            server.id,
        )
        if row and row["auth_token_enc"]:
            token = _decrypt_token(row["auth_token_enc"])
            if row["auth_type"] == "bearer":
                headers["Authorization"] = f"Bearer {token}"
            elif row["auth_type"] == "header" and row["auth_header_name"]:
                headers[row["auth_header_name"]] = token
        return headers

    async def get_or_create(self, server: OrgMcpServer) -> Any:
        """Return a cached MCP ClientSession or create a new one."""
        settings = get_settings()
        now = time.monotonic()

        cached = _sessions.get(server.id)
        if cached is not None:
            if now < cached.expires_at:
                return cached.session
            await self.evict(server.id)

        headers = await self._build_auth_headers(server)
        stop = asyncio.Event()
        ready: asyncio.Future = asyncio.get_running_loop().create_future()
        owner = asyncio.create_task(_session_owner(server, headers, stop, ready))
        try:
            session = await ready
        except BaseException:
            # Ensure the owner never ends with an unretrieved future
            # exception, and tell it to close a session we can no longer use.
            if ready.done() and not ready.cancelled():
                ready.exception()
            else:
                ready.cancel()
            stop.set()
            raise

        # Another request may have pooled a session while this one connected.
        winner = _sessions.get(server.id)
        if winner is not None and time.monotonic() < winner.expires_at:
            stop.set()
            return winner.session
        if winner is not None:
            await self.evict(server.id)
            again = _sessions.get(server.id)
            if again is not None and time.monotonic() < again.expires_at:
                stop.set()
                return again.session

        ttl = settings.mcp_client_tool_cache_ttl_seconds
        _sessions[server.id] = _PooledSession(session, stop, owner, time.monotonic() + ttl)
        await _record_event(server.org_id, server.id, server.name, "connected")
        return session

    async def evict(self, server_id: str) -> None:
        """Stop and remove a pooled session (its owner task closes its scopes)."""
        entry = _sessions.pop(server_id, None)
        if entry is not None:
            entry.stop.set()
            try:
                await entry.owner
            except Exception:
                logger.debug("Error closing MCP session %s", server_id, exc_info=True)

    async def close_all(self) -> None:
        """Close all cached sessions."""
        server_ids = list(_sessions.keys())
        for sid in server_ids:
            await self.evict(sid)
        logger.info("All MCP client sessions closed (%d)", len(server_ids))


_session_pool: _SessionPool | None = None


def _get_session_pool() -> _SessionPool:
    global _session_pool
    if _session_pool is None:
        _session_pool = _SessionPool()
    return _session_pool


async def _get_or_create_session(server: OrgMcpServer) -> Any:
    """Return a cached MCP ClientSession or create a new one.

    Uses Streamable HTTP transport with optional auth headers.
    """
    return await _get_session_pool().get_or_create(server)


async def _evict_session(server_id: str) -> None:
    """Close and remove a cached session."""
    await _get_session_pool().evict(server_id)


async def _close_all_sessions() -> None:
    """Close all cached MCP sessions.  Called during shutdown."""
    await _get_session_pool().close_all()
