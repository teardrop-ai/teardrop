# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""ASGI middleware for the /tools/mcp endpoint.

Three layers, each behind a feature flag:
  Phase 1 – JWT auth gate  (mcp_auth_enabled)
  Phase 2 – Credit billing  (mcp_billing_enabled)
  Phase 3 – x402 on-chain   (mcp_x402_enabled)

Owner map (``_``-prefixed modules are internal):
  middleware.py      MCPGatewayMiddleware.dispatch: public-discovery gate → auth → billing gate → call → settle;
                     _authenticate / _enforce_org_rate_limit (JWT auth + per-org rate limit)
  _payment_gate.py   _PaymentGateMixin: _handle_x402_auth / _handle_mpp_auth / _x402_challenge / _billing_gate
  _settlement.py     _SettlementMixin: _settle_billing, receipts, _record_mcp_outcome / _enqueue_mcp_recovery
  _payments.py       x402 ``_meta`` / MPP wire helpers, free-tool allowlist ``_ANON_FREE_TOOLS``, community-tool rules
  _bazaar.py         x402 Bazaar discovery schema and 402 resource metadata
  _abuse.py          anonymous per-IP rate limit and unbilled-failure budgets
  _transport.py      MCPPathNormalizer (bare-mount path rewrite), JSON-RPC parsing/errors, Sentry request tags

Tests must patch module globals where they are looked up (e.g. ``teardrop.mcp_gateway._payment_gate.get_settings``).
"""

from __future__ import annotations

from teardrop.mcp_gateway._transport import MCPPathNormalizer
from teardrop.mcp_gateway.middleware import MCPGatewayMiddleware

__all__ = ["MCPGatewayMiddleware", "MCPPathNormalizer"]
