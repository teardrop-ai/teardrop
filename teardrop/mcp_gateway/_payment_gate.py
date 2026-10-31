# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Pre-call payment gate mixin for MCPGatewayMiddleware: x402/MPP authentication,
402 challenges, tool cost resolution, and the credit/x402 billing gate.

Static methods that name MCPGatewayMiddleware import it at call time because it subclasses this mixin.
"""

from __future__ import annotations

import json
import logging
import uuid

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from teardrop.config import get_settings
from teardrop.mcp_gateway._abuse import _anonymous_failure_budget, _anonymous_ip_limit, _payer_failure_budget, _request_ip
from teardrop.mcp_gateway._bazaar import _MCP_BAZAAR_INPUT_EXAMPLE, _mcp_402_extensions, _mcp_402_resource
from teardrop.mcp_gateway._payments import (
    _ANON_FREE_TOOLS,
    _MPP_MALFORMED_CODE,
    _MPP_VERIFY_FAILED_CODE,
    _bearer_required,
    _is_community_tool,
    _mcp_payment_required,
    _meta_payment_header,
    _mpp_credential,
    _mpp_error,
    _wants_mcp_payment_signal,
    _x402_payable,
)
from teardrop.mcp_gateway._transport import _jsonrpc_error, _listing_source_tag, _read_jsonrpc, _tool_call_name
from tools.registry import MCP_MAX_COST_META_KEY

logger = logging.getLogger(__name__)


class _PaymentGateMixin:
    """Pre-call payment gate for MCPGatewayMiddleware: x402/MPP auth, 402 challenges, credit/x402 billing gate."""

    @staticmethod
    def _meta_payment(request: Request) -> str | None:
        payment = getattr(request.state, "mcp_x402_payment", None)
        return payment if isinstance(payment, str) and payment else None

    @staticmethod
    def _payment_header(request: Request) -> str | None:
        from teardrop.mcp_gateway.middleware import MCPGatewayMiddleware

        return (
            request.headers.get("payment-signature")
            or request.headers.get("x-payment")
            or MCPGatewayMiddleware._meta_payment(request)
        )

    @staticmethod
    async def _release_x402_reservation(request: Request) -> None:
        from teardrop.mcp_gateway.middleware import MCPGatewayMiddleware

        billing = getattr(request.state, "x402_billing", None)
        if billing is not None and getattr(billing, "billing_method", "x402") == "mpp":
            # Never free an mpp tx-hash claim: releasing would let the same
            # on-chain payment replay (expiry bounds it; the claim closes it).
            request.state.mcp_x402_reserved = False
            return
        if getattr(request.state, "mcp_x402_reserved", False) is not True:
            return
        payment_header = MCPGatewayMiddleware._payment_header(request)
        if payment_header:
            from billing import release_payment_nonce

            try:
                await release_payment_nonce(payment_header)
            except Exception:
                logger.warning("x402 MCP reservation release failed", exc_info=True)
        request.state.mcp_x402_reserved = False

    @staticmethod
    async def _release_payment_claim(request: Request) -> None:
        """Release the x402 replay nonce — never an MPP claim.

        ``release_payment_nonce`` is scheme-blind: on an ``mpp:<tx>`` key it
        would delete the durable replay claim and let a consumed on-chain
        payment execute again, so every rejection path routes through here.
        """
        from teardrop.mcp_gateway.middleware import MCPGatewayMiddleware

        billing = getattr(request.state, "x402_billing", None)
        if billing is not None and getattr(billing, "billing_method", "x402") == "mpp":
            return
        payment_header = MCPGatewayMiddleware._payment_header(request)
        if not payment_header:
            return
        from billing import release_payment_nonce

        await release_payment_nonce(payment_header)

    async def _handle_x402_auth(self, request: Request) -> Response | None:
        """Handle x402 auth for unauthenticated callers.

        Accepts payment from HTTP headers or the x402 MCP transport's
        ``params._meta["x402/payment"]``. Returns a payment-required Response on
        failure, or None on success (sets state).
        """
        from billing import verify_payment
        from teardrop.funnel_counters import (
            SURFACE_MCP_402_ANON_SRC_PREFIX,
            SURFACE_MCP_402_CHALLENGE,
            SURFACE_MCP_402_NO_PAYMENT,
            SURFACE_MCP_402_PAYMENT_INVALID,
            SURFACE_TOOLS_CALL_FREE_ANON,
            SURFACE_TOOLS_CALL_FREE_ANON_SRC_PREFIX,
            anon_challenge_client_surface,
            free_anon_tool_surface,
            is_indexer_ip,
            mcp_client_name,
            record_discovery_hit,
            record_discovery_hit_if_not_bot,
            record_source_hit,
            tools_call_free_anon_client_surface,
        )

        data = await _read_jsonrpc(request)
        tool_name = _tool_call_name(data)
        if not _x402_payable(tool_name):
            return _bearer_required(data.get("id"))
        # Phase 0 skipped MPP-bearing calls; re-apply the IP failure budget wherever they end up unpaid.
        mpp_bypassed_budget = self._carries_mpp_credential(request, data)
        if tool_name in _ANON_FREE_TOOLS:
            try:
                is_free = await self._resolve_tool_cost(tool_name) == 0
            except Exception:
                logger.warning("x402 MCP tool pricing unavailable", exc_info=True)
                return JSONResponse(
                    status_code=503,
                    content=_jsonrpc_error(data.get("id"), -32603, "Paid MCP pricing is temporarily unavailable."),
                )
            if is_free:
                if mpp_bypassed_budget:
                    budget_response = await _anonymous_failure_budget(request, data.get("id"))
                    if budget_response is not None:
                        return budget_response
                limited = await _anonymous_ip_limit(request)
                if limited is not None:
                    return limited
                free_surface = tools_call_free_anon_client_surface(
                    request.headers.get("user-agent"),
                    _wants_mcp_payment_signal(request),
                    client_name=mcp_client_name(data.get("params")),
                    flagged=await is_indexer_ip(_request_ip(request)),
                )
                record_discovery_hit_if_not_bot(SURFACE_TOOLS_CALL_FREE_ANON, free_surface.endswith(":bot"))
                record_discovery_hit(free_surface)
                record_discovery_hit_if_not_bot(free_anon_tool_surface(tool_name), free_surface.endswith(":bot"))
                record_source_hit(SURFACE_TOOLS_CALL_FREE_ANON_SRC_PREFIX, _listing_source_tag(request), free_surface)
                request.state.mcp_org_id = None
                request.state.mcp_auth_method = ""
                return None

        # PaymentScheme seam: an MPP charge credential routes to the MPP verifier;
        # absent credential (or MPP unconfigured) keeps the x402 rail byte-for-byte.
        if mpp_bypassed_budget:
            mpp_response = await self._handle_mpp_auth(request, data)
            if mpp_response is not None:
                return mpp_response
            if getattr(getattr(request.state, "x402_billing", None), "billing_method", "") == "mpp":
                # Verified and claimed: dispatch with MPP state intact. Falling through would hand
                # the call to verify_payment and reject a payment already final on-chain.
                return None
            # None → zero-priced tool; continue on x402 (flat-requirement challenge).
            budget_response = await _anonymous_failure_budget(request, data.get("id"))
            if budget_response is not None:
                return budget_response

        payment_header = self._payment_header(request)
        if not payment_header:
            payment_header = _meta_payment_header(data)
            if payment_header:
                request.state.mcp_x402_payment = payment_header
        mcp_signal = self._meta_payment(request) is not None or _wants_mcp_payment_signal(request)
        try:
            requirements = await self._x402_tool_requirements(data)
        except Exception:
            logger.warning("x402 MCP tool pricing unavailable", exc_info=True)
            return JSONResponse(
                status_code=503,
                content=_jsonrpc_error(data.get("id"), -32603, "Paid MCP pricing is temporarily unavailable."),
            )
        response_kwargs = {
            "resource": _mcp_402_resource(request, _tool_call_name(data)),
            "extensions": _mcp_402_extensions(_tool_call_name(data)),
        }
        if requirements is not None:
            response_kwargs["requirements"] = requirements

        async def classify_challenger() -> str:
            return anon_challenge_client_surface(
                request.headers.get("user-agent"),
                mcp_signal,
                client_name=mcp_client_name(data.get("params")),
                flagged=await is_indexer_ip(_request_ip(request)),
            )

        def record_challenger(client_surface: str) -> None:
            record_discovery_hit(client_surface)
            record_source_hit(SURFACE_MCP_402_ANON_SRC_PREFIX, _listing_source_tag(request), client_surface)

        if not payment_header:
            client_surface = await classify_challenger()
            is_bot = client_surface.endswith(":bot")
            record_discovery_hit_if_not_bot(SURFACE_MCP_402_CHALLENGE, is_bot)
            record_discovery_hit_if_not_bot(SURFACE_MCP_402_NO_PAYMENT, is_bot)
            record_challenger(client_surface)
            return self._x402_challenge(data.get("id"), mcp_signal, response_kwargs, await self._mpp_offer(_tool_call_name(data)))

        billing = await verify_payment(payment_header, requirements)
        if not billing.verified:
            response_kwargs["error"] = billing.error
            client_surface = await classify_challenger()
            is_bot = client_surface.endswith(":bot")
            record_discovery_hit_if_not_bot(SURFACE_MCP_402_CHALLENGE, is_bot)
            record_discovery_hit_if_not_bot(SURFACE_MCP_402_PAYMENT_INVALID, is_bot)
            record_challenger(client_surface)
            return self._x402_challenge(data.get("id"), mcp_signal, response_kwargs)

        request.state.x402_billing = billing
        request.state.mcp_x402_challenge = (mcp_signal, response_kwargs)
        request.state.mcp_org_id = None
        request.state.mcp_auth_method = "x402"
        return None  # success — continue to billing / MCPServer

    @staticmethod
    def _carries_mpp_credential(request: Request, data: dict) -> bool:
        from billing.mpp import mpp_configured

        return mpp_configured(get_settings()) and _mpp_credential(request, data) is not None

    async def _mpp_offer(self, tool_name: str | None) -> dict | None:
        """MPP Challenge advertised next to the x402 challenge; None when MPP is off or the tool is free."""
        from billing.mpp import build_mpp_challenge, mpp_configured

        settings = get_settings()
        if tool_name is None or not mpp_configured(settings):
            return None
        try:
            cost = await self._resolve_tool_cost(tool_name)
        except Exception:
            # x402 already priced this call; a pricing blip only drops the optional MPP offer.
            logger.warning("MPP offer pricing unavailable", exc_info=True)
            return None
        return build_mpp_challenge(tool_cost_usdc=cost, settings=settings) if cost > 0 else None

    async def _handle_mpp_auth(self, request: Request, data: dict) -> Response | None:
        """Verify an MPP evm-charge ``hash`` credential (draft-evm-charge-00 §6.4).

        The transfer is final before execution, so there is no post-response
        settlement: success stashes a ``BillingResult`` with
        ``billing_method="mpp"`` for the billing gate and receipt attachment.
        Error mapping: malformed → ``-32602``; binding/expiry/replay/receipt
        mismatch → ``-32043`` with a replacement Challenge; store/RPC outage → 503.
        Returns None only for zero-priced tools (caller continues on x402).
        """
        from billing.mpp import build_mpp_challenge, verify_mpp_payment

        settings = get_settings()
        req_id = data.get("id")
        tool_name = _tool_call_name(data)
        try:
            tool_cost = await self._resolve_tool_cost(tool_name) if tool_name is not None else 0
        except Exception:
            logger.warning("MPP MCP tool pricing unavailable", exc_info=True)
            return JSONResponse(
                status_code=503,
                content=_jsonrpc_error(req_id, -32603, "Paid MCP pricing is temporarily unavailable."),
            )
        if tool_cost <= 0:
            return None

        credential = _mpp_credential(request, data)
        outcome = await verify_mpp_payment(credential, tool_cost_usdc=tool_cost, settings=settings)
        if outcome.status in ("malformed", "failed"):
            replacement = build_mpp_challenge(tool_cost_usdc=tool_cost, settings=settings)
            code = _MPP_MALFORMED_CODE if outcome.status == "malformed" else _MPP_VERIFY_FAILED_CODE
            return _mpp_error(
                req_id,
                code,
                outcome.message,
                data={"httpStatus": 402, "challenges": [replacement]},
                challenge=replacement,
            )
        if outcome.status != "ok":
            return JSONResponse(
                status_code=503,
                content=_jsonrpc_error(req_id, -32603, "Paid MCP execution is temporarily unavailable."),
            )

        from billing import BillingResult

        request.state.x402_billing = BillingResult(
            verified=True,
            settled=True,  # chain-confirmed during verification
            billing_method="mpp",
            payer=outcome.source,
            amount_usdc=tool_cost,
            tx_hash=outcome.tx_hash,
        )
        request.state.mcp_mpp_challenge_id = outcome.challenge_id
        request.state.mcp_org_id = None
        request.state.mcp_auth_method = "mpp"
        return None

    @staticmethod
    async def _resolve_tool_cost(tool_name: str) -> int:
        from billing import get_current_pricing, get_tool_pricing_overrides, resolve_tool_cost

        overrides = await get_tool_pricing_overrides()
        pricing = await get_current_pricing()
        default_cost = pricing.tool_call_cost if pricing else 0
        return await resolve_tool_cost(tool_name, overrides, default_cost, get_settings().marketplace_enabled)

    @classmethod
    async def _x402_tool_requirements(cls, data: dict) -> list | None:
        """Exact requirements priced at the called tool's cost, or the flat exact default."""
        from billing import build_exact_payment_requirements, get_payment_requirements

        tool_name = _tool_call_name(data)
        tool_cost = await cls._resolve_tool_cost(tool_name) if tool_name is not None else 0
        if tool_cost > 0:
            return build_exact_payment_requirements(tool_cost) or None
        # Never offer upto on MCP: it needs a one-time Permit2 approval most MCP payers lack.
        return [req for req in get_payment_requirements() if getattr(req, "scheme", "exact") == "exact"] or None

    @classmethod
    async def _payment_probe_challenge(cls, request: Request) -> Response:
        """HTTP 402 for an anonymous non-JSON-RPC POST or non-SSE GET, priced as the declared Bazaar example call."""
        try:
            requirements = await cls._x402_tool_requirements(_MCP_BAZAAR_INPUT_EXAMPLE)
        except Exception:
            logger.warning("x402 MCP probe pricing unavailable", exc_info=True)
            return JSONResponse(
                status_code=503,
                content=_jsonrpc_error(None, -32603, "Paid MCP pricing is temporarily unavailable."),
            )
        response_kwargs: dict = {"resource": _mcp_402_resource(request), "extensions": _mcp_402_extensions()}
        if requirements is not None:
            response_kwargs["requirements"] = requirements
        return cls._x402_challenge(None, False, response_kwargs)

    @staticmethod
    def _x402_settlement_failed(request: Request, req_id: int | str | None) -> Response:
        from teardrop.mcp_gateway.middleware import MCPGatewayMiddleware

        challenge = getattr(request.state, "mcp_x402_challenge", None)
        mcp_signal, response_kwargs = challenge if isinstance(challenge, tuple) else (True, {})
        return MCPGatewayMiddleware._x402_challenge(
            req_id,
            mcp_signal,
            {**response_kwargs, "error": "Payment settlement failed; the tool result was withheld."},
        )

    @staticmethod
    def _x402_challenge(
        req_id: int | str | None, mcp_signal: bool, response_kwargs: dict, mpp_challenge: dict | None = None
    ) -> Response:
        from billing import build_402_headers, build_402_response_body

        body = build_402_response_body(**response_kwargs)
        if mcp_signal:
            return _mcp_payment_required(req_id, body, mpp_challenge)
        headers = dict(build_402_headers(**response_kwargs))
        if mpp_challenge is not None:
            from billing.mpp import mpp_www_authenticate

            headers["WWW-Authenticate"] = mpp_www_authenticate(mpp_challenge)
        return JSONResponse(status_code=402, content=body, headers=headers)

    async def _billing_gate(self, request: Request) -> tuple | Response | None:
        """Pre-request billing gate for ``tools/call`` requests.

        Resolves the per-call tool cost for both rails, then routes by auth
        method:

        * x402 callers — return the pending tuple so the post-response hook can
          settle on-chain via ``settle_payment``. No credit verification
          applies (access is payment-gated, not org-gated).
        * credit callers — check community tool existence/ownership and the
          caller's optional ``teardrop/max_cost_usdc`` bound, then verify the
          org's credit balance before allowing execution.

        Returns:
            None — billing disabled or not a billable ``tools/call`` request.
            tuple(org_id, tool_cost, tool_name, req_id) — ready for post-settle.
                ``org_id`` is None for anonymous x402 callers.
            Response — billing rejected (wrong endpoint or insufficient credits).
        """
        settings = get_settings()
        if not settings.mcp_billing_enabled:
            return None

        org_id: str | None = getattr(request.state, "mcp_org_id", None)
        is_x402 = getattr(request.state, "x402_billing", None) is not None

        # Anonymous, non-x402 callers can't be billed on either rail.
        if not is_x402 and org_id is None:
            return None

        if request.method != "POST":
            return None

        # Read and cache body (Starlette will re-serve from _body).
        body = await request.body()

        try:
            data = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None

        method = data.get("method", "")
        if method != "tools/call":
            return None

        params = data.get("params", {})
        tool_name: str = params.get("name", "")
        req_id = data.get("id")

        if not tool_name:
            return None

        from billing import is_promotional_credit, verify_credit

        tool_cost = await self._resolve_tool_cost(tool_name)

        # x402 callers are billed via on-chain settlement after execution.
        # Credit verification is a credit-rail concept and does not apply to
        # anonymous per-call x402 payments.
        if is_x402:
            from billing import reserve_payer_spend

            x402_billing = request.state.x402_billing
            if getattr(x402_billing, "billing_method", "x402") == "mpp":
                # The transfer is final before execution: a cap or failure-budget refusal here would
                # keep the payer's money without service. Those x402 guards bound unsettled exposure.
                request.state.mcp_call_event_id = str(uuid.uuid4())
                return (org_id, int(x402_billing.amount_usdc), tool_name, req_id)
            authorized = int(getattr(getattr(x402_billing, "payment_requirements", None), "amount", 0) or 0)
            if getattr(x402_billing, "scheme", "exact") == "exact" and authorized > 0:
                # Exact settles the full authorized amount, so account for that, not the catalog price.
                tool_cost = authorized
            payer = getattr(x402_billing, "payer", "")
            payment_header = self._payment_header(request)
            if not isinstance(payer, str) or not payer.strip() or not payment_header:
                await self._release_payment_claim(request)
                return JSONResponse(
                    status_code=402,
                    content=_jsonrpc_error(req_id, -32000, "Verified payer identity is required."),
                )
            payer_budget = await _payer_failure_budget(payer, req_id)
            if payer_budget is not None:
                await self._release_payment_claim(request)
                return payer_budget
            reserved = await reserve_payer_spend(
                payment_header,
                payer,
                tool_cost,
                settings.x402_payer_daily_spend_limit_usdc,
            )
            if not reserved:
                await self._release_payment_claim(request)
                return JSONResponse(
                    status_code=429,
                    content=_jsonrpc_error(req_id, -32029, "Anonymous x402 payer daily spend limit reached."),
                    headers={"X-RateLimit-Scope": "x402-payer"},
                )
            request.state.mcp_x402_reserved = True
            request.state.mcp_call_event_id = str(uuid.uuid4())
            return (org_id, tool_cost, tool_name, req_id)

        # Verified-email promotional credit must not create author earnings
        # through a direct marketplace MCP call. Platform tools are not
        # author-owned and remain available on this rail.
        if settings.onboarding_credit_enabled and _is_community_tool(tool_name) and await is_promotional_credit(org_id):
            logger.info("mcp promotional credit blocked marketplace tool org_id=%s tool=%s", org_id, tool_name)
            return JSONResponse(
                status_code=403,
                content=_jsonrpc_error(
                    req_id,
                    -32003,
                    "Marketplace author tools require a funded credit balance.",
                ),
            )

        if _is_community_tool(tool_name):
            from marketplace import get_marketplace_tool_by_name

            org_slug, bare_name = tool_name.split("/", 1)
            tool_row = await get_marketplace_tool_by_name(bare_name, org_slug)
            if tool_row is None:
                return JSONResponse(
                    status_code=404,
                    content=_jsonrpc_error(req_id, -32601, f"Tool not found: {tool_name}"),
                )
            if tool_row.get("org_id") == org_id:
                # Self-calls would debit the author with zero earnings; testing has its own unbilled route.
                return JSONResponse(
                    status_code=403,
                    content=_jsonrpc_error(
                        req_id,
                        -32005,
                        "Authors cannot call their own marketplace tool here; use POST /tools/test-webhook.",
                    ),
                )

        call_meta = params.get("_meta")
        max_cost = call_meta.get(MCP_MAX_COST_META_KEY) if isinstance(call_meta, dict) else None
        if max_cost is not None:
            if type(max_cost) is not int or max_cost < 0:
                return JSONResponse(
                    status_code=400,
                    content=_jsonrpc_error(
                        req_id,
                        -32602,
                        f"_meta['{MCP_MAX_COST_META_KEY}'] must be a non-negative integer (atomic USDC).",
                    ),
                )
            if tool_cost > max_cost:
                return JSONResponse(
                    status_code=402,
                    content=_jsonrpc_error(
                        req_id,
                        -32004,
                        f"Tool price {tool_cost} atomic USDC exceeds max_cost_usdc {max_cost}.",
                    ),
                )

        billing = await verify_credit(
            org_id,
            tool_cost,
            principal_id=getattr(request.state, "mcp_principal_id", "") or None,
        )
        if not billing.verified:
            from teardrop.funnel_counters import SURFACE_MCP_402_CHALLENGE, record_discovery_hit

            record_discovery_hit(SURFACE_MCP_402_CHALLENGE)
            return JSONResponse(
                status_code=402,
                content=_jsonrpc_error(req_id, -32000, billing.error),
            )

        request.state.mcp_call_event_id = str(uuid.uuid4())
        return (org_id, tool_cost, tool_name, req_id)
