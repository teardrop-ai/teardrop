# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Marketplace author routes: settlement-wallet config, earnings and balance (atomic USDC),
and withdrawals to the settlement wallet.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse

from marketplace import (
    get_author_balance,
    get_author_config,
    get_author_earnings_by_tool,
    get_author_earnings_history,
    request_withdrawal,
    set_author_config,
)
from teardrop.config import get_settings
from teardrop.dependencies import (
    _require_org_id,
    require_auth,
    require_settlement_wallet_auth,
)
from teardrop.rate_limit import _enforce_rate_limit
from teardrop.routers.marketplace.schemas import (
    MarketplaceAuthorConfigResponse,
    MarketplaceBalanceResponse,
    MarketplaceEarningsByToolResponse,
    MarketplaceEarningsResponse,
    MarketplaceWithdrawalResponse,
    MarketplaceWithdrawalsListResponse,
    SetAuthorConfigRequest,
    WithdrawRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter()


# ─── Author Config (settlement wallet payout destination) ─────────────────


@router.post("/marketplace/author-config", tags=["Marketplace"], response_model=MarketplaceAuthorConfigResponse)
async def set_marketplace_author_config(
    body: SetAuthorConfigRequest,
    payload: dict = Depends(require_settlement_wallet_auth),
) -> JSONResponse:
    """Configure or update the marketplace author settings for the org.

    Admins or the owning SIWE wallet may configure the payout destination.
    """
    s = get_settings()
    if not s.marketplace_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Marketplace disabled.")

    org_id = _require_org_id(payload)

    if payload.get("role") != "admin":
        from marketplace.models import normalize_eip55_address

        requested_wallet, wallet_error = normalize_eip55_address(body.settlement_wallet)
        authenticated_address = payload.get("address")
        if isinstance(authenticated_address, str):
            authenticated_wallet, authenticated_error = normalize_eip55_address(authenticated_address)
        else:
            authenticated_wallet, authenticated_error = None, "Missing authenticated wallet"
        if wallet_error is not None or authenticated_error is not None or requested_wallet != authenticated_wallet:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Settlement wallet must match the authenticated wallet.",
            )

    try:
        config = await set_author_config(
            org_id=org_id,
            settlement_wallet=body.settlement_wallet,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))

    logger.info(
        "marketplace_settlement_wallet_set org=%s by=%s wallet=%s",
        org_id,
        payload["sub"],
        f"{config.settlement_wallet[:6]}...{config.settlement_wallet[-4:]}",
    )

    return JSONResponse(
        content={
            "org_id": config.org_id,
            "settlement_wallet": config.settlement_wallet,
            "created_at": config.created_at.isoformat(),
            "updated_at": config.updated_at.isoformat(),
        }
    )


@router.get("/marketplace/author-config", tags=["Marketplace"], response_model=MarketplaceAuthorConfigResponse)
async def get_marketplace_author_config_endpoint(
    payload: dict = Depends(require_auth),
) -> JSONResponse:
    """Get the marketplace author configuration for the authenticated org."""
    org_id = _require_org_id(payload)

    config = await get_author_config(org_id)
    if config is None:
        return JSONResponse(
            content={
                "org_id": org_id,
                "settlement_wallet": None,
                "created_at": None,
                "updated_at": None,
            }
        )

    return JSONResponse(
        content={
            "org_id": config.org_id,
            "settlement_wallet": config.settlement_wallet,
            "created_at": config.created_at.isoformat(),
            "updated_at": config.updated_at.isoformat(),
        }
    )


@router.get("/marketplace/balance", tags=["Marketplace"], response_model=MarketplaceBalanceResponse)
async def get_marketplace_balance(
    payload: dict = Depends(require_auth),
) -> JSONResponse:
    """Get the pending (unwithdrawn) earnings balance for the authenticated org."""
    org_id = _require_org_id(payload)

    balance = await get_author_balance(org_id)
    return JSONResponse(content={"org_id": org_id, "balance_usdc": balance})


@router.get("/marketplace/earnings", tags=["Marketplace"], response_model=MarketplaceEarningsResponse)
async def get_marketplace_earnings(
    payload: dict = Depends(require_auth),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    tool_name: str | None = Query(default=None, max_length=64),
) -> JSONResponse:
    """Get paginated earnings history for the authenticated org.

    Optionally filter by ``tool_name`` to see earnings for a specific tool.
    """
    from shared.pagination import parse_cursor

    org_id = _require_org_id(payload)
    cursor_dt = parse_cursor(cursor)

    earnings, next_cursor = await get_author_earnings_history(org_id, cursor=cursor_dt, limit=limit, tool_name=tool_name)
    return JSONResponse(
        content={
            "earnings": [
                {
                    "id": e.id,
                    "tool_name": e.tool_name,
                    "caller_org_id": e.caller_org_id,
                    "total_cost_usdc": e.amount_usdc,
                    "author_share_usdc": e.author_share_usdc,
                    "platform_share_usdc": e.platform_share_usdc,
                    "status": e.status,
                    "created_at": e.created_at.isoformat(),
                }
                for e in earnings
            ],
            "next_cursor": next_cursor,
        }
    )


@router.get("/marketplace/earnings/by-tool", tags=["Marketplace"], response_model=MarketplaceEarningsByToolResponse)
async def get_marketplace_earnings_by_tool_endpoint(
    payload: dict = Depends(require_auth),
) -> JSONResponse:
    """Return per-tool earnings aggregates for the authenticated org."""
    s = get_settings()
    if not s.marketplace_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Marketplace disabled.")

    org_id = _require_org_id(payload)
    tools = await get_author_earnings_by_tool(org_id)
    return JSONResponse(
        content={
            "tools": [
                {
                    "tool_name": tool.tool_name,
                    "total_calls": tool.total_calls,
                    "total_amount_usdc": tool.total_amount_usdc,
                    "total_author_share_usdc": tool.total_author_share_usdc,
                    "pending_author_share_usdc": tool.pending_author_share_usdc,
                    "settled_author_share_usdc": tool.settled_author_share_usdc,
                    "total_platform_share_usdc": tool.total_platform_share_usdc,
                }
                for tool in tools
            ]
        }
        # ─── Author Withdrawals (on-chain USDC payout to settlement wallet) ────────
    )


@router.post(
    "/marketplace/withdraw",
    tags=["Marketplace"],
    response_model=MarketplaceWithdrawalResponse,
    status_code=status.HTTP_201_CREATED,
)
async def request_marketplace_withdrawal(
    body: WithdrawRequest,
    payload: dict = Depends(require_settlement_wallet_auth),
) -> JSONResponse:
    """Admins or machine-org SIWE owners withdraw to the configured settlement wallet."""
    s = get_settings()
    org_id = _require_org_id(payload)

    await _enforce_rate_limit(
        f"marketplace:withdraw:{org_id}",
        s.rate_limit_auth_rpm,
        detail="Rate limit exceeded for withdrawal requests.",
    )

    try:
        withdrawal = await request_withdrawal(org_id, body.amount_usdc)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))

    logger.info(
        "marketplace_withdrawal_requested org=%s by=%s id=%s amount_usdc=%s",
        org_id,
        payload["sub"],
        withdrawal.id,
        withdrawal.amount_usdc,
    )

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content={
            "id": withdrawal.id,
            "org_id": withdrawal.org_id,
            "amount_usdc": withdrawal.amount_usdc,
            "wallet": withdrawal.wallet,
            "status": withdrawal.status,
            "created_at": withdrawal.created_at.isoformat(),
        },
    )


@router.get("/marketplace/withdrawals", tags=["Marketplace"], response_model=MarketplaceWithdrawalsListResponse)
async def get_marketplace_withdrawals(
    payload: dict = Depends(require_auth),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> JSONResponse:
    """Get paginated withdrawal history (all statuses) for the authenticated org."""
    from marketplace import list_org_withdrawals
    from shared.pagination import parse_cursor

    org_id = _require_org_id(payload)
    cursor_dt = parse_cursor(cursor)

    withdrawals, next_cursor = await list_org_withdrawals(org_id, limit=limit, cursor=cursor_dt)
    return JSONResponse(
        content={
            "withdrawals": [
                {
                    "id": w.id,
                    "amount_usdc": w.amount_usdc,
                    "wallet": w.wallet,
                    "tx_hash": w.tx_hash,
                    "status": w.status,
                    "created_at": w.created_at.isoformat(),
                    "settled_at": w.settled_at.isoformat() if w.settled_at else None,
                }
                for w in withdrawals
            ],
            "next_cursor": next_cursor,
        }
    )
