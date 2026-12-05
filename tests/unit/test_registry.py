# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.

"""Unit tests for tools/registry.py — ToolRegistry CRUD, versioning, and exports."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from tools.registry import ToolDefinition, ToolRegistry

# ── Helpers ───────────────────────────────────────────────────────────────────


class _In(BaseModel):
    value: int


class _Out(BaseModel):
    result: int


async def _noop(value: int) -> dict:
    return {"result": value}


def _make_tool(name: str = "test_tool", version: str = "1.0.0") -> ToolDefinition:
    return ToolDefinition(
        name=name,
        version=version,
        description="A test tool.",
        tags=["test"],
        input_schema=_In,
        output_schema=_Out,
        implementation=_noop,
    )


# ── Tests ─────────────────────────────────────────────────────────────────────


def test_register_and_get():
    reg = ToolRegistry()
    tool = _make_tool()
    reg.register(tool)
    found = reg.get("test_tool", "1.0.0")
    assert found is tool


def test_tool_definition_propagates_capture_args_metadata():
    tool = _make_tool()
    assert tool.to_langchain_tool().metadata["capture_args"] is False

    tool.capture_args = True
    assert tool.to_langchain_tool().metadata["capture_args"] is True


def test_get_latest_returns_highest_version():
    reg = ToolRegistry()
    reg.register(_make_tool(version="1.0.0"))
    reg.register(_make_tool(version="2.0.0"))
    reg.register(_make_tool(version="1.5.0"))
    latest = reg.get("test_tool")
    assert latest.version == "2.0.0"


def test_get_missing_returns_none():
    reg = ToolRegistry()
    assert reg.get("nonexistent") is None
    assert reg.get("nonexistent", "1.0.0") is None


def test_list_all_excludes_deprecated_by_default():
    reg = ToolRegistry()
    reg.register(_make_tool(version="1.0.0"))
    reg.register(_make_tool(version="2.0.0"))
    reg.deprecate("test_tool", "1.0.0")
    tools = reg.list_all()
    versions = {t.version for t in tools}
    assert "1.0.0" not in versions
    assert "2.0.0" in versions


def test_list_all_include_deprecated():
    reg = ToolRegistry()
    reg.register(_make_tool(version="1.0.0"))
    reg.deprecate("test_tool", "1.0.0")
    tools = reg.list_all(include_deprecated=True)
    assert len(tools) == 1
    assert tools[0].deprecated is True


def test_deprecate_missing_tool_raises():
    reg = ToolRegistry()
    with pytest.raises(KeyError):
        reg.deprecate("nonexistent", "1.0.0")


def test_deprecate_sets_superseded_by():
    reg = ToolRegistry()
    reg.register(_make_tool(version="1.0.0"))
    reg.register(_make_tool(version="2.0.0"))
    reg.deprecate("test_tool", "1.0.0", superseded_by="2.0.0")
    old = reg.get("test_tool", "1.0.0")
    assert old.superseded_by == "2.0.0"


def test_get_latest_skips_deprecated():
    reg = ToolRegistry()
    reg.register(_make_tool(version="1.0.0"))
    reg.register(_make_tool(version="2.0.0"))
    reg.deprecate("test_tool", "2.0.0")
    latest = reg.get("test_tool")
    assert latest.version == "1.0.0"


def test_get_latest_returns_none_when_all_deprecated():
    reg = ToolRegistry()
    reg.register(_make_tool(version="1.0.0"))
    reg.deprecate("test_tool", "1.0.0")
    assert reg.get("test_tool") is None


def test_to_langchain_tools_returns_list():
    reg = ToolRegistry()
    reg.register(_make_tool())
    lc_tools = reg.to_langchain_tools()
    assert len(lc_tools) == 1
    assert lc_tools[0].name == "test_tool"


def test_dynamic_mcp_defs_meta_carries_price_only():
    """Without prices the meta block is absent; with a price it is price-only."""
    reg = ToolRegistry()
    reg.register(_make_tool())

    assert reg.to_mcp_tool_defs()[0]["meta"] is None
    assert reg.to_mcp_tool_defs({"test_tool": 500})[0]["meta"] == {"teardrop/price": {"cost_usdc": 500, "unit": "call"}}


def test_dynamic_mcp_defs_include_guidance_in_description():
    reg = ToolRegistry()
    reg.register(
        ToolDefinition(
            name="guided_tool",
            version="1.0.0",
            description="A guided tool.",
            tags=["test"],
            use_when="Use when the task needs guidance.",
            limitations="Only works on mainnet.",
            alternatives=["other_tool", "another_tool"],
            input_schema=_In,
            output_schema=_Out,
            implementation=_noop,
        )
    )

    description = reg.to_mcp_tool_defs()[0]["description"]
    assert description.startswith("A guided tool.")
    assert "Use when: Use when the task needs guidance." in description
    assert "Limitations: Only works on mainnet." in description
    assert "Alternatives: other_tool, another_tool" in description


def test_dynamic_mcp_defs_rebuild_without_guidance_duplication():
    reg = ToolRegistry()
    reg.register(_make_tool(name="guided_tool", version="1.0.0"))
    reg.register(
        ToolDefinition(
            name="guided_tool",
            version="1.1.0",
            description="A guided tool.",
            tags=["test"],
            use_when="Use when the task needs guidance.",
            limitations="Only works on mainnet.",
            alternatives=["other_tool"],
            input_schema=_In,
            output_schema=_Out,
            implementation=_noop,
        )
    )

    first = reg.to_mcp_tool_defs()[0]["description"]
    # Re-deriving after a price refresh must not stack guidance sections.
    second = reg.to_mcp_tool_defs()[0]["description"]
    assert second == first
    assert second.count("Use when:") == 1


def test_show_on_agent_card_defaults_true():
    tool = _make_tool()
    assert tool.show_on_agent_card is True


def test_hidden_tool_still_available_via_langchain_and_mcp():
    """show_on_agent_card only trims the public A2A card — the tool must
    remain fully callable via LangChain binding and MCP export."""
    reg = ToolRegistry()
    hidden = _make_tool(name="hidden_tool")
    hidden.show_on_agent_card = False
    reg.register(hidden)

    lc_names = {t.name for t in reg.to_langchain_tools()}
    mcp_names = {t["name"] for t in reg.to_mcp_tool_defs()}
    assert "hidden_tool" in lc_names
    assert "hidden_tool" in mcp_names


def test_duplicate_registration_overwrites_with_warning(caplog):
    import logging

    reg = ToolRegistry()
    reg.register(_make_tool())
    with caplog.at_level(logging.WARNING, logger="tools.registry"):
        reg.register(_make_tool())  # same name+version
    assert any("Overwriting" in r.message for r in caplog.records)


def test_list_latest_one_per_name():
    reg = ToolRegistry()
    reg.register(_make_tool(name="alpha", version="1.0.0"))
    reg.register(_make_tool(name="alpha", version="2.0.0"))
    reg.register(_make_tool(name="beta", version="1.0.0"))
    latest = reg.list_latest()
    names = [t.name for t in latest]
    assert names.count("alpha") == 1
    assert "beta" in names
    alpha = next(t for t in latest if t.name == "alpha")
    assert alpha.version == "2.0.0"


def test_assess_counterparty_risk_registered():
    from tools.definitions import register_all

    reg = ToolRegistry()
    register_all(reg)
    tool = reg.get("assess_counterparty_risk")
    assert tool is not None
    assert tool.name == "assess_counterparty_risk"
    assert tool.version == "1.0.0"
    assert tool.use_when != ""
    assert "get_wallet_approvals" in tool.alternatives


def test_validate_opportunity_registered():
    from tools.definitions import register_all

    reg = ToolRegistry()
    register_all(reg)
    tool = reg.get("validate_opportunity")
    assert tool is not None
    assert tool.name == "validate_opportunity"
    assert tool.version == "1.0.0"
    assert tool.use_when != ""
    assert "get_yield_rates" in tool.alternatives


def test_every_implementation_accepts_input_schema_fields_as_kwargs():
    """Executor and LangChain paths both call implementations with schema fields as kwargs."""
    import inspect

    from tools.definitions import register_all

    reg = ToolRegistry()
    register_all(reg)

    failures: list[str] = []
    for tool in reg.list_all():
        sig = inspect.signature(tool.implementation)
        accepts_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if accepts_var_kw:
            continue
        bindable = {
            name
            for name, p in sig.parameters.items()
            if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        }
        missing = set(tool.input_schema.model_fields) - bindable
        if missing:
            failures.append(f"{tool.name}: {sorted(missing)}")

    assert not failures, f"Implementations cannot be called with their schema fields: {failures}"
