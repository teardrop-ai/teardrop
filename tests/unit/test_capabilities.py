# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Unit tests for tools/capabilities.py — shared capability manifest and projections."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from tools import capabilities
from tools.capabilities import (
    build_capability_manifest,
    get_capability_manifest,
    set_capability_manifest,
    to_a2a_skill,
    to_a2a_tool,
    to_mcp_server_card_tool,
)
from tools.registry import ToolDefinition, ToolRegistry


class _In(BaseModel):
    value: int


class _Out(BaseModel):
    result: int


async def _noop(value: int) -> dict:
    return {"result": value}


@pytest.fixture
def reg(monkeypatch) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="guided_tool",
            version="1.0.0",
            description="A guided tool.",
            tags=["test"],
            examples=["Check this test input."],
            use_when="Use when the task needs guidance.",
            limitations="Only works on mainnet.",
            alternatives=["other_tool"],
            input_schema=_In,
            output_schema=_Out,
            implementation=_noop,
        )
    )
    monkeypatch.setattr(capabilities, "registry", registry)
    return registry


def _plain(name: str, version: str = "1.0.0") -> ToolDefinition:
    return ToolDefinition(name=name, version=version, description="Plain.", input_schema=_In, implementation=_noop)


def test_platform_card_projection_carries_guidance_and_schema(reg):
    (capability,) = build_capability_manifest()
    entry = to_mcp_server_card_tool(capability)

    assert capability.qualified_name == "platform/guided_tool"
    assert capability.kind == "platform"
    assert capability.x402_payable is True
    assert entry["name"] == "guided_tool"
    assert entry["title"] == "Guided Tool"
    assert entry["annotations"] == {"readOnlyHint": True}
    assert entry["inputSchema"] == _In.model_json_schema()
    assert entry["outputSchema"] == _Out.model_json_schema()
    assert entry["use_when"] == "Use when the task needs guidance."
    assert entry["limitations"] == "Only works on mainnet."
    assert entry["alternatives"] == ["other_tool"]
    assert "_meta" not in entry


def test_unknown_price_is_omitted(reg):
    (capability,) = build_capability_manifest()
    entry = to_mcp_server_card_tool(capability)

    assert capability.cost_usdc is None
    assert "_meta" not in entry


def test_known_price_is_projected_as_mcp_price_meta(reg):
    (capability,) = build_capability_manifest(prices={"guided_tool": 2_000})

    assert to_mcp_server_card_tool(capability)["_meta"] == {"teardrop/price": {"cost_usdc": 2_000, "unit": "call"}}


def test_snapshot_falls_back_to_registry_only_manifest(reg):
    assert [c.name for c in get_capability_manifest()] == ["guided_tool"]

    snapshot = build_capability_manifest(prices={"guided_tool": 1})
    set_capability_manifest(snapshot)

    assert get_capability_manifest() is snapshot


def test_a2a_projections_carry_card_fields(reg):
    (capability,) = build_capability_manifest()
    skill = to_a2a_skill(capability)
    tool = to_a2a_tool(capability)

    assert skill == {
        "id": "guided_tool",
        "name": "guided_tool",
        "description": "A guided tool.",
        "tags": ["test"],
        "version": "1.0.0",
        "examples": ["Check this test input."],
        "use_when": "Use when the task needs guidance.",
        "limitations": "Only works on mainnet.",
        "alternatives": ["other_tool"],
    }
    assert tool["input_schema"] == _In.model_json_schema()
    assert tool["output_schema"] == _Out.model_json_schema()
    assert "examples" not in tool


def test_a2a_projections_omit_empty_optional_fields(reg):
    reg.register(_plain("plain_tool"))

    plain = next(c for c in build_capability_manifest() if c.name == "plain_tool")
    skill = to_a2a_skill(plain)
    tool = to_a2a_tool(plain)

    for key in ("examples", "use_when", "limitations", "alternatives", "deprecated"):
        assert key not in skill
    for key in ("output_schema", "use_when", "limitations", "alternatives", "deprecated"):
        assert key not in tool


def test_deprecation_prefers_active_version_and_flags_fully_deprecated_tools(reg):
    reg.register(_plain("versioned", "1.0.0"))
    reg.register(_plain("versioned", "2.0.0"))
    reg.deprecate("versioned", "2.0.0")
    reg.register(_plain("retired", "1.0.0"))
    reg.deprecate("retired", "1.0.0", superseded_by="guided_tool")

    by_name = {c.name: c for c in build_capability_manifest(prices={"versioned": 1})}

    assert by_name["versioned"].version == "1.0.0"
    assert by_name["versioned"].deprecated is False
    retired = by_name["retired"]
    assert retired.deprecated is True
    assert retired.cost_usdc is None
    assert to_a2a_skill(retired)["deprecated"] is True
    assert to_a2a_skill(retired)["superseded_by"] == "guided_tool"


def test_manifest_carries_catalog_visible_from_registry(reg):
    reg.register(
        ToolDefinition(
            name="hidden_tool",
            version="1.0.0",
            description="Hidden.",
            input_schema=_In,
            implementation=_noop,
            catalog_visible=False,
        )
    )

    by_name = {c.name: c for c in build_capability_manifest()}

    assert by_name["guided_tool"].catalog_visible is True
    assert by_name["hidden_tool"].catalog_visible is False
