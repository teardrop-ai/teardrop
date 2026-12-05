# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Agent tool inventory and exclusion routes."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from billing import get_current_pricing, get_tool_pricing_overrides, resolve_tool_cost
from org_tools import list_org_tools
from teardrop.agent_schemas import _normalize_exclusion_name
from teardrop.dependencies import _require_org_id, require_auth
from teardrop.tool_exclusions import add_org_tool_exclusion, list_org_tool_exclusions, remove_org_tool_exclusion

router = APIRouter()


class AgentToolItem(BaseModel):
    """Agent-run tool inventory entry; inclusion does not guarantee executability or authorize payment."""

    name: str
    qualified_name: str
    source: Literal["org"] = Field(..., description="Tool source: org-owned tool.")
    access_mode: Literal["included"] = Field(
        ...,
        description="Agent-run selection. Inclusion does not mean free or payment-authorized.",
    )
    display_name: str
    description: str
    cost_usdc: int
    input_schema: dict[str, Any]


@router.get("/agent/tools", tags=["Agent"], response_model=list[AgentToolItem])
async def list_agent_tools(
    payload: dict = Depends(require_auth),
) -> JSONResponse:
    """Return the org-owned tool inventory.

    Inventory does not guarantee runtime injection or execution: schema drift,
    tool policy, or runtime failures can prevent use. Billing applies separately.
    """
    org_id = _require_org_id(payload)

    tool_overrides = await get_tool_pricing_overrides()
    pricing = await get_current_pricing()
    default_cost = pricing.tool_call_cost if pricing else 0

    org_tools = await list_org_tools(org_id)

    tools: list[AgentToolItem] = []

    for tool in org_tools:
        if not tool.is_active:
            continue
        qualified_name = f"org/{tool.name}"
        cost_usdc = await resolve_tool_cost(tool.name, tool_overrides, default_cost)
        tools.append(
            AgentToolItem(
                name=tool.name,
                qualified_name=qualified_name,
                source="org",
                access_mode="included",
                display_name=tool.name,
                description=tool.description,
                cost_usdc=cost_usdc,
                input_schema=tool.input_schema,
            )
        )

    return JSONResponse(content={"tools": [t.model_dump() for t in tools]})


class ToolExclusionRequest(BaseModel):
    tool_name: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="Internal tool name to exclude (unprefixed, e.g. 'web_search', not 'platform/web_search').",
    )


class ToolExclusionListResponse(BaseModel):
    tool_names: list[str] = Field(..., description="Persisted tool exclusions for the authenticated org.")


class ToolExclusionActionResponse(BaseModel):
    status: Literal["added"] = Field(..., description="Outcome of the exclusion write.")
    tool_name: str = Field(..., description="Normalized (unprefixed) tool name that was excluded.")


class ToolExclusionRemovedResponse(BaseModel):
    status: Literal["removed"]
    tool_name: str = Field(..., description="Normalized (unprefixed) tool name that was removed.")


@router.get("/agent/tool-exclusions", tags=["Agent"], response_model=ToolExclusionListResponse)
async def get_agent_tool_exclusions(
    payload: dict = Depends(require_auth),
) -> JSONResponse:
    """List the authenticated org's persisted tool exclusions."""
    org_id = _require_org_id(payload, "No org_id in token — tool exclusions require an org-scoped credential.")
    tool_names = await list_org_tool_exclusions(org_id)
    return JSONResponse(content={"tool_names": tool_names})


@router.post("/agent/tool-exclusions", tags=["Agent"], response_model=ToolExclusionActionResponse)
async def create_agent_tool_exclusion(
    body: ToolExclusionRequest,
    payload: dict = Depends(require_auth),
) -> JSONResponse:
    """Persist a tool exclusion for the authenticated org."""
    org_id = _require_org_id(payload, "No org_id in token — tool exclusions require an org-scoped credential.")
    normalized = _normalize_exclusion_name(body.tool_name.strip())
    try:
        await add_org_tool_exclusion(org_id, normalized)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return JSONResponse(content={"status": "added", "tool_name": normalized})


@router.delete("/agent/tool-exclusions/{tool_name}", tags=["Agent"], response_model=ToolExclusionRemovedResponse)
async def delete_agent_tool_exclusion(
    tool_name: str,
    payload: dict = Depends(require_auth),
) -> JSONResponse:
    """Remove a persisted tool exclusion for the authenticated org."""
    org_id = _require_org_id(payload, "No org_id in token — tool exclusions require an org-scoped credential.")
    normalized = _normalize_exclusion_name(tool_name.strip())
    removed = await remove_org_tool_exclusion(org_id, normalized)
    if not removed:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tool exclusion not found.")
    return JSONResponse(content={"status": "removed", "tool_name": normalized})
