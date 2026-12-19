# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Smoke tests for MCP tool registration."""

from __future__ import annotations

import asyncio
import importlib
import logging
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

_PRICE_ZERO = {"teardrop/price": {"cost_usdc": 0, "unit": "call"}}


@pytest.fixture(autouse=True)
def _flat_pricing(monkeypatch):
    monkeypatch.setattr("billing.get_tool_pricing_overrides", AsyncMock(return_value={}))
    monkeypatch.setattr("billing.get_current_pricing", AsyncMock(return_value=None))
    monkeypatch.setattr("billing.platform_pricing.get_platform_tool_price", AsyncMock(return_value=None))


async def _names(server):
    return {tool.name for tool in await server.list_tools()}


def test_mcp_server_import_registers_tools_without_crashing():
    # Ensure module-level registration path executes in this test process.
    sys.modules.pop("tools.mcp_server", None)
    mod = importlib.import_module("tools.mcp_server")
    assert hasattr(mod, "mcp")


async def test_refresh_mcp_tools_registers_registry_tools_with_price_meta(monkeypatch):
    mod = importlib.import_module("tools.mcp_server")
    server = mod.create_mcp_server()

    await mod.refresh_mcp_tools(server)

    tools = await server.list_tools()
    assess = next(tool for tool in tools if tool.name == "assess_counterparty_risk")
    assert assess.meta == _PRICE_ZERO
    assert "Observed quality:" not in assess.description
    assert assess.model_dump(by_alias=True, exclude_none=True)["_meta"] == assess.meta

    # Re-refresh must not stack duplicate registrations or guidance sections.
    await mod.refresh_mcp_tools(server)
    tools = await server.list_tools()
    assess = next(tool for tool in tools if tool.name == "assess_counterparty_risk")
    assert assess.description.count("Limitations:") <= 1


async def test_refresh_pricing_failure_keeps_tools_and_does_not_log_secrets(monkeypatch, caplog):
    mod = importlib.import_module("tools.mcp_server")
    server = mod.create_mcp_server()
    initial_tools = await server.list_tools()

    monkeypatch.setattr("billing.get_current_pricing", AsyncMock(side_effect=RuntimeError("sensitive-marker")))
    with caplog.at_level(logging.WARNING, logger="tools.mcp_server"):
        await mod.refresh_mcp_tools(server)

    assert await server.list_tools() == initial_tools
    assert "sensitive-marker" not in caplog.text


async def test_refresh_snapshot_matches_tools_list_including_pricing_failure(monkeypatch):
    from tools.capabilities import get_capability_manifest

    mod = importlib.import_module("tools.mcp_server")
    server = mod.create_mcp_server()
    await mod.refresh_mcp_tools(server)

    by_name = {capability.name: capability for capability in get_capability_manifest()}
    # The manifest stays complete for hidden tools; tools/list exposes the visible subset.
    assert by_name["calculate"].cost_usdc == 0
    visible = {name for name, capability in by_name.items() if capability.catalog_visible}
    assert await _names(server) == visible
    assess = next(tool for tool in await server.list_tools() if tool.name == "assess_market_resolution")
    assert assess.meta == _PRICE_ZERO

    monkeypatch.setattr("billing.get_current_pricing", AsyncMock(side_effect=RuntimeError("db down")))
    await mod.refresh_mcp_tools(server)

    by_name = {capability.name: capability for capability in get_capability_manifest()}
    visible = {name for name, capability in by_name.items() if capability.catalog_visible}
    assert await _names(server) == visible
    assert by_name["calculate"].cost_usdc is None
    assess = next(tool for tool in await server.list_tools() if tool.name == "assess_market_resolution")
    assert assess.meta is None


async def test_manifest_price_matches_gateway_x402_charge(monkeypatch):
    from teardrop.mcp_gateway import MCPGatewayMiddleware
    from tools.capabilities import get_capability_manifest

    monkeypatch.setattr("billing.get_tool_pricing_overrides", AsyncMock(return_value={"web_search": 15_000}))
    monkeypatch.setattr("billing.get_current_pricing", AsyncMock(return_value=SimpleNamespace(tool_call_cost=1_000)))
    mod = importlib.import_module("tools.mcp_server")
    await mod.refresh_mcp_tools(mod.create_mcp_server())

    by_name = {capability.name: capability for capability in get_capability_manifest()}
    for name in ("web_search", "get_token_price"):
        assert by_name[name].cost_usdc == await MCPGatewayMiddleware._resolve_tool_cost(name)


async def test_created_server_registers_registry_tools_only():
    from tools import registry

    mod = importlib.import_module("tools.mcp_server")

    expected = {tool.name for tool in registry.list_latest() if tool.catalog_visible}
    assert await _names(mod.create_mcp_server()) == expected


async def test_payment_tool_is_registered_but_catalog_hidden():
    mod = importlib.import_module("tools.mcp_server")
    server = mod.create_mcp_server()

    assert "execute_usdc_payment" not in await _names(server)
    assert server._tool_manager.get_tool("execute_usdc_payment") is not None


async def test_payment_tool_opts_in_to_org_context():
    from tools import registry

    assert registry.get("execute_usdc_payment").requires_org_context is True
    assert registry.get("calculate").requires_org_context is False


async def test_catalog_hidden_tool_is_unlisted_but_still_callable(monkeypatch):
    """catalog_visible=False only trims tools/list — tools/call keeps executing."""
    from pydantic import BaseModel

    from tools import registry as live_registry
    from tools.registry import ToolDefinition, ToolRegistry

    class _HiddenInput(BaseModel):
        value: int

    calls: list[int] = []

    async def _hidden_fixture(value: int) -> dict:
        calls.append(value)
        return {"echo": value}

    isolated = ToolRegistry()
    for tool in live_registry.list_latest():
        isolated.register(tool)
    isolated.register(
        ToolDefinition(
            name="catalog_hidden_fixture",
            version="0.0.1",
            description="Fixture tool hidden from public catalogs.",
            input_schema=_HiddenInput,
            implementation=_hidden_fixture,
            catalog_visible=False,
        )
    )

    mod = importlib.import_module("tools.mcp_server")
    monkeypatch.setattr(mod, "registry", isolated)
    server = mod.create_mcp_server()

    names = await _names(server)
    assert "catalog_hidden_fixture" not in names
    assert names == {tool.name for tool in isolated.list_latest() if tool.catalog_visible}

    result = await server.call_tool("catalog_hidden_fixture", {"value": 7})
    assert calls == [7]
    assert result.is_error is False


async def test_app_lifespan_cancels_mcp_tool_refresh(monkeypatch):
    app_module = importlib.import_module("teardrop.app")
    refresh = AsyncMock()
    scheduled = asyncio.Event()
    cancelled = asyncio.Event()

    @asynccontextmanager
    async def _no_db_lifespan(_app=None):
        yield

    async def _periodic(_name, operation, interval):
        assert interval == 300
        await operation()
        scheduled.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(app_module, "lifespan", _no_db_lifespan)
    monkeypatch.setattr(app_module._mcp_server.session_manager, "run", _no_db_lifespan)
    monkeypatch.setattr(app_module, "refresh_mcp_tools", refresh)
    monkeypatch.setattr(app_module, "_run_periodic", _periodic)

    async with app_module._app_lifespan(app_module.app):
        await scheduled.wait()

    assert cancelled.is_set()
    assert refresh.await_count == 2
