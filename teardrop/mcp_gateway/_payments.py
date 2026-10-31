# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""MCP payment wire helpers: x402 ``_meta`` and MPP credential encoding, payment-required
responses, the anonymous free-tool allowlist, and community-tool payability rules.
"""

from __future__ import annotations

import base64
import json

from starlette.requests import Request
from starlette.responses import JSONResponse

from teardrop.mcp_gateway._transport import _jsonrpc_error

# Mirrors billing.mpp (spec: mpp.dev/protocol/transports/mcp) so gateway startup never imports billing here.
_MPP_CREDENTIAL_META_KEY = "org.paymentauth/credential"
_MPP_RECEIPT_META_KEY = "org.paymentauth/receipt"
_MPP_CHALLENGES_META_KEY = "org.paymentauth/challenges"
_MPP_VERIFY_FAILED_CODE = -32043
_MPP_MALFORMED_CODE = -32602
# Mirrors x402.mcp.types so gateway startup never depends on importing x402.mcp.
_MCP_PAYMENT_META_KEY = "x402/payment"
_MCP_PAYMENT_RESPONSE_META_KEY = "x402/payment-response"
_MCP_PAYMENT_HINT = (
    "Payment required. Pay per call with x402 by retrying with params._meta['x402/payment'] "
    "built from structuredContent.accepts, or send 'Authorization: Bearer <token>' from POST /token "
    "(grant_type=x402 bootstraps an org) to use prepaid credits."
)
# Price lookups fail open to 0, so a zero cost alone is not proof a tool is free.
_ANON_FREE_TOOLS = frozenset({"calculate", "get_datetime", "count_text_stats", "discover_agents"})


def _is_community_tool(name: str | None) -> bool:
    return isinstance(name, str) and "/" in name and not name.startswith("platform/")


def _x402_payable(name: str | None) -> bool:
    # Community tools stay credit-only until anonymous payers get earnings attribution (caller_org_id).
    return not _is_community_tool(name)


def _bearer_required(req_id: int | str | None) -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content=_jsonrpc_error(
            req_id,
            -32001,
            "Marketplace tools require 'Authorization: Bearer <token>' from POST /token and funded credit.",
        ),
        headers={"WWW-Authenticate": 'Bearer realm="teardrop-mcp"'},
    )


def _wants_mcp_payment_signal(request: Request) -> bool:
    # Streamable-HTTP MCP clients must accept SSE; plain HTTP x402 clients expect a bare 402.
    return "mcp-protocol-version" in request.headers or "text/event-stream" in request.headers.get("accept", "").lower()


def _meta_payment_header(data: dict) -> str | None:
    """Encode an MCP ``_meta`` x402 payment as the base64 header form ``verify_payment`` expects."""
    params = data.get("params")
    meta = params.get("_meta") if isinstance(params, dict) else None
    payment = meta.get(_MCP_PAYMENT_META_KEY) if isinstance(meta, dict) else None
    if payment is None:
        return None
    if isinstance(payment, str):
        try:
            payment = json.loads(payment)
        except ValueError:
            return base64.b64encode(payment.encode("utf-8")).decode("ascii")
    # Canonical form keeps the replay-nonce hash stable across key order and whitespace.
    canonical = json.dumps(payment, sort_keys=True, separators=(",", ":"))
    return base64.b64encode(canonical.encode("utf-8")).decode("ascii")


def _mpp_credential(request: Request, data: dict) -> object | None:
    """MPP credential from ``params._meta`` (MCP transport) or ``Authorization: Payment`` (HTTP transport).

    None routes the call to the x402 path.
    """
    params = data.get("params")
    meta = params.get("_meta") if isinstance(params, dict) else None
    credential = meta.get(_MPP_CREDENTIAL_META_KEY) if isinstance(meta, dict) else None
    if credential is not None:
        return credential
    from billing.mpp import parse_payment_authorization

    return parse_payment_authorization(request.headers.get("authorization"))


def _mpp_error(
    req_id: int | str | None, code: int, message: str, data: dict | None = None, challenge: dict | None = None
) -> JSONResponse:
    """Spec-shaped MPP payment error: JSON-RPC error, HTTP 402 carrying ``error.data``.

    Per the MCP transport spec the challenge rides in ``error.data.challenges``;
    plain HTTP clients also get it as ``WWW-Authenticate: Payment``.
    """
    error = _jsonrpc_error(req_id, code, message)
    if data is not None:
        error["error"]["data"] = data
    headers = None
    if challenge is not None:
        from billing.mpp import mpp_www_authenticate

        headers = {"WWW-Authenticate": mpp_www_authenticate(challenge)}
    return JSONResponse(status_code=402, content=error, headers=headers)


def _mcp_payment_required(req_id: int | str | None, payment_required: dict, mpp_challenge: dict | None = None) -> JSONResponse:
    result: dict = {
        "content": [
            {"type": "text", "text": json.dumps(payment_required)},
            {"type": "text", "text": _MCP_PAYMENT_HINT},
        ],
        "structuredContent": payment_required,
        "isError": True,
    }
    if mpp_challenge is not None:
        # x402 stays the primary MCP challenge; MPP clients find their offer in _meta.
        result["_meta"] = {_MPP_CHALLENGES_META_KEY: [mpp_challenge]}
    return JSONResponse(content={"jsonrpc": "2.0", "id": req_id, "result": result})
