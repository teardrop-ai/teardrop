# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Marketplace REST routes, one module per sub-domain.

  author.py         settlement-wallet config, earnings/balance (atomic USDC), withdrawals
  catalog.py        public catalog browsing, quotes, author discovery, tool feedback, llms.txt
  subscriptions.py  pin/unpin community tools for /agent/run
  schemas.py        request/response models

Sub-routers are included in their original declaration order so route matching is unchanged.
Sibling marketplace routers:
  * ``teardrop.routers.marketplace_import`` — MCP import preview/publish
  * ``teardrop.routers.marketplace_agents`` — A2A agent registration + directory
"""

from __future__ import annotations

from fastapi import APIRouter

from teardrop.routers.marketplace import author, catalog, subscriptions
from teardrop.routers.marketplace.schemas import (
    MarketplaceAuthorConfigResponse,
    MarketplaceAuthorIndexResponse,
    MarketplaceAuthorProfileResponse,
    MarketplaceAuthorSummary,
    MarketplaceBalanceResponse,
    MarketplaceCatalogDetailResponse,
    MarketplaceCatalogResponse,
    MarketplaceDelegationQuoteResponse,
    MarketplaceEarningEntry,
    MarketplaceEarningsByToolEntry,
    MarketplaceEarningsByToolResponse,
    MarketplaceEarningsResponse,
    MarketplaceQuoteResponse,
    MarketplaceSubscriptionItem,
    MarketplaceSubscriptionListResponse,
    MarketplaceSubscriptionResponse,
    MarketplaceToolSummary,
    MarketplaceWithdrawalHistoryItem,
    MarketplaceWithdrawalResponse,
    MarketplaceWithdrawalsListResponse,
    RunFeedbackRequest,
    RunFeedbackResponse,
    SetAuthorConfigRequest,
    SubscribeRequest,
    UnsubscribeResponse,
    WithdrawRequest,
)

router = APIRouter()
router.include_router(author.router)
router.include_router(catalog.router)
router.include_router(subscriptions.router)

__all__ = [
    "MarketplaceAuthorConfigResponse",
    "MarketplaceAuthorIndexResponse",
    "MarketplaceAuthorProfileResponse",
    "MarketplaceAuthorSummary",
    "MarketplaceBalanceResponse",
    "MarketplaceCatalogDetailResponse",
    "MarketplaceCatalogResponse",
    "MarketplaceDelegationQuoteResponse",
    "MarketplaceEarningEntry",
    "MarketplaceEarningsByToolEntry",
    "MarketplaceEarningsByToolResponse",
    "MarketplaceEarningsResponse",
    "MarketplaceQuoteResponse",
    "MarketplaceSubscriptionItem",
    "MarketplaceSubscriptionListResponse",
    "MarketplaceSubscriptionResponse",
    "MarketplaceToolSummary",
    "MarketplaceWithdrawalHistoryItem",
    "MarketplaceWithdrawalResponse",
    "MarketplaceWithdrawalsListResponse",
    "RunFeedbackRequest",
    "RunFeedbackResponse",
    "SetAuthorConfigRequest",
    "SubscribeRequest",
    "UnsubscribeResponse",
    "WithdrawRequest",
    "router",
]
