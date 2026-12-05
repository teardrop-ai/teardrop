# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.

"""API tests for GET /agent/tools inventory endpoint."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from org_tools import OrgTool

_NOW = datetime.now(timezone.utc)


def _make_org_tool(name: str, *, is_active: bool = True) -> OrgTool:
    return OrgTool(
        id=f"tool-{name}",
        org_id="test-org-id",
        name=name,
        description=f"Tool {name}",
        input_schema={"type": "object", "properties": {}},
        webhook_url="https://example.com/webhook",
        webhook_method="GET",
        has_auth=False,
        timeout_seconds=10,
        is_active=is_active,
        created_at=_NOW,
        updated_at=_NOW,
    )


@pytest.mark.anyio
async def test_agent_tools_returns_org_inventory(api_client, monkeypatch):
    monkeypatch.setattr("teardrop.routers.agent_tools.get_tool_pricing_overrides", AsyncMock(return_value={}))
    monkeypatch.setattr(
        "teardrop.routers.agent_tools.get_current_pricing", AsyncMock(return_value=MagicMock(tool_call_cost=1000))
    )
    monkeypatch.setattr("teardrop.routers.agent_tools.list_org_tools", AsyncMock(return_value=[_make_org_tool("my_tool")]))

    resp = await api_client.get("/agent/tools")
    assert resp.status_code == 200
    tools = resp.json()["tools"]
    assert len(tools) == 1
    assert tools[0]["qualified_name"] == "org/my_tool"
    assert tools[0]["source"] == "org"
    assert tools[0]["access_mode"] == "included"


@pytest.mark.anyio
async def test_agent_tools_requires_auth(anon_client):
    resp = await anon_client.get("/agent/tools")
    assert resp.status_code == 401


@pytest.mark.anyio
async def test_agent_tools_requires_org_id(monkeypatch, anon_client):
    from teardrop.auth import require_auth
    from teardrop.main import app

    async def _mock_auth_no_org() -> dict[str, str]:
        return {
            "sub": "test-user-id",
            "email": "test@example.com",
            "role": "user",
        }

    app.dependency_overrides[require_auth] = _mock_auth_no_org
    try:
        resp = await anon_client.get("/agent/tools")
        assert resp.status_code == 400
        assert "No org_id in token" in resp.json()["detail"]
    finally:
        app.dependency_overrides.pop(require_auth, None)


@pytest.mark.anyio
async def test_agent_tools_pricing_override_applied_for_org_tool(api_client, monkeypatch):
    # Billing resolves org webhook tools by bare name, so only that override key applies.
    monkeypatch.setattr("teardrop.routers.agent_tools.get_tool_pricing_overrides", AsyncMock(return_value={"my_tool": 777}))
    monkeypatch.setattr(
        "teardrop.routers.agent_tools.get_current_pricing", AsyncMock(return_value=MagicMock(tool_call_cost=1000))
    )
    monkeypatch.setattr("teardrop.routers.agent_tools.list_org_tools", AsyncMock(return_value=[_make_org_tool("my_tool")]))

    resp = await api_client.get("/agent/tools")
    assert resp.status_code == 200
    tools = resp.json()["tools"]
    assert len(tools) == 1
    assert tools[0]["cost_usdc"] == 777


@pytest.mark.anyio
async def test_agent_tools_excludes_inactive_org_tools(api_client, monkeypatch):
    monkeypatch.setattr("teardrop.routers.agent_tools.get_tool_pricing_overrides", AsyncMock(return_value={}))
    monkeypatch.setattr(
        "teardrop.routers.agent_tools.get_current_pricing", AsyncMock(return_value=MagicMock(tool_call_cost=1000))
    )
    monkeypatch.setattr(
        "teardrop.routers.agent_tools.list_org_tools",
        AsyncMock(return_value=[_make_org_tool("active_tool", is_active=True), _make_org_tool("inactive_tool", is_active=False)]),
    )

    resp = await api_client.get("/agent/tools")
    assert resp.status_code == 200
    names = [t["name"] for t in resp.json()["tools"]]
    assert "active_tool" in names
    assert "inactive_tool" not in names


@pytest.mark.anyio
async def test_agent_tools_response_schema_fields(api_client, monkeypatch):
    monkeypatch.setattr("teardrop.routers.agent_tools.get_tool_pricing_overrides", AsyncMock(return_value={}))
    monkeypatch.setattr(
        "teardrop.routers.agent_tools.get_current_pricing", AsyncMock(return_value=MagicMock(tool_call_cost=1000))
    )
    monkeypatch.setattr("teardrop.routers.agent_tools.list_org_tools", AsyncMock(return_value=[_make_org_tool("my_tool")]))

    resp = await api_client.get("/agent/tools")
    assert resp.status_code == 200
    item = resp.json()["tools"][0]
    assert set(item) == {
        "name",
        "qualified_name",
        "source",
        "access_mode",
        "display_name",
        "description",
        "cost_usdc",
        "input_schema",
    }
