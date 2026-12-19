# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Standalone MCP server exposing Teardrop tools over MCP protocol.

Run independently for tool discovery and reuse across multiple agents:
    python tools/mcp_server.py

The server listens on stdio by default (suitable for Claude Desktop / MCP clients).
Pass --transport=sse to expose via HTTP SSE instead.

Tools are auto-registered from the ToolRegistry — adding a new ToolDefinition
in tools/definitions/ will automatically expose it here.
"""

from __future__ import annotations

import inspect
import logging
import sys
from typing import Annotated, Any

from mcp.server.caching import CacheHint
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field

from teardrop._meta import APP_VERSION
from teardrop.config import get_settings
from tools import registry
from tools.capabilities import (
    build_capability_manifest,
    set_capability_manifest,
)

# Tool-level authorization is handled by ToolDefinition.requires_org_context
# and the gateway's trusted-org gate; no name-based deny list is kept here.
logger = logging.getLogger(__name__)
# Qualified `org/tool` names are billing keys; SEP-986 would warn on every refresh.
logging.getLogger("mcp.shared.tool_name_validation").setLevel(logging.ERROR)

MCP_SERVER_DESCRIPTION = (
    "The native infrastructure layer for autonomous economic agents. "
    "Teardrop exposes its curated Web3, data, and utility tools "
    "over MCP with public discovery and authenticated execution."
)


def _signature_annotation_for_field(field_info: Any) -> Any:
    base_annotation = field_info.annotation if field_info.annotation is not None else Any
    metadata = list(field_info.metadata)
    field_kwargs: dict[str, Any] = {}

    if field_info.description is not None:
        field_kwargs["description"] = field_info.description
    if field_info.title is not None:
        field_kwargs["title"] = field_info.title
    if field_info.examples is not None:
        field_kwargs["examples"] = field_info.examples
    if field_info.json_schema_extra is not None:
        field_kwargs["json_schema_extra"] = field_info.json_schema_extra
    if field_info.deprecated is not None:
        field_kwargs["deprecated"] = field_info.deprecated

    if field_kwargs:
        metadata.append(Field(**field_kwargs))

    if not metadata:
        return base_annotation
    return Annotated[(base_annotation, *metadata)]


def _signature_default_for_field(field_info: Any) -> Any:
    if field_info.is_required():
        return inspect.Parameter.empty
    if field_info.default_factory is not None:
        return field_info.default_factory()
    return field_info.default


# ─── Build MCP server ─────────────────────────────────────────────────────────


def _make_handler(impl: Any, schema: Any, result_model: Any, *, exclude_none: bool = False) -> Any:
    async def handler(**kwargs: Any) -> Any:
        validated = schema(**kwargs)
        return await impl(**validated.model_dump(exclude_none=exclude_none))

    # Inject an explicit typed signature from the Pydantic model so
    # MCPServer builds its JSON schema by inspecting __signature__.
    params = [
        inspect.Parameter(
            name,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            annotation=_signature_annotation_for_field(fi),
            default=_signature_default_for_field(fi),
        )
        for name, fi in schema.model_fields.items()
    ]
    handler.__signature__ = inspect.Signature(
        params,
        return_annotation=result_model if result_model is not None else inspect.Signature.empty,
    )
    handler.__annotations__ = {p.name: p.annotation for p in params if p.annotation is not inspect.Parameter.empty}
    if result_model is not None:
        handler.__annotations__["return"] = result_model
    return handler


def _register_tools_with_mcp(
    server: MCPServer,
    *,
    prices: dict[str, int] | None = None,
    replace_existing: bool = False,
) -> None:
    """Auto-register all active tools from the registry with MCPServer."""
    for tool_def in registry.to_mcp_tool_defs(prices):
        name = tool_def["name"]
        description = tool_def["description"]
        input_schema = tool_def["input_schema"]
        output_model = tool_def["output_model"]
        implementation = tool_def["implementation"]

        if replace_existing:
            server.remove_tool(name)

        handler = _make_handler(implementation, input_schema, output_model)
        handler.__name__ = f"mcp_{name}"
        handler.__doc__ = description

        server.tool(
            name=name,
            description=description,
            title=tool_def.get("title"),
            annotations=tool_def.get("annotations"),
            meta=tool_def.get("meta"),
        )(handler)
        logger.debug("MCP: registered tool %s", name)


async def refresh_mcp_tools(server: MCPServer) -> None:
    """Refresh price meta and re-register the platform tool set.

    Only the app lifespan calls this, behind the billing gateway; the standalone
    stdio server never refreshes.
    """
    from billing import get_current_pricing, get_tool_pricing_overrides, resolve_tool_cost

    try:
        overrides = await get_tool_pricing_overrides()
        pricing = await get_current_pricing()
        default_cost = pricing.tool_call_cost if pricing else 0
        prices = {tool.name: await resolve_tool_cost(tool.name, overrides, default_cost) for tool in registry.list_latest()}
    except Exception:
        # Price meta is advisory (the gateway re-prices every call); keep the registry-only set.
        logger.warning("MCP: tool pricing refresh unavailable")
        set_capability_manifest(build_capability_manifest())
        _register_tools_with_mcp(server, replace_existing=True)
        return

    capabilities = build_capability_manifest(prices)
    set_capability_manifest(capabilities)
    _register_tools_with_mcp(server, prices=prices, replace_existing=True)


class _CatalogFilteredMCPServer(MCPServer):
    """MCPServer that hides catalog-hidden tools from ``tools/list`` only.

    Registration is unchanged, so ``tools/call`` (and the billing gate) still
    resolve every registered tool.
    """

    async def list_tools(self) -> list[Any]:
        hidden = {t.name for t in registry.list_latest() if not t.catalog_visible}
        return [t for t in await super().list_tools() if t.name not in hidden]


def create_mcp_server() -> MCPServer:
    """Create an isolated official MCP server with Teardrop tools."""
    settings = get_settings()
    server = _CatalogFilteredMCPServer(
        name="Teardrop",
        instructions=MCP_SERVER_DESCRIPTION,
        website_url=settings.app_base_url if settings.app_base_url else None,
        icons=[{"src": settings.agent_card_icon_url}] if settings.agent_card_icon_url else None,
        version=APP_VERSION,
        # Freshness hints: the tool list is auth-context-specific, so scope stays
        # private; 60s sits well under the 300s price refresh.
        cache_hints={"tools/list": CacheHint(ttl_ms=60_000, scope="private")},
    )
    _register_tools_with_mcp(server)
    return server


def build_mcp_app(server: MCPServer) -> Any:
    """Build the mounted stateless Streamable HTTP application."""
    return server.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


mcp = create_mcp_server()

# ─── Entry point ─────────────────────────────────────────────────────────────


def main() -> None:
    """CLI entry point for teardrop-mcp command."""
    transport = "stdio"
    for arg in sys.argv[1:]:
        if arg.startswith("--transport="):
            transport = arg.split("=", 1)[1]

    logging.basicConfig(level=logging.INFO)
    logger.info("Starting Teardrop MCP server (transport=%s)", transport)
    mcp.run(transport=transport)


if __name__ == "__main__":
    main()
