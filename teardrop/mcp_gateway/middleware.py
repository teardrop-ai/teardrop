# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""MCPGatewayMiddleware: /tools/mcp dispatch (public-discovery gate -> auth -> billing gate -> call -> settle),
JWT authentication, and per-org rate limiting. Payment and settlement live in mixins.
"""

from __future__ import annotations

import json
import logging

import jwt
import sentry_sdk
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from teardrop.auth import decode_access_token, is_machine_credential_revoked
from teardrop.config import get_settings
from teardrop.mcp_gateway._abuse import _anonymous_failure_budget, _anonymous_ip_limit, _record_unbilled_failure, _request_ip
from teardrop.mcp_gateway._payment_gate import _PaymentGateMixin
from teardrop.mcp_gateway._payments import _bearer_required, _is_community_tool, _wants_mcp_payment_signal
from teardrop.mcp_gateway._settlement import _SettlementMixin
from teardrop.mcp_gateway._transport import (
    _JSONRPC_MESSAGE_KEYS,
    _MCP_PREFIX,
    _jsonrpc_error,
    _listing_source_tag,
    _read_jsonrpc,
    _tag_discovery_request,
    _tool_call_name,
)

logger = logging.getLogger(__name__)


class MCPGatewayMiddleware(_PaymentGateMixin, _SettlementMixin, BaseHTTPMiddleware):
    """Auth + billing + x402 gateway for the MCP endpoint."""

    def __init__(self, app, *, mounted: bool = False):  # noqa: ANN001
        super().__init__(app)
        self._mounted = mounted

    @staticmethod
    def _smithery_events_list_response(req_id: int | str | None) -> JSONResponse:
        return JSONResponse(
            content={
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"events": []},
            }
        )

    async def dispatch(self, request: Request, call_next):  # noqa: ANN001
        # MCPServer is mounted at /tools/mcp and serves its root at "/".
        # Normalizing the bare mount path avoids FastAPI falling through to
        # /tools/{tool_id} and returning a method-mismatch 405.
        if self._mounted:
            request.scope["path"] = "/"
            request.scope["raw_path"] = b"/"
        elif request.scope.get("path") == _MCP_PREFIX:
            request.scope["path"] = f"{_MCP_PREFIX}/"
            request.scope["raw_path"] = f"{_MCP_PREFIX}/".encode("utf-8")

        # Only intercept MCP requests.
        if not self._mounted and not request.url.path.startswith(_MCP_PREFIX):
            return await call_next(request)

        settings = get_settings()

        # ── Public Discovery Gate ──────────────────────────────────────────────────
        rpc_id: int | str | None = None
        discovery_response: JSONResponse | None = None
        is_public_discovery = False
        is_payment_probe = False
        if request.method != "POST":
            if (
                request.method == "GET"
                and "text/event-stream" not in request.headers.get("accept", "").lower()
                and settings.mcp_auth_enabled
                and settings.mcp_x402_enabled
                and self._extract_bearer(request) is None
            ):
                # Only SSE-capable MCP clients can use GET; crawlers probing the paid resource get its 402, not the SDK's 406.
                is_payment_probe = True
            else:
                is_public_discovery = True
        else:
            try:
                # Sniff JSON-RPC method safely; Starlette caches body in request._body
                body = await request.body()
                data = json.loads(body) if body.strip() else {}
                rpc_id = data.get("id")
                method = data.get("method", "")
                if method:
                    # 2026-07-28 envelope share (incl. tools/call) — feeds the modern-client tripwire.
                    from teardrop.funnel_counters import (
                        MCP_PROTOCOL_VERSION_META_KEY,
                        SURFACE_MCP_MODERN_ENVELOPE,
                        SURFACE_MCP_REQUEST,
                        is_bot_client,
                        mcp_call_client_surface,
                        mcp_client_name,
                        record_discovery_hit,
                        record_discovery_hit_if_not_bot,
                    )

                    sniff_params = data.get("params")
                    client_name = mcp_client_name(sniff_params)
                    is_bot = is_bot_client(request.headers.get("user-agent"), client_name=client_name)
                    record_discovery_hit_if_not_bot(SURFACE_MCP_REQUEST, is_bot)
                    sniff_meta = sniff_params.get("_meta") if isinstance(sniff_params, dict) else None
                    if isinstance(sniff_meta, dict) and MCP_PROTOCOL_VERSION_META_KEY in sniff_meta:
                        record_discovery_hit_if_not_bot(SURFACE_MCP_MODERN_ENVELOPE, is_bot)
                    if method == "tools/call":
                        # Stateless clients may never handshake; attribute each call by its _meta clientInfo.
                        call_client = client_name
                        if call_client is not None:
                            record_discovery_hit(mcp_call_client_surface(call_client))
                if method == "ai.smithery/events/list":
                    discovery_response = self._smithery_events_list_response(rpc_id)
                    is_public_discovery = True
                elif (
                    not (_JSONRPC_MESSAGE_KEYS & data.keys())
                    and settings.mcp_auth_enabled
                    and settings.mcp_x402_enabled
                    and self._extract_bearer(request) is None
                ):
                    # A non-JSON-RPC POST (e.g. the Bazaar validator's empty probe) gets the paid resource's 402.
                    is_payment_probe = True
                # Gate only execution (tools/call). Handshakes/listing/notifications are public.
                elif method != "tools/call":
                    is_public_discovery = True
            except Exception:
                is_public_discovery = True

        if is_payment_probe:
            limited = await _anonymous_ip_limit(request)
            if limited is not None:
                return limited
            return await self._payment_probe_challenge(request)

        if is_public_discovery:
            limited = await _anonymous_ip_limit(request)
            if limited is not None:
                return limited

            from teardrop.funnel_counters import (
                SURFACE_MCP_INITIALIZE_PREFIX,
                SURFACE_TOOLS_LIST,
                SURFACE_TOOLS_LIST_ANON,
                SURFACE_TOOLS_LIST_ANON_SRC_PREFIX,
                is_bot_client,
                is_indexer_ip,
                mark_indexer_ip,
                mcp_client_name,
                mcp_initialize_surface,
                record_discovery_hit,
                record_discovery_hit_if_not_bot,
                record_source_hit,
                tools_list_anon_client_surface,
            )

            try:
                rpc = json.loads(body or b"{}")
            except Exception:
                rpc = None
            rpc_method = rpc.get("method") if isinstance(rpc, dict) else None
            rpc_params = rpc.get("params") if isinstance(rpc, dict) else None
            is_tools_list = rpc_method == "tools/list"
            is_anonymous = self._extract_bearer(request) is None
            if is_tools_list:
                user_agent = request.headers.get("user-agent")
                client_name = mcp_client_name(rpc_params)
                if is_anonymous:
                    list_surface = tools_list_anon_client_surface(
                        user_agent,
                        _wants_mcp_payment_signal(request),
                        client_name=client_name,
                        flagged=await is_indexer_ip(_request_ip(request)),
                    )
                    is_bot = list_surface.endswith(":bot")
                    record_discovery_hit_if_not_bot(SURFACE_TOOLS_LIST, is_bot)
                    record_discovery_hit_if_not_bot(SURFACE_TOOLS_LIST_ANON, is_bot)
                    record_discovery_hit(list_surface)
                    record_source_hit(SURFACE_TOOLS_LIST_ANON_SRC_PREFIX, _listing_source_tag(request), list_surface)
                else:
                    is_bot = is_bot_client(user_agent, client_name=client_name)
                    record_discovery_hit_if_not_bot(SURFACE_TOOLS_LIST, is_bot)
            elif rpc_method in ("initialize", "server/discover"):
                # Modern clients replace initialize with server/discover and put clientInfo in params._meta.
                client_name = mcp_client_name(rpc_params)
                is_bot = is_bot_client(request.headers.get("user-agent"), client_name=client_name)
                initialize_surface = SURFACE_MCP_INITIALIZE_PREFIX + "bot" if is_bot else mcp_initialize_surface(client_name)
                record_discovery_hit(initialize_surface)
                if initialize_surface == SURFACE_MCP_INITIALIZE_PREFIX + "bot":
                    await mark_indexer_ip(_request_ip(request))

            request.state.mcp_org_id = None
            request.state.mcp_auth_method = ""
            if discovery_response is not None:
                return discovery_response
            _tag_discovery_request(request, rpc_method, rpc_params, is_anonymous=is_anonymous)
            try:
                response = await call_next(request)
            except RuntimeError as exc:
                # Starlette raises this when the MCP app ends without a response; record whether the client left.
                if str(exc) == "No response returned.":
                    try:
                        sentry_sdk.set_tag("mcp.client_disconnected", await request.is_disconnected())
                    except Exception:
                        logger.debug("sentry disconnect probe failed", exc_info=True)
                raise
            if is_tools_list and is_anonymous:
                # Community tools are Bearer + credit only, so anonymous (x402) callers never see them.
                return await self._without_community_tools(response)
            return response

        # ── Phase 0: anonymous unbilled-failure budget (build order §3.1) ──
        # MPP credentials are prepaid on-chain; a 429 here could outlast the Challenge and strand
        # the payment, so their budget check runs inside _handle_x402_auth only for unpaid paths.
        if method == "tools/call" and self._is_anonymous(request) and not self._carries_mpp_credential(request, data):
            budget_response = await _anonymous_failure_budget(request, rpc_id)
            if budget_response is not None:
                return budget_response

        # ── Phase 1: JWT auth (or x402 fallback) ──────────────────────────
        auth_response = await self._authenticate(request, settings)
        if auth_response is not None:
            return auth_response

        # ── Phase 1.5: per-org aggregate rate limit ───────────────────────
        rate_limit_response = await self._enforce_org_rate_limit(request, settings)
        if rate_limit_response is not None:
            return rate_limit_response

        # ── Phase 2: credit billing gate ──────────────────────────────────
        pending_debit = await self._billing_gate(request)
        if isinstance(pending_debit, Response):
            return pending_debit
        if pending_debit is None and getattr(request.state, "x402_billing", None) is not None:
            # A verified x402 payment must never execute without a settlement path.
            logger.error("x402 MCP payment verified but billing gate is inactive; rejecting call")
            await self._release_payment_claim(request)
            return JSONResponse(
                status_code=503,
                content=_jsonrpc_error(rpc_id, -32603, "Paid MCP execution is temporarily unavailable."),
            )
        if pending_debit is None and _is_community_tool(_tool_call_name(await _read_jsonrpc(request))):
            # Community tools never run unbilled, whatever the auth/billing flags say.
            if not settings.mcp_billing_enabled:
                return JSONResponse(
                    status_code=503,
                    content=_jsonrpc_error(rpc_id, -32603, "Paid MCP execution is temporarily unavailable."),
                )
            return _bearer_required(rpc_id)

        # ── Forward to MCPServer ──────────────────────────────────────────
        try:
            response = await call_next(request)
        except Exception:
            await self._release_x402_reservation(request)
            raise

        # ── Post-response: settle billing ─────────────────────────────────
        if response.status_code == 200 and pending_debit is not None:
            execution_failed = await self._response_indicates_failure(response)
            response = await self._settle_billing(request, pending_debit, response, execution_failed=execution_failed)
        elif pending_debit is not None:
            await self._release_x402_reservation(request)
        elif response.status_code == 200 and self._is_anonymous(request):
            # Phase 0 population with no settlement path (free/allowlisted tools,
            # billing disabled): count failed executions against the IP budget.
            # Settle-path failures never reach this branch (pending_debit is not
            # None above), so nothing here double-counts what _settle_billing
            # already recorded; JWT-authenticated callers are not anonymous.
            if await self._response_indicates_failure(response):
                await _record_unbilled_failure(request)

        return response

    @staticmethod
    async def _response_indicates_failure(response: Response) -> bool:
        """Buffer the response body and check for JSON-RPC ``isError: true``.

        Returns True if the body is parseable JSON-RPC with an error result so
        the caller can skip the credit debit.  On any parse failure the
        function returns False (defaults to billing — preserves original
        behaviour for unfamiliar response shapes).

        Side-effect: drains and replaces ``response.body_iterator`` with a
        replay iterator so the caller can still stream the body to the
        client.  Safe for both ``Response`` and ``StreamingResponse``.
        """
        try:
            chunks: list[bytes] = []
            async for chunk in response.body_iterator:  # type: ignore[attr-defined]
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8")
                chunks.append(chunk)
            body = b"".join(chunks)

            async def _replay():
                yield body

            response.body_iterator = _replay()  # type: ignore[attr-defined]

            if not body:
                return False
            data = json.loads(body)
            # json_response mode returns JSON-RPC errors (e.g. invalid params) as HTTP 200.
            if isinstance(data, dict) and "error" in data:
                return True
            # JSON-RPC tools/call result is {"result": {"isError": true|false, ...}}
            result = data.get("result") if isinstance(data, dict) else None
            if isinstance(result, dict) and result.get("isError") is True:
                return True
        except Exception:
            return False
        return False

    @staticmethod
    async def _without_community_tools(response: Response) -> Response:
        if response.status_code != 200:
            return response
        chunks: list[bytes] = []
        async for chunk in response.body_iterator:  # type: ignore[attr-defined]
            chunks.append(chunk.encode("utf-8") if isinstance(chunk, str) else chunk)
        body = b"".join(chunks)
        try:
            data = json.loads(body)
            data["result"]["tools"] = [tool for tool in data["result"]["tools"] if not _is_community_tool(tool.get("name"))]
            body = json.dumps(data).encode("utf-8")
        except (ValueError, KeyError, TypeError, AttributeError):
            logger.debug("MCP tools/list response left unfiltered", exc_info=True)
        headers = {key: value for key, value in response.headers.items() if key.lower() != "content-length"}
        return Response(content=body, status_code=response.status_code, headers=headers)

    # ── Helpers ───────────────────────────────────────────────────────────────

    async def _authenticate(self, request: Request, settings) -> Response | None:
        """Phase 1: JWT auth gate with optional x402 payment fallback.

        Sets ``request.state.mcp_org_id`` and ``request.state.mcp_auth_method``
        on success. Returns a Response on failure, or None to proceed.
        """
        token = self._extract_bearer(request)

        if token:
            try:
                payload = decode_access_token(token, audience=settings.mcp_auth_audience or None)
            except jwt.ExpiredSignatureError:
                return Response(
                    status_code=401,
                    headers={
                        "WWW-Authenticate": 'Bearer realm="teardrop-mcp", error="token_expired"',
                    },
                )
            except jwt.InvalidAudienceError:
                return Response(
                    status_code=401,
                    headers={
                        "WWW-Authenticate": 'Bearer realm="teardrop-mcp", error="invalid_audience"',
                    },
                )
            except jwt.InvalidTokenError:
                return Response(
                    status_code=401,
                    headers={
                        "WWW-Authenticate": 'Bearer realm="teardrop-mcp", error="invalid_token"',
                    },
                )

            if await is_machine_credential_revoked(payload):
                return Response(
                    status_code=403,
                    headers={
                        "WWW-Authenticate": 'Bearer realm="teardrop-mcp", error="credential_disabled"',
                    },
                )

            request.state.mcp_org_id = payload.get("org_id", "")
            request.state.mcp_auth_method = payload.get("auth_method", "")
            request.state.mcp_principal_id = payload.get("sub", "")
            return None

        if settings.mcp_auth_enabled:
            # No Bearer token and auth is required.
            # Phase 3: check for x402 payment header as fallback.
            if settings.mcp_x402_enabled:
                return await self._handle_x402_auth(request)
            return Response(
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="teardrop-mcp"'},
            )

        # Auth disabled — pass through with empty state.
        request.state.mcp_org_id = None
        request.state.mcp_auth_method = ""
        return None

    async def _enforce_org_rate_limit(self, request: Request, settings) -> Response | None:
        """Phase 1.5: per-org aggregate rate limit (skipped for x402/anonymous)."""
        mcp_org_id = getattr(request.state, "mcp_org_id", None)
        if not mcp_org_id:
            return None

        from teardrop.rate_limit import _check_rate_limit  # lazy import — avoids circular dep at module level

        org_allowed, org_remaining, org_reset_at = await _check_rate_limit(
            f"mcp:org:{mcp_org_id}", settings.rate_limit_org_mcp_rpm
        )
        if org_allowed:
            return None

        return JSONResponse(
            status_code=429,
            content={
                "error": "Organization MCP rate limit exceeded. Please slow down.",
                "code": -32029,
            },
            headers={
                "X-RateLimit-Limit": str(settings.rate_limit_org_mcp_rpm),
                "X-RateLimit-Remaining": str(org_remaining),
                "X-RateLimit-Reset": str(org_reset_at),
                "Retry-After": "60",
                "X-RateLimit-Scope": "org",
            },
        )

    @staticmethod
    def _extract_bearer(request: Request) -> str | None:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return None

    @staticmethod
    def _is_anonymous(request: Request) -> bool:
        """True when the request carries no usable Bearer credential.

        Shares ``_extract_bearer``'s truthiness semantics with
        ``_authenticate`` so an empty ``Bearer `` header counts as anonymous
        for both the Phase 0 gate and the unbilled-failure recorder.
        """
        return not MCPGatewayMiddleware._extract_bearer(request)
