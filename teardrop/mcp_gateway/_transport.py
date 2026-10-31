# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""MCP transport plumbing: bare-mount path normalizer, JSON-RPC parsing/errors, bounded Sentry request tags."""

from __future__ import annotations

import json
import logging

import sentry_sdk
from mcp.server.streamable_http_manager import HANDSHAKE_PROTOCOL_VERSIONS
from mcp.types import LATEST_PROTOCOL_VERSION
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

_MCP_PREFIX = "/tools/mcp"
_JSONRPC_MESSAGE_KEYS = frozenset({"method", "result", "error"})


class MCPPathNormalizer:
    """Normalize the bare MCP mount path without using BaseHTTPMiddleware."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path") == _MCP_PREFIX:
            scope = dict(scope)
            scope["path"] = f"{_MCP_PREFIX}/"
            scope["raw_path"] = f"{_MCP_PREFIX}/".encode("utf-8")
        await self.app(scope, receive, send)


def _jsonrpc_error(req_id: int | str | None, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _listing_source_tag(request: Request) -> str | None:
    from teardrop.funnel_counters import SOURCE_QUERY_PARAM

    # Attribution telemetry runs on the billing path, so a malformed scope must never raise.
    try:
        return request.query_params.get(SOURCE_QUERY_PARAM)
    except Exception:
        return None


# Bounded Sentry tag vocabularies: client-controlled values outside these sets collapse to "other".
_SENTRY_RPC_METHODS = frozenset(
    {
        "initialize",
        "server/discover",
        "ping",
        "tools/list",
        "resources/list",
        "resources/templates/list",
        "prompts/list",
        "subscriptions/listen",
        "completion/complete",
        "logging/setLevel",
        "ai.smithery/events/list",
    }
)
_SENTRY_HTTP_METHODS = frozenset({"GET", "DELETE", "HEAD", "OPTIONS"})
_SENTRY_PROTOCOL_VERSIONS = frozenset({*HANDSHAKE_PROTOCOL_VERSIONS, LATEST_PROTOCOL_VERSION})


def _tag_discovery_request(request: Request, rpc_method: object, rpc_params: object, *, is_anonymous: bool) -> None:
    """Tag the per-request Sentry isolation scope with bounded MCP routing signals. Never raises."""
    try:
        from teardrop.funnel_counters import mcp_client_bucket, mcp_client_name

        if rpc_method is None or rpc_method == "":
            method_tag = request.method if request.method in _SENTRY_HTTP_METHODS else "none"
        elif rpc_method in _SENTRY_RPC_METHODS:
            method_tag = rpc_method
        elif isinstance(rpc_method, str) and rpc_method.startswith("notifications/"):
            method_tag = "notification"
        else:
            method_tag = "other"
        version = request.headers.get("mcp-protocol-version")
        if version is None:
            version_tag = "none"
        else:
            version_tag = version if version in _SENTRY_PROTOCOL_VERSIONS else "other"
        sentry_sdk.set_tags(
            {
                "mcp.rpc_method": method_tag,
                "mcp.protocol_version": version_tag,
                "mcp.accept_sse": "text/event-stream" in request.headers.get("accept", "").lower(),
                "mcp.anonymous": is_anonymous,
                "mcp.client": mcp_client_bucket(mcp_client_name(rpc_params)),
            }
        )
    except Exception:
        logger.debug("sentry discovery tagging failed", exc_info=True)


def _tool_call_name(data: dict) -> str | None:
    params = data.get("params")
    name = params.get("name") if isinstance(params, dict) else None
    return name if isinstance(name, str) and name else None


async def _read_jsonrpc(request: Request) -> dict:
    try:
        data = json.loads(await request.body())
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}
