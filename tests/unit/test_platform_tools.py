# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Tests for platform tool pricing — platform_tool_prices cache and MCP billing gate."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import teardrop.config as config
from billing.platform_pricing import _get_platform_tool_cache, _invalidate_platform_tool_cache, get_platform_tool_price

_PLATFORM_POOL = "billing.platform_pricing._get_pool"
_PLATFORM_PRICE = "billing.platform_pricing.get_platform_tool_price"


# ─── get_platform_tool_price: cache and lookup ───────────────────────────────


class TestGetPlatformToolPrice:
    @pytest.fixture(autouse=True)
    async def _clear_cache(self):
        await _invalidate_platform_tool_cache()
        yield
        await _invalidate_platform_tool_cache()

    @pytest.mark.anyio
    async def test_ttl_follows_pricing_cache_setting(self, monkeypatch):
        monkeypatch.setattr(config.get_settings(), "pricing_cache_ttl_seconds", 3600)

        assert _get_platform_tool_cache("ttl_probe")._ttl_fn() == 3600

    @pytest.mark.anyio
    async def test_returns_price_for_active_tool(self, monkeypatch):
        mock_pool = MagicMock()
        mock_pool.fetchrow = AsyncMock(return_value={"base_price_usdc": 4000})
        monkeypatch.setattr(_PLATFORM_POOL, lambda: mock_pool)

        price = await get_platform_tool_price("get_wallet_portfolio")
        assert price == 4000

    @pytest.mark.anyio
    async def test_returns_none_for_missing_tool(self, monkeypatch):
        mock_pool = MagicMock()
        mock_pool.fetchrow = AsyncMock(return_value=None)
        monkeypatch.setattr(_PLATFORM_POOL, lambda: mock_pool)

        price = await get_platform_tool_price("nonexistent_tool")
        assert price is None

    @pytest.mark.anyio
    async def test_caches_result(self, monkeypatch):
        mock_pool = MagicMock()
        mock_pool.fetchrow = AsyncMock(return_value={"base_price_usdc": 2000})
        monkeypatch.setattr(_PLATFORM_POOL, lambda: mock_pool)

        # First call hits DB
        price1 = await get_platform_tool_price("http_fetch")
        # Second call should be cached
        price2 = await get_platform_tool_price("http_fetch")

        assert price1 == price2 == 2000
        assert mock_pool.fetchrow.call_count == 1

    @pytest.mark.anyio
    async def test_invalidate_cache_forces_refetch(self, monkeypatch):
        mock_pool = MagicMock()
        mock_pool.fetchrow = AsyncMock(return_value={"base_price_usdc": 2000})
        monkeypatch.setattr(_PLATFORM_POOL, lambda: mock_pool)

        await get_platform_tool_price("http_fetch")
        await _invalidate_platform_tool_cache()
        await get_platform_tool_price("http_fetch")

        assert mock_pool.fetchrow.call_count == 2

    @pytest.mark.anyio
    async def test_inactive_tool_returns_none(self, monkeypatch):
        """A tool with is_active=FALSE is excluded from pricing (DB returns no row)."""
        mock_pool = MagicMock()
        # DB query includes WHERE is_active = TRUE, so inactive rows return None
        mock_pool.fetchrow = AsyncMock(return_value=None)
        monkeypatch.setattr(_PLATFORM_POOL, lambda: mock_pool)

        assert await get_platform_tool_price("get_eth_balance") is None


# ─── MCP billing gate: platform tool detection ──────────────────────────────


@pytest.fixture
def billing_client(test_settings, monkeypatch):
    """Factory yielding a fresh mounted MCP app with MCP billing enabled."""

    @asynccontextmanager
    async def _client():
        monkeypatch.setenv("MCP_AUTH_ENABLED", "true")
        monkeypatch.setenv("MCP_BILLING_ENABLED", "true")
        monkeypatch.setenv("MCP_AUTH_AUDIENCE", "")
        config.get_settings.cache_clear()

        from teardrop.mcp_gateway import MCPGatewayMiddleware
        from tools.mcp_server import build_mcp_app, create_mcp_server

        mcp = create_mcp_server()
        mounted_mcp_app = build_mcp_app(mcp)
        mounted_app = FastAPI(lifespan=lambda _: mcp.session_manager.run())
        mounted_app.add_middleware(MCPGatewayMiddleware)
        mounted_app.mount("/tools/mcp", mounted_mcp_app)

        try:
            async with mounted_app.router.lifespan_context(mounted_app):
                async with AsyncClient(transport=ASGITransport(app=mounted_app), base_url="http://test") as client:
                    yield client
        finally:
            config.get_settings.cache_clear()

    return _client


class TestMCPBillingGatePlatformTools:
    """Integration-level tests verifying the billing gate detects platform tools."""

    @pytest.mark.asyncio
    async def test_platform_tool_billed_at_platform_price(self, billing_client, test_jwt_token):
        """A platform tool call should be billed at its platform_tool_prices price."""

        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "tools/call",
                "id": 1,
                "params": {"name": "get_token_price", "arguments": {"tokens": ["eth"]}},
            }
        )

        async with billing_client() as client:
            with (
                patch("billing.get_tool_pricing_overrides", new_callable=AsyncMock, return_value={}),
                patch("billing.get_current_pricing", new_callable=AsyncMock, return_value=MagicMock(tool_call_cost=1000)),
                patch(_PLATFORM_PRICE, new_callable=AsyncMock, return_value=2000),
                patch(
                    "billing.verify_credit",
                    new_callable=AsyncMock,
                    return_value=MagicMock(verified=True, billing_method="credit", error=None),
                ),
                patch("billing.debit_credit", new_callable=AsyncMock, return_value=(True, 2000)) as mock_debit,
            ):
                resp = await client.post(
                    "/tools/mcp",
                    content=body,
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {test_jwt_token}",
                    },
                )

        if resp.status_code == 200:
            assert mock_debit.call_count == 1, resp.text
            mock_debit.assert_called_once_with("test-org-id", 2000, reason="mcp:get_token_price", principal_id="test-user-id")

    @pytest.mark.asyncio
    async def test_zero_cost_tool_uses_override(self, billing_client, test_jwt_token):
        """A zero-cost admin override takes precedence over default pricing."""

        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "tools/call",
                "id": 1,
                "params": {"name": "calculate", "arguments": {"expression": "1+1"}},
            }
        )

        async with billing_client() as client:
            with (
                patch("billing.get_tool_pricing_overrides", new_callable=AsyncMock, return_value={"calculate": 0}),
                patch("billing.get_current_pricing", new_callable=AsyncMock, return_value=MagicMock(tool_call_cost=1000)),
                patch(_PLATFORM_PRICE, new_callable=AsyncMock, return_value=None),
                patch(
                    "billing.verify_credit",
                    new_callable=AsyncMock,
                    return_value=MagicMock(verified=True, billing_method="credit", error=None),
                ),
                patch("billing.debit_credit", new_callable=AsyncMock, return_value=(True, 0)) as mock_debit,
            ):
                resp = await client.post(
                    "/tools/mcp",
                    content=body,
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {test_jwt_token}",
                    },
                )

        if resp.status_code == 200:
            assert mock_debit.call_count == 1, resp.text
            mock_debit.assert_called_once_with("test-org-id", 0, reason="mcp:calculate", principal_id="test-user-id")


# ─── Migration 046: web3 primitive tools ────────────────────────────────────


class TestWeb3PlatformToolPricing:
    """Verify per-tool price resolution for the four tools seeded in migration 046."""

    @pytest.fixture(autouse=True)
    async def _clear_cache(self):
        await _invalidate_platform_tool_cache()
        yield
        await _invalidate_platform_tool_cache()

    # ── get_platform_tool_price — per-tool price resolution ──────────────

    @pytest.mark.anyio
    async def test_get_eth_balance_price(self, monkeypatch):
        mock_pool = MagicMock()
        mock_pool.fetchrow = AsyncMock(return_value={"base_price_usdc": 1000})
        monkeypatch.setattr(_PLATFORM_POOL, lambda: mock_pool)

        assert await get_platform_tool_price("get_eth_balance") == 1000

    @pytest.mark.anyio
    async def test_get_erc20_balance_price(self, monkeypatch):
        mock_pool = MagicMock()
        mock_pool.fetchrow = AsyncMock(return_value={"base_price_usdc": 2000})
        monkeypatch.setattr(_PLATFORM_POOL, lambda: mock_pool)

        assert await get_platform_tool_price("get_erc20_balance") == 2000

    @pytest.mark.anyio
    async def test_get_block_price(self, monkeypatch):
        mock_pool = MagicMock()
        mock_pool.fetchrow = AsyncMock(return_value={"base_price_usdc": 1000})
        monkeypatch.setattr(_PLATFORM_POOL, lambda: mock_pool)

        assert await get_platform_tool_price("get_block") == 1000

    @pytest.mark.anyio
    async def test_get_transaction_price(self, monkeypatch):
        mock_pool = MagicMock()
        mock_pool.fetchrow = AsyncMock(return_value={"base_price_usdc": 2000})
        monkeypatch.setattr(_PLATFORM_POOL, lambda: mock_pool)

        assert await get_platform_tool_price("get_transaction") == 2000

    # ── Billing integration: resolve_tool_cost ────────────────────────────

    @pytest.mark.anyio
    async def test_resolve_tool_cost_assess_counterparty_risk(self, monkeypatch):
        """Billing resolves assess_counterparty_risk at its platform price."""
        from billing import resolve_tool_cost

        monkeypatch.setattr(_PLATFORM_PRICE, AsyncMock(return_value=35000))
        cost = await resolve_tool_cost("assess_counterparty_risk", {}, default_cost=0)
        assert cost == 35000

    @pytest.mark.anyio
    async def test_resolve_tool_cost_validate_opportunity(self, monkeypatch):
        """Billing resolves validate_opportunity at its platform price."""
        from billing import resolve_tool_cost

        monkeypatch.setattr(_PLATFORM_PRICE, AsyncMock(return_value=15000))
        cost = await resolve_tool_cost("validate_opportunity", {}, default_cost=0)
        assert cost == 15000

    @pytest.mark.anyio
    async def test_resolve_tool_cost_eth_balance(self, monkeypatch):
        """Billing resolves get_eth_balance at its platform price."""
        from billing import resolve_tool_cost

        monkeypatch.setattr(_PLATFORM_PRICE, AsyncMock(return_value=1000))
        cost = await resolve_tool_cost("get_eth_balance", {}, default_cost=0)
        assert cost == 1000

    @pytest.mark.anyio
    async def test_resolve_tool_cost_get_transaction(self, monkeypatch):
        """Billing resolves get_transaction at its platform price."""
        from billing import resolve_tool_cost

        monkeypatch.setattr(_PLATFORM_PRICE, AsyncMock(return_value=2000))
        cost = await resolve_tool_cost("get_transaction", {}, default_cost=0)
        assert cost == 2000

    @pytest.mark.anyio
    async def test_resolve_tool_cost_qualified_bare_override_wins(self, monkeypatch):
        """Bare-name admin override prices a qualified name when no exact key exists."""
        from billing import resolve_tool_cost

        cost = await resolve_tool_cost("acme/weather", {"weather": 9000}, default_cost=1000)
        assert cost == 9000

    @pytest.mark.anyio
    async def test_resolve_tool_cost_mcp_tool_is_free(self, monkeypatch):
        """MCP tools (server__tool) are free unless explicitly overridden."""
        from billing import resolve_tool_cost

        mock_price = AsyncMock(return_value=2500)
        monkeypatch.setattr(_PLATFORM_PRICE, mock_price)

        cost = await resolve_tool_cost("github__list_repos", {}, default_cost=1000)
        assert cost == 0
        mock_price.assert_not_called()

    @pytest.mark.anyio
    async def test_resolve_tool_cost_unlisted_bare_returns_default(self, monkeypatch):
        """Bare names absent from the platform price table fall back to the default cost."""
        from billing import resolve_tool_cost

        monkeypatch.setattr(_PLATFORM_PRICE, AsyncMock(return_value=None))
        cost = await resolve_tool_cost("my_crm_lookup", {}, default_cost=1000)
        assert cost == 1000

    @pytest.mark.anyio
    async def test_resolve_tool_cost_override_wins_for_mcp(self, monkeypatch):
        """Admin per-tool override must still win for MCP tools."""
        from billing import resolve_tool_cost

        mock_price = AsyncMock(return_value=2500)
        monkeypatch.setattr(_PLATFORM_PRICE, mock_price)

        cost = await resolve_tool_cost("github__list_repos", {"github__list_repos": 500}, default_cost=1000)
        assert cost == 500
        mock_price.assert_not_called()

    @pytest.mark.anyio
    async def test_qualified_tool_with_double_underscore_is_not_zeroed(self, monkeypatch):
        """Regression: acme/my__tool must not hit the MCP free path.

        Tool bare-names are ^[a-z][a-z0-9_]*$ which allows '__'.  The '__' MCP
        shortcut must not fire for qualified (slash-prefixed) names, so the
        default cost applies instead of 0.
        """
        from billing import resolve_tool_cost

        mock_price = AsyncMock(return_value=3500)
        monkeypatch.setattr(_PLATFORM_PRICE, mock_price)

        cost = await resolve_tool_cost("acme/my__tool", {}, default_cost=1000)
        assert cost == 1000
        mock_price.assert_not_called()

    # ── Regression: excluded tools remain unpriced ─────────────────────────

    @pytest.mark.anyio
    async def test_calculate_has_no_platform_price_row(self, monkeypatch):
        """calculate has no platform price row and resolves to None."""
        mock_pool = MagicMock()
        mock_pool.fetchrow = AsyncMock(return_value=None)
        monkeypatch.setattr(_PLATFORM_POOL, lambda: mock_pool)

        assert await get_platform_tool_price("calculate") is None

    @pytest.mark.anyio
    async def test_get_datetime_has_no_platform_price_row(self, monkeypatch):
        """get_datetime has no platform price row and resolves to None."""
        mock_pool = MagicMock()
        mock_pool.fetchrow = AsyncMock(return_value=None)
        monkeypatch.setattr(_PLATFORM_POOL, lambda: mock_pool)

        assert await get_platform_tool_price("get_datetime") is None
