# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""get_eth_balance – fetch native ETH/Base-ETH balance for an address."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field
from web3 import Web3

from tools._internals._web3_helpers import get_web3
from tools.registry import ToolDefinition

# ─── Schemas ──────────────────────────────────────────────────────────────────


class GetEthBalanceInput(BaseModel):
    address: str = Field(..., description="Ethereum address (0x…)")
    chain_id: int = Field(default=1, description="Chain ID (1=Ethereum, 8453=Base)")


class GetEthBalanceOutput(BaseModel):
    address: str
    balance_wei: str
    balance_eth: str
    chain_id: int


# ─── Implementation ──────────────────────────────────────────────────────────


async def get_eth_balance(address: str, chain_id: int = 1) -> dict[str, Any]:
    """Return the native ETH balance in both wei and ether."""
    if not Web3.is_checksum_address(address):
        raise ValueError(
            f"Address '{address}' is not a valid EIP-55 checksum address. Use Web3.to_checksum_address() to convert it first."
        )
    w3 = get_web3(chain_id)
    checksum = Web3.to_checksum_address(address)
    balance_wei = await w3.eth.get_balance(checksum)
    balance_eth = Web3.from_wei(balance_wei, "ether")
    return {
        "address": checksum,
        "balance_wei": str(balance_wei),
        "balance_eth": str(balance_eth),
        "chain_id": chain_id,
    }


# ─── Tool definition ─────────────────────────────────────────────────────────

TOOL = ToolDefinition(
    name="get_eth_balance",
    version="1.0.0",
    description=(
        "Get the exact on-chain native ETH balance of an address on Ethereum or Base, in wei and ether. "
        "get_wallet_portfolio already includes native ETH in its holdings — call this only for a "
        "standalone balance without a portfolio scan."
    ),
    tags=["web3", "ethereum", "balance"],
    use_when=(
        "Use when a wallet's gas-availability or standalone ETH amount must be verified block-accurately. "
        "Do not call after or alongside get_wallet_portfolio — the holdings list already includes native ETH."
    ),
    limitations=(
        "Native ETH only; ERC-20 balances require get_erc20_balance. Requires an EIP-55 checksummed address. "
        "Ethereum mainnet and Base only."
    ),
    alternatives=["get_wallet_portfolio", "get_erc20_balance"],
    input_schema=GetEthBalanceInput,
    output_schema=GetEthBalanceOutput,
    show_on_agent_card=False,
    catalog_visible=False,
    implementation=get_eth_balance,
)
