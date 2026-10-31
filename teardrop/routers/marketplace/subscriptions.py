# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Marketplace subscription routes: pin/unpin community tools for the org's /agent/run tool set."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse

from teardrop.dependencies import (
    require_auth,
)
from teardrop.routers.marketplace.schemas import (
    MarketplaceSubscriptionListResponse,
    MarketplaceSubscriptionResponse,
    SubscribeRequest,
    UnsubscribeResponse,
)

router = APIRouter()


@router.post(
    "/marketplace/subscriptions",
    tags=["Marketplace"],
    response_model=MarketplaceSubscriptionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def subscribe_to_marketplace_tool(
    body: SubscribeRequest,
    payload: dict = Depends(require_auth),
) -> JSONResponse:
    """Pin a community tool for the authenticated org's /agent/run tool set.

    The legacy subscription route selects agent tools, not recurring payments.
    Direct /tools/mcp calls do not require a pin and retain authentication and
    billing requirements. Pinning does not guarantee runtime injection or execution.
    """
    from marketplace import PlatformToolSubscriptionError, SelfSubscribeError, subscribe_to_tool

    org_id: str = payload.get("org_id", "")
    try:
        sub = await subscribe_to_tool(org_id, body.qualified_tool_name)
    except PlatformToolSubscriptionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except SelfSubscribeError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content={
            "id": sub.id,
            "org_id": sub.org_id,
            "qualified_tool_name": sub.qualified_tool_name,
            "is_active": sub.is_active,
            "subscribed_at": sub.subscribed_at.isoformat(),
        },
    )


@router.get("/marketplace/subscriptions", tags=["Marketplace"], response_model=MarketplaceSubscriptionListResponse)
async def list_marketplace_subscriptions(
    payload: dict = Depends(require_auth),
) -> JSONResponse:
    """List the authenticated org's active community tool pins for /agent/run, not direct MCP access grants."""
    from marketplace import get_org_subscriptions

    org_id: str = payload.get("org_id", "")
    subs = await get_org_subscriptions(org_id)
    return JSONResponse(
        content={
            "subscriptions": [
                {
                    "id": s.id,
                    "qualified_tool_name": s.qualified_tool_name,
                    "subscribed_at": s.subscribed_at.isoformat(),
                }
                for s in subs
            ]
        }
    )


@router.delete("/marketplace/subscriptions/{subscription_id}", tags=["Marketplace"], response_model=UnsubscribeResponse)
async def unsubscribe_from_marketplace_tool(
    subscription_id: str,
    payload: dict = Depends(require_auth),
) -> JSONResponse:
    """Unpin a community tool from the org's /agent/run selection without revoking direct MCP access."""
    from marketplace import unsubscribe_from_tool

    org_id: str = payload.get("org_id", "")
    ok = await unsubscribe_from_tool(subscription_id, org_id)
    if not ok:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Subscription not found.")
    return JSONResponse(content={"unsubscribed": True})
