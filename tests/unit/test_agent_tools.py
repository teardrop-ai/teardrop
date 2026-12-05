# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Unit tests for the org tool inventory behind GET /agent/tools."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


def _org_tool() -> SimpleNamespace:
    return SimpleNamespace(
        is_active=True,
        name="crm_lookup",
        description="Lookup customer in CRM",
        input_schema={"type": "object", "properties": {"email": {"type": "string"}}},
    )


@pytest.mark.anyio
async def test_list_agent_tools_org_cost_matches_billing(monkeypatch):
    """Org webhook tools display what resolve_tool_cost bills for their bare name."""
    from teardrop.routers.agent_tools import list_agent_tools

    monkeypatch.setattr("teardrop.routers.agent_tools.get_tool_pricing_overrides", AsyncMock(return_value={}))
    monkeypatch.setattr(
        "teardrop.routers.agent_tools.get_current_pricing",
        AsyncMock(return_value=SimpleNamespace(tool_call_cost=3000)),
    )
    monkeypatch.setattr("teardrop.routers.agent_tools.list_org_tools", AsyncMock(return_value=[_org_tool()]))

    response = await list_agent_tools(payload={"org_id": "org-1"})
    body = json.loads(response.body)

    assert len(body["tools"]) == 1
    assert body["tools"][0]["qualified_name"] == "org/crm_lookup"
    assert body["tools"][0]["source"] == "org"
    assert body["tools"][0]["access_mode"] == "included"
    assert body["tools"][0]["cost_usdc"] == 3000


@pytest.mark.anyio
async def test_list_agent_tools_override_wins_over_default_cost(monkeypatch):
    """A pricing override on the bare org tool name beats the global default."""
    from teardrop.routers.agent_tools import list_agent_tools

    monkeypatch.setattr("teardrop.routers.agent_tools.get_tool_pricing_overrides", AsyncMock(return_value={"crm_lookup": 777}))
    monkeypatch.setattr(
        "teardrop.routers.agent_tools.get_current_pricing",
        AsyncMock(return_value=SimpleNamespace(tool_call_cost=3000)),
    )
    monkeypatch.setattr("teardrop.routers.agent_tools.list_org_tools", AsyncMock(return_value=[_org_tool()]))

    response = await list_agent_tools(payload={"org_id": "org-1"})
    body = json.loads(response.body)

    assert body["tools"][0]["cost_usdc"] == 777
