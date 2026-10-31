# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Abuse controls for /tools/mcp: per-IP anonymous rate limit and unbilled-failure budgets (IP and payer)."""

from __future__ import annotations

import logging

from starlette.requests import Request
from starlette.responses import JSONResponse

from shared.request_ip import client_ip_from_request
from teardrop.config import get_settings
from teardrop.mcp_gateway._transport import _jsonrpc_error

logger = logging.getLogger(__name__)
# Build order §5.2: unbilled failures per IP/payer before anonymous execution stays free — 3 per 10 min, then 429.
_FAILURE_BUDGET_LIMIT = 3
_FAILURE_BUDGET_WINDOW_SECONDS = 600
_ANON_IP_LIMIT_PER_MINUTE = 60


def _request_ip(request: Request) -> str | None:
    return client_ip_from_request(request, trusted_proxy_count=get_settings().trusted_proxy_count)


async def _anonymous_ip_limit(request: Request) -> JSONResponse | None:
    """Per-IP limit shared by anonymous discovery and free tool calls."""
    ip = _request_ip(request)
    if not ip:
        return None
    from teardrop.rate_limit import _check_rate_limit

    allowed, remaining, reset_at = await _check_rate_limit(f"mcp:ip:{ip}", _ANON_IP_LIMIT_PER_MINUTE)
    if allowed:
        return None
    return JSONResponse(
        status_code=429,
        content=_jsonrpc_error(None, -32029, "Anonymous rate limit exceeded"),
        headers={
            "X-RateLimit-Limit": str(_ANON_IP_LIMIT_PER_MINUTE),
            "X-RateLimit-Remaining": str(remaining),
            "X-RateLimit-Reset": str(reset_at),
            "Retry-After": "60",
        },
    )


async def _anonymous_failure_budget(request: Request, req_id: int | str | None) -> JSONResponse | None:
    """429 once this IP exhausted its unbilled-failure budget (build order §3.1/§5.2)."""
    from teardrop.rate_limit import check_auth_lockout

    ip = client_ip_from_request(request, trusted_proxy_count=get_settings().trusted_proxy_count)
    if not ip:
        return None
    locked, retry_after = await check_auth_lockout(f"mcpfail:ip:{ip}", _FAILURE_BUDGET_LIMIT, _FAILURE_BUDGET_WINDOW_SECONDS)
    if not locked:
        return None
    return JSONResponse(
        status_code=429,
        content=_jsonrpc_error(req_id, -32029, "Anonymous tool failure budget exceeded"),
        headers={"X-RateLimit-Scope": "failure-budget", "Retry-After": str(max(1, retry_after))},
    )


async def _payer_failure_budget(payer: str, req_id: int | str | None) -> JSONResponse | None:
    """429 once a verified x402 payer exhausted its unbilled-failure budget."""
    from teardrop.rate_limit import check_auth_lockout

    subject = payer.strip().lower()
    if not subject:
        return None
    locked, retry_after = await check_auth_lockout(
        f"mcpfail:payer:{subject}", _FAILURE_BUDGET_LIMIT, _FAILURE_BUDGET_WINDOW_SECONDS
    )
    if not locked:
        return None
    return JSONResponse(
        status_code=429,
        content=_jsonrpc_error(req_id, -32029, "Payer tool failure budget exceeded"),
        headers={"X-RateLimit-Scope": "x402-payer", "Retry-After": str(max(1, retry_after))},
    )


async def _record_unbilled_failure(request: Request) -> None:
    """Count one unbilled execution failure against the caller's IP and verified payer.

    Hooked where the tool ran but nobody was charged (§5.2). Never raises:
    budget accounting must not disturb the response path.
    """
    from teardrop.rate_limit import record_auth_failure

    try:
        billing = getattr(request.state, "x402_billing", None)
        if billing is not None and getattr(billing, "billing_method", "x402") == "mpp":
            return  # billed on-chain before execution — not an unbilled failure
        ip = client_ip_from_request(request, trusted_proxy_count=get_settings().trusted_proxy_count)
        if ip:
            await record_auth_failure(f"mcpfail:ip:{ip}", _FAILURE_BUDGET_WINDOW_SECONDS)
        billing = getattr(request.state, "x402_billing", None)
        payer = str(getattr(billing, "payer", "") or "").strip().lower()
        if payer:
            await record_auth_failure(f"mcpfail:payer:{payer}", _FAILURE_BUDGET_WINDOW_SECONDS)
    except Exception:
        logger.debug("failure-budget accounting skipped", exc_info=True)
