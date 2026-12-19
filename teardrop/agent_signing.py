# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Broadcast user-authorized EIP-3009 USDC transfers under Teardrop policy.

The relayer key pays gas only. Transfer bounds are enforced by the USDC contract
against the user's signature; Teardrop can only broadcast an authorization that
was pre-registered under a session grant.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx
from eth_abi import encode as abi_encode
from eth_account import Account
from web3 import Web3

from teardrop import session_grants
from teardrop.agent_wallets import _rpc_url_for_chain, verify_usdc_transfer
from teardrop.config import get_settings, usdc_address_for_chain
from teardrop.session_grants import (
    AuthorizationDestinationInvalid,
    ExceedsPerTxCap,
    GrantExpired,
    GrantNotFound,
    GrantOrgMismatch,
    GrantRevoked,
    SessionAuthorization,
    SessionGrant,
)
from tools.definitions.simulate_transaction import SimulationCall, simulate_transaction

logger = logging.getLogger(__name__)

# keccak256("transferWithAuthorization(address,address,uint256,uint256,uint256,bytes32,bytes)")
_TRANSFER_WITH_AUTHORIZATION_SELECTOR = "0xcf092995"
_ABI_TYPES = ["address", "address", "uint256", "uint256", "uint256", "bytes32", "bytes"]


class AgentSigningDisabled(Exception):
    """Agent signing is disabled or the relayer key is not configured."""


class SimulationMismatch(Exception):
    """Simulated USDC movement differs from the authorized payment."""


class TransferVerificationFailed(Exception):
    """Broadcast transaction reverted on-chain."""


def _encode_transfer_with_authorization(
    grant: SessionGrant, authorization: SessionAuthorization, amount_usdc: int, recipient: str
) -> str:
    args = (
        grant.owner_address,
        recipient,
        amount_usdc,
        authorization.valid_after,
        authorization.valid_before,
        bytes.fromhex(authorization.nonce.removeprefix("0x")),
        bytes.fromhex(authorization.signature.removeprefix("0x")),
    )
    return _TRANSFER_WITH_AUTHORIZATION_SELECTOR + abi_encode(_ABI_TYPES, args).hex()


async def _verify_simulation(
    *,
    relayer_address: str,
    recipient: str,
    usdc_address: str,
    calldata: str,
    chain_id: int,
    amount_usdc: int,
) -> None:
    """Require a successful call and exactly the authorized USDC delta.

    ``simulate_transaction`` reports balance changes only relative to its
    ``from_address``. The first call mirrors the real broadcaster for call status;
    the second observes the recipient's Transfer credit (+value_usdc).
    """
    call = SimulationCall(to=usdc_address, data=calldata)
    for sender in (relayer_address, recipient):
        result = await simulate_transaction(from_address=sender, calls=[call], chain_id=chain_id)
        outcomes = result.get("calls") or []
        if not result.get("all_succeeded") or any(outcome.get("status") != "success" for outcome in outcomes):
            raise SimulationMismatch("Authorized transfer reverted during simulation")

        if sender == relayer_address:
            continue
        deltas = [
            change
            for change in (result.get("balance_changes") or [])
            if str(change.get("token", "")).lower() == usdc_address.lower()
        ]
        if len(deltas) != 1 or int(deltas[0].get("delta_raw", "0")) != amount_usdc:
            raise SimulationMismatch("Simulated recipient USDC delta does not match the authorization")


async def _rpc(client: httpx.AsyncClient, rpc_url: str, method: str, params: list[Any]) -> Any:
    response = await client.post(
        rpc_url,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
    )
    response.raise_for_status()
    payload = response.json()
    error = payload.get("error")
    if error:
        raise RuntimeError(f"RPC {method} failed: {str(error)[:200]}")
    return payload.get("result")


async def _broadcast_transaction(*, rpc_url: str, private_key: str, to: str, data: str, chain_id: int) -> str:
    """Sign and broadcast a gas-only relayer transaction; return its tx hash."""
    account = Account.from_key(private_key)
    async with httpx.AsyncClient(timeout=15.0) as client:
        nonce = await _rpc(client, rpc_url, "eth_getTransactionCount", [account.address, "pending"])
        gas_price = await _rpc(client, rpc_url, "eth_gasPrice", [])
        gas_limit = await _rpc(
            client,
            rpc_url,
            "eth_estimateGas",
            [{"from": account.address, "to": to, "data": data}],
        )
        signed = account.sign_transaction(
            {
                "nonce": int(str(nonce), 16),
                "gasPrice": int(str(gas_price), 16),
                "gas": int(str(gas_limit), 16),
                "to": Web3.to_checksum_address(to),
                "value": 0,
                "data": data,
                "chainId": chain_id,
            }
        )
        return str(await _rpc(client, rpc_url, "eth_sendRawTransaction", [signed.raw_transaction.to_0x_hex()]))


async def execute_authorized_payment(grant_id: str, to_address: str, amount_usdc: int, *, org_id: str) -> dict[str, Any]:
    """Consume one pre-signed authorization and broadcast its USDC transfer.

    Returns ``{"tx_hash": ..., "value_usdc": ...}``. Never holds user funds:
    the relayer key signs gas only.
    """
    settings = get_settings()
    if not settings.agent_signing_enabled or not settings.agent_signing_relayer_private_key.strip():
        raise AgentSigningDisabled("Agent signing is disabled or the relayer key is not configured")

    try:
        amount = int(amount_usdc)
    except (TypeError, ValueError) as exc:
        raise ExceedsPerTxCap("amount_usdc must be an integer atomic USDC amount") from exc
    if amount <= 0:
        raise ExceedsPerTxCap("amount_usdc must be positive")

    if not org_id:
        raise GrantOrgMismatch("Trusted org context is unavailable")
    grant = await session_grants.get_grant(grant_id)
    if grant is None:
        raise GrantNotFound("Grant not found")
    if grant.org_id != org_id:
        raise GrantOrgMismatch("Grant belongs to a different organization")
    if grant.status != "active":
        raise GrantRevoked("Grant has been revoked")
    if grant.expires_at <= datetime.now(timezone.utc):
        raise GrantExpired("Grant has expired")

    try:
        recipient = Web3.to_checksum_address(to_address)
    except (TypeError, ValueError) as exc:
        raise AuthorizationDestinationInvalid("to_address must be a valid EVM address") from exc
    if recipient.lower() not in {destination.lower() for destination in grant.destinations}:
        raise AuthorizationDestinationInvalid("Recipient is not in the grant destination allowlist")

    cap = min(grant.rolling_24h_cap_usdc, settings.session_grant_daily_cap_usdc)
    authorization = await session_grants.consume_authorization(grant_id, recipient, amount, global_daily_cap_usdc=cap)
    relayer = Account.from_key(settings.agent_signing_relayer_private_key)
    usdc_address = usdc_address_for_chain(grant.chain_id)
    calldata = _encode_transfer_with_authorization(grant, authorization, amount, recipient)

    try:
        await _verify_simulation(
            relayer_address=relayer.address,
            recipient=recipient,
            usdc_address=usdc_address,
            calldata=calldata,
            chain_id=grant.chain_id,
            amount_usdc=amount,
        )
    except SimulationMismatch:
        await session_grants.mark_authorization_failed(authorization.id)
        await session_grants.record_grant_event(
            org_id=grant.org_id,
            grant_id=grant.id,
            event_type="simulation_mismatch",
            actor_id="agent_signing",
            amount_usdc=amount,
            detail={"nonce": authorization.nonce, "to_address": recipient},
        )
        raise

    tx_hash = await _broadcast_transaction(
        rpc_url=_rpc_url_for_chain(grant.chain_id),
        private_key=settings.agent_signing_relayer_private_key,
        to=usdc_address,
        data=calldata,
        chain_id=grant.chain_id,
    )
    await session_grants.set_authorization_tx_hash(authorization.id, tx_hash)
    await session_grants.record_grant_event(
        org_id=grant.org_id,
        grant_id=grant.id,
        event_type="payment_broadcast",
        actor_id="agent_signing",
        amount_usdc=amount,
        detail={"nonce": authorization.nonce, "tx_hash": tx_hash, "to_address": recipient},
    )

    if not await verify_usdc_transfer(tx_hash, chain_id=grant.chain_id):
        await session_grants.record_grant_event(
            org_id=grant.org_id,
            grant_id=grant.id,
            event_type="payment_reverted",
            actor_id="agent_signing",
            amount_usdc=amount,
            detail={"tx_hash": tx_hash},
        )
        raise TransferVerificationFailed(f"Transfer transaction {tx_hash} reverted on-chain")

    return {"tx_hash": tx_hash, "value_usdc": amount}
