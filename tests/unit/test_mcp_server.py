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
    calculate = next(tool for tool in tools if tool.name == "calculate")
    assert calculate.meta == _PRICE_ZERO
    assert "Observed quality:" not in calculate.description
    assert calculate.model_dump(by_alias=True, exclude_none=True)["_meta"] == calculate.meta

    # Re-refresh must not stack duplicate registrations or guidance sections.
    await mod.refresh_mcp_tools(server)
    tools = await server.list_tools()
    calculate = next(tool for tool in tools if tool.name == "calculate")
    assert calculate.description.count("Limitations:") <= 1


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
    assert by_name["calculate"].cost_usdc == 0
    assert await _names(server) == set(by_name)
    calculate = next(tool for tool in await server.list_tools() if tool.name == "calculate")
    assert calculate.meta == _PRICE_ZERO

    monkeypatch.setattr("billing.get_current_pricing", AsyncMock(side_effect=RuntimeError("db down")))
    await mod.refresh_mcp_tools(server)

    by_name = {capability.name: capability for capability in get_capability_manifest()}
    assert await _names(server) == set(by_name)
    assert by_name["calculate"].cost_usdc is None
    calculate = next(tool for tool in await server.list_tools() if tool.name == "calculate")
    assert calculate.meta is None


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

    assert await _names(mod.create_mcp_server()) == {tool.name for tool in registry.list_latest()}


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
