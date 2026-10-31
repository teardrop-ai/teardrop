# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Request/response models for the marketplace REST routes."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class SetAuthorConfigRequest(BaseModel):
    settlement_wallet: str = Field(..., min_length=42, max_length=42)


class MarketplaceAuthorConfigResponse(BaseModel):
    org_id: str
    settlement_wallet: str | None = None
    created_at: str | None = Field(default=None, description="ISO 8601 timestamp; null if unconfigured.")
    updated_at: str | None = Field(default=None, description="ISO 8601 timestamp; null if unconfigured.")


class MarketplaceBalanceResponse(BaseModel):
    org_id: str
    balance_usdc: int


class MarketplaceEarningEntry(BaseModel):
    id: str
    tool_name: str
    caller_org_id: str
    total_cost_usdc: int
    author_share_usdc: int
    platform_share_usdc: int
    status: str
    created_at: str = Field(..., description="ISO 8601 timestamp.")


class MarketplaceEarningsResponse(BaseModel):
    earnings: list[MarketplaceEarningEntry]
    next_cursor: str | None = None


class MarketplaceEarningsByToolEntry(BaseModel):
    tool_name: str
    total_calls: int
    total_amount_usdc: int
    total_author_share_usdc: int
    pending_author_share_usdc: int
    settled_author_share_usdc: int
    total_platform_share_usdc: int


class MarketplaceEarningsByToolResponse(BaseModel):
    tools: list[MarketplaceEarningsByToolEntry]


class WithdrawRequest(BaseModel):
    amount_usdc: int = Field(..., gt=0)


class MarketplaceWithdrawalResponse(BaseModel):
    id: str
    org_id: str
    amount_usdc: int
    wallet: str
    status: str
    created_at: str = Field(..., description="ISO 8601 timestamp.")


class MarketplaceWithdrawalHistoryItem(BaseModel):
    id: str
    amount_usdc: int
    wallet: str
    tx_hash: str | None = None
    status: str
    created_at: str = Field(..., description="ISO 8601 timestamp.")
    settled_at: str | None = Field(default=None, description="ISO 8601 timestamp; null until settled.")


class MarketplaceWithdrawalsListResponse(BaseModel):
    withdrawals: list[MarketplaceWithdrawalHistoryItem]
    next_cursor: str | None = None


class MarketplaceToolSummary(BaseModel):
    name: str
    qualified_name: str
    tool_name: str
    display_name: str
    description: str = Field(..., description="Marketplace-facing description.")
    short_description: str = Field(..., description="Internal/short description.")
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None = Field(default=None, description="JSON Schema of the tool result, when declared.")
    cost_usdc: int = Field(..., description="Effective per-call price in atomic USDC, as billed.")
    tool_type: str
    category: str
    total_calls: int
    reputation_score: float | None = Field(..., description="Null when the tool is unrated.")
    success_rate: float | None = Field(..., description="Posterior success estimate; null when the tool is unrated.")
    unique_caller_count: int | None = None
    health_status: str
    is_healthy: bool
    author: str = Field(..., description="Display name; kept for backward compatibility.")
    author_slug: str = Field(..., description="Canonical author org slug filter key.")


class MarketplaceCatalogResponse(BaseModel):
    tools: list[MarketplaceToolSummary]
    next_cursor: str | None = None


class MarketplaceCatalogDetailResponse(BaseModel):
    tool: MarketplaceToolSummary


class MarketplaceQuoteResponse(BaseModel):
    qualified_name: str
    price_usdc: int = Field(..., ge=0, le=100_000_000, description="Current price in atomic USDC.")
    currency: Literal["USDC"] = "USDC"
    source: Literal["override", "marketplace"]
    expires_at: str = Field(..., description="ISO 8601 advisory expiry matching the active pricing-cache TTL.")


class MarketplaceDelegationQuoteResponse(BaseModel):
    max_cost_usdc: int = Field(..., ge=0, le=100_000_000, description="Global per-delegation cost cap in atomic USDC.")
    platform_fee_bps: int = Field(..., ge=0, description="Platform fee on delegations in basis points.")
    effective_max_charge_usdc: int = Field(..., ge=0, le=100_000_000, description="Cap plus platform fee, in atomic USDC.")
    currency: Literal["USDC"] = "USDC"
    expires_at: str = Field(..., description="ISO 8601 advisory expiry matching the active pricing-cache TTL.")


class MarketplaceAuthorSummary(BaseModel):
    org_slug: str
    org_name: str
    tool_count: int
    total_calls: int


class MarketplaceAuthorIndexResponse(BaseModel):
    authors: list[MarketplaceAuthorSummary]
    next_cursor: str | None = None


class RunFeedbackRequest(BaseModel):
    run_id: str = Field(..., min_length=1, max_length=128)
    rating: int = Field(..., ge=-1, le=1, description="-1 (bad), 0 (neutral), or 1 (good)")
    comment: str = Field(default="", max_length=1000)


class RunFeedbackResponse(BaseModel):
    id: str = Field(..., description="Feedback record ID.")
    run_id: str
    qualified_tool_name: str = Field(..., description="'{org_slug}/{tool_name}' the feedback applies to.")
    rating: int = Field(..., ge=-1, le=1)
    created_at: str = Field(..., description="ISO 8601 creation timestamp.")


class MarketplaceAuthorProfileResponse(BaseModel):
    org_slug: str
    org_name: str
    tool_count: int
    total_calls: int
    tools: list[MarketplaceToolSummary]
    next_cursor: str | None = None


class SubscribeRequest(BaseModel):
    """Select a community tool for the org's agent runs; this does not authorize payment or direct MCP access."""

    qualified_tool_name: str = Field(..., min_length=3, max_length=128, pattern=r"^[a-z0-9_-]+/[a-z0-9_]+$")


class MarketplaceSubscriptionResponse(BaseModel):
    """An agent-run pin represented by legacy subscription fields, not a recurring payment plan."""

    id: str
    org_id: str
    qualified_tool_name: str
    is_active: bool
    subscribed_at: str = Field(..., description="ISO 8601 timestamp.")


class MarketplaceSubscriptionItem(BaseModel):
    """A pinned community tool; the legacy subscribed_at field records when the pin was selected."""

    id: str
    qualified_tool_name: str
    subscribed_at: str = Field(..., description="ISO 8601 timestamp.")


class MarketplaceSubscriptionListResponse(BaseModel):
    """Active agent-run pins under the legacy subscriptions key; not an execution guarantee."""

    subscriptions: list[MarketplaceSubscriptionItem]


class UnsubscribeResponse(BaseModel):
    unsubscribed: Literal[True]
