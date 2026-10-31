# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""x402 Bazaar discovery declarations and 402 resource metadata for MCP tool listings."""

from __future__ import annotations

import functools
import json
from typing import Any

from starlette.requests import Request
from x402.extensions.bazaar import (
    DeclareMcpDiscoveryConfig,
    OutputConfig,
    declare_discovery_extension,
    declare_mcp_discovery_extension,
)

from teardrop.bazaar_service import service_metadata
from teardrop.config import get_settings
from teardrop.public_url import public_base_url
from tools.schema import flatten_embedded_json_schema

# Must be a paid tool: the Bazaar replays this example and expects a 402 (never an _ANON_FREE_TOOLS entry).
_MCP_BAZAAR_INPUT_EXAMPLE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "get_token_price", "arguments": {"tokens": ["ETH"]}},
}
_MCP_BAZAAR_INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "jsonrpc": {"type": "string", "const": "2.0"},
        "id": {"oneOf": [{"type": "integer"}, {"type": "string"}]},
        "method": {"type": "string", "const": "tools/call"},
        "params": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "minLength": 1},
                "arguments": {"type": "object"},
            },
            "required": ["name", "arguments"],
            "additionalProperties": False,
        },
    },
    "required": ["jsonrpc", "id", "method", "params"],
    "additionalProperties": False,
}
_MCP_BAZAAR_OUTPUT_EXAMPLE = {
    "jsonrpc": "2.0",
    "id": 1,
    "result": {
        "content": [
            {
                "type": "text",
                "text": '{"vs_currency":"usd","prices":[{"id":"ethereum","symbol":"eth","price":3500.0,'
                '"market_cap":null,"volume_24h":null,"change_24h_pct":null}]}',
            }
        ],
        "isError": False,
    },
}
# The CDP facilitator rejects verify and settle when a discovery description exceeds 500 characters.
_BAZAAR_DESCRIPTION_MAX_CHARS = 500
# The declaration rides in the base64 PAYMENT-REQUIRED header; this keeps every per-tool header under 8 KB.
_BAZAAR_OUTPUT_SCHEMA_MAX_CHARS = 3_000
_MCP_SERVICE_DESCRIPTION = (
    "Teardrop MCP gateway: pay-per-call tools for AI agents covering token prices, DeFi yields and lending, "
    "wallet portfolios and approvals, onchain transactions, DEX quotes, and web search. "
    "Call via MCP tools/call over streamable HTTP; settle with x402 USDC on Base."
)


def _bazaar_description(text: str) -> str:
    if len(text) <= _BAZAAR_DESCRIPTION_MAX_CHARS:
        return text
    return text[: _BAZAAR_DESCRIPTION_MAX_CHARS - 1].rstrip() + "\u2026"


_ASCII_PUNCTUATION = str.maketrans({"\u2014": "-", "\u2013": "-", "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})


def _bazaar_resource_description(text: str) -> str:
    """Printable-ASCII resource description; the shared gateway blurb this replaces always was ASCII."""
    text = "".join(ch for ch in text.translate(_ASCII_PUNCTUATION) if " " <= ch <= "~")
    if len(text) <= _BAZAAR_DESCRIPTION_MAX_CHARS:
        return text
    return text[: _BAZAAR_DESCRIPTION_MAX_CHARS - 3].rstrip() + "..."


def _without_titles(schema: Any) -> Any:
    if isinstance(schema, list):
        return [_without_titles(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    return {
        key: ({name: _without_titles(prop) for name, prop in value.items()} if key == "properties" else _without_titles(value))
        for key, value in schema.items()
        if key != "title"
    }


def _top_level_schema(schema: dict) -> dict:
    """Top-level fields only, for output schemas too large for the 402 header."""
    properties: dict[str, dict] = {}
    for name, prop in schema.get("properties", {}).items():
        json_type = prop.get("type")
        if json_type is None:
            union = [option["type"] for option in prop.get("anyOf", []) if option.get("type")]
            json_type = union if len(union) > 1 else (union[0] if union else None)
        field: dict[str, Any] = {"type": json_type} if json_type else {}
        if prop.get("description"):
            field["description"] = prop["description"]
        properties[name] = field
    shallow: dict[str, Any] = {"type": "object", "properties": properties}
    if schema.get("required"):
        shallow["required"] = list(schema["required"])
    return shallow


def _schema_example(schema: dict) -> Any:
    """Smallest value satisfying ``schema``: required fields only, empty arrays, typed placeholders."""
    if "const" in schema:
        return schema["const"]
    if schema.get("default") is not None:
        return schema["default"]
    if schema.get("examples"):
        return schema["examples"][0]
    if schema.get("enum"):
        return schema["enum"][0]
    for key in ("anyOf", "oneOf"):
        if key in schema:
            options = [option for option in schema[key] if option.get("type") != "null"] or schema[key]
            return _schema_example(options[0])
    json_type = schema.get("type")
    if isinstance(json_type, list):
        json_type = next((item for item in json_type if item != "null"), "null")
    if json_type == "object" or "properties" in schema:
        properties = schema.get("properties", {})
        return {name: _schema_example(properties[name]) for name in schema.get("required", []) if name in properties}
    if json_type == "array":
        return [_schema_example(schema.get("items", {})) for _ in range(schema.get("minItems", 0))]
    return {"string": "", "integer": 0, "number": 0, "boolean": False}.get(json_type)


@functools.lru_cache(maxsize=128)
def _bazaar_output(tool_name: str, tool_version: str) -> OutputConfig | None:
    """Bazaar output declaration for a tool's MCP ``structuredContent``; ``tool_version`` keys the cache."""
    from tools import registry

    tool = registry.get(tool_name)
    model = getattr(tool, "output_schema", None)
    if model is None:
        return None
    raw = model if isinstance(model, dict) else model.model_json_schema()
    # Mirror tools.registry: MCP only advertises object-root output schemas.
    if raw.get("type") != "object":
        return None
    schema = _without_titles(flatten_embedded_json_schema(raw))
    if len(json.dumps(schema, separators=(",", ":"))) > _BAZAAR_OUTPUT_SCHEMA_MAX_CHARS:
        schema = _top_level_schema(schema)
        if len(json.dumps(schema, separators=(",", ":"))) > _BAZAAR_OUTPUT_SCHEMA_MAX_CHARS:
            return None
    return OutputConfig(example=_schema_example(schema), schema=schema)


def _mcp_402_resource(request: Request, tool_name: str | None = None) -> dict:
    settings = get_settings()
    base_url = public_base_url(request, settings)
    description = _MCP_SERVICE_DESCRIPTION
    if tool_name:
        from tools import registry

        tool = registry.get(tool_name)
        if tool is not None:
            # The Bazaar catalogs each (resource, toolName) listing with resource.description, so a shared
            # gateway blurb would make every tool listing match the same searches.
            description = _bazaar_resource_description(f"Teardrop {tool.name}: {tool.description}")
    return {
        "url": f"{base_url}/tools/mcp",
        "description": description,
        "mimeType": "application/json",
        **service_metadata(settings),
    }


def _mcp_402_extensions(tool_name: str | None = None) -> dict:
    from tools import registry

    tool = registry.get(tool_name) if tool_name else None
    if tool is not None:
        # Bazaar keys MCP listings on (resource, toolName), so each tool gets its own entry.
        return declare_mcp_discovery_extension(
            DeclareMcpDiscoveryConfig(
                tool_name=tool.name,
                description=_bazaar_description(tool.description),
                transport="streamable-http",
                input_schema=flatten_embedded_json_schema(tool.input_schema.model_json_schema()),
                output=_bazaar_output(tool.name, tool.version),
            )
        )
    extension = declare_discovery_extension(
        input=_MCP_BAZAAR_INPUT_EXAMPLE,
        input_schema=_MCP_BAZAAR_INPUT_SCHEMA,
        body_type="json",
        output=OutputConfig(example=_MCP_BAZAAR_OUTPUT_EXAMPLE),
    )
    extension["bazaar"]["info"]["input"]["method"] = "POST"
    return extension
