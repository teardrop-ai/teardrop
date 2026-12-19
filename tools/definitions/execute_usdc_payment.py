# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Broadcast a user-authorized EIP-3009 USDC transfer under a session grant."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator
from web3 import Web3

from tools.registry import ToolDefinition


class ExecuteUsdcPaymentInput(BaseModel):
    grant_id: str = Field(..., min_length=1, max_length=64, description="Registered session grant id")
    to_address: str = Field(..., description="Recipient allowlisted on the grant (0x…)")
    amount_usdc: int = Field(..., gt=0, le=9_223_372_036_854_775_807, description="Amount in atomic USDC")

    @field_validator("to_address")
    @classmethod
    def _validate_to_address(cls, value: str) -> str:
        try:
            return Web3.to_checksum_address(value.strip())
        except (TypeError, ValueError) as exc:
            raise ValueError("to_address must be a valid 20-byte EVM address") from exc


class ExecuteUsdcPaymentOutput(BaseModel):
    tx_hash: str = Field(..., description="Broadcast transaction hash")
    value_usdc: int = Field(..., description="Atomic USDC transferred")


async def execute_usdc_payment(grant_id: str, to_address: str, amount_usdc: int) -> dict[str, object]:
    """Execute one pre-authorized USDC payment; returns its tx hash and amount."""
    from agent.runtime_context import get_agent_run_context
    from teardrop.agent_signing import execute_authorized_payment
    from teardrop.mcp_gateway._org_context import get_caller_org_id

    try:
        org_id = get_agent_run_context().org_id
    except RuntimeError:
        org_id = get_caller_org_id()
    if not org_id:
        from teardrop.session_grants import GrantOrgMismatch

        raise GrantOrgMismatch("Trusted org context is unavailable")
    result = await execute_authorized_payment(grant_id, to_address, amount_usdc, org_id=org_id)
    return {"tx_hash": result["tx_hash"], "value_usdc": int(result["value_usdc"])}


TOOL = ToolDefinition(
    name="execute_usdc_payment",
    version="1.0.0",
    description=(
        "Broadcast a pre-signed EIP-3009 USDC transfer under a registered session grant and return the "
        "transaction hash plus the atomic amount moved. The relayer pays gas only; the USDC contract "
        "enforces the user's signed recipient, amount, nonce, and validity window."
    ),
    tags=["payments", "usdc", "web3", "eip3009"],
    use_when=(
        "Select when the user has pre-signed an EIP-3009 transferWithAuthorization and an active session "
        "grant id is available for that amount and recipient. Use once per authorization; any later call "
        "with the same nonce is rejected. Prefer simulate_transaction first when the transfer has never "
        "been simulated, and get_erc20_balance to confirm spendable USDC."
    ),
    limitations=(
        "MCP callers need an authenticated org. Moves real USDC and cannot be undone. Requires a registered, "
        "unrevoked grant, a matching unused "
        "authorization, a successful simulation, and a gas-funded relayer; chains are limited to those "
        "with configured Circle USDC contracts. No native ETH, no other ERC-20s, and no transfers to "
        "addresses outside the grant allowlist. EIP-3009 is unavailable on some USDC deployments; use an "
        "EIP-2612 permit plus transferFrom flow where that is the supported primitive."
    ),
    alternatives=["simulate_transaction", "get_erc20_balance", "get_wallet_portfolio"],
    input_schema=ExecuteUsdcPaymentInput,
    output_schema=ExecuteUsdcPaymentOutput,
    show_on_agent_card=False,
    catalog_visible=False,
    requires_org_context=True,
    implementation=execute_usdc_payment,
)
