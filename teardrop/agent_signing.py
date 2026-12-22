# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Broadcast user-authorized EIP-3009 USDC transfers under Teardrop policy.

The relayer key pays gas only. Transfer bounds are enforced by the USDC contract
against the user's signature; Teardrop can only broadcast an authorization that
was pre-registered under a session grant.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx
from eth_abi import decode as abi_decode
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
# keccak256("nonces(address,bytes32)"); bool result is 32 bytes.
_NONCES_SELECTOR = "0xd7233651"
_CDP_RELAYER_NETWORKS = {1: "ethereum", 8453: "base", 84532: "base-sepolia"}


@dataclass(frozen=True)
class RelayerSigner:
    """Gas-only relayer identity. Private key exists only in local/dev mode."""

    mode: str
    address: str
    version: str
    private_key: str = field(default="", repr=False)


async def resolve_relayer_signer(*, chain_id: int | None = None) -> RelayerSigner:
    """Resolve the active relayer, failing closed on retired or missing config.

    ``cdp`` keeps the signing key inside Coinbase's TEE. ``local`` is an
    explicit dev fallback; ``auto`` prefers CDP when credentials and an
    account are configured. Authority-chain grants always use ``local`` so
    L1 authorization does not depend on CDP.
    """
    settings = get_settings()
    mode = settings.agent_signing_relayer_mode
    if mode not in {"auto", "cdp", "local"}:
        raise RuntimeError(f"Unsupported relayer signing mode: {mode}")
    retired = {item.strip().lower() for item in settings.agent_signing_relayer_retired_accounts.split(",") if item.strip()}
    version = settings.agent_signing_relayer_key_version.strip()
    if not version or version.lower() in retired:
        raise RuntimeError("Relayer key version is empty or retired")

    force_local = chain_id is not None and chain_id == settings.authority_chain_id
    account_ref = settings.agent_signing_relayer_cdp_account.strip()
    use_cdp = not force_local and (mode == "cdp" or (mode == "auto" and bool(settings.cdp_configured) and bool(account_ref)))
    if use_cdp:
        if not settings.cdp_configured:
            raise RuntimeError("CDP relayer requires CDP_API_KEY_ID, CDP_API_KEY_SECRET, and CDP_WALLET_SECRET")
        if not account_ref or account_ref.lower() in retired:
            raise RuntimeError("Active CDP relayer account is missing or retired")
        from cdp import CdpClient

        lookup = {"address": account_ref} if account_ref.startswith("0x") else {"name": account_ref}
        async with CdpClient() as cdp:
            account = await cdp.evm.get_account(**lookup)
        return RelayerSigner(mode="cdp", address=Web3.to_checksum_address(account.address), version=version)

    if mode == "cdp" and not force_local:
        raise RuntimeError("CDP relayer requires AGENT_SIGNING_RELAYER_CDP_ACCOUNT")
    key = settings.agent_signing_relayer_private_key.strip()
    if not key:
        if force_local:
            raise RuntimeError("Authority-chain grants require AGENT_SIGNING_RELAYER_PRIVATE_KEY (local relayer)")
        raise RuntimeError("No relayer signer configured; set a CDP account or a local private key")
    account = Account.from_key(key)
    if account.address.lower() in retired:
        raise RuntimeError("Active local relayer key is retired")
    logger.warning("agent_signing: using a local relayer key; configure CDP for TEE-held signing")
    return RelayerSigner(mode="local", address=Web3.to_checksum_address(account.address), version=version, private_key=key)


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


async def _broadcast_cdp_transaction(
    *,
    signer: RelayerSigner,
    rpc_url: str,
    to: str,
    data: str,
    chain_id: int,
    idempotency_key: str | None,
) -> str:
    """Broadcast through CDP. The relayer key never leaves Coinbase's TEE."""
    from cdp import CdpClient
    from eth_account.typed_transactions import DynamicFeeTransaction

    network = _CDP_RELAYER_NETWORKS.get(chain_id)
    if network is None:
        raise ValueError(f"CDP relayer does not support chain_id={chain_id}")
    async with httpx.AsyncClient(timeout=15.0) as client:
        nonce = await _rpc(client, rpc_url, "eth_getTransactionCount", [signer.address, "pending"])
        gas_limit = await _rpc(client, rpc_url, "eth_estimateGas", [{"from": signer.address, "to": to, "data": data}])
        gas_price = await _rpc(client, rpc_url, "eth_gasPrice", [])
    max_fee = int(str(gas_price), 16)
    transaction = DynamicFeeTransaction.from_dict(
        {
            "nonce": int(str(nonce), 16),
            "gas": int(str(gas_limit), 16),
            "maxFeePerGas": max_fee,
            "maxPriorityFeePerGas": min(max_fee, 1_000_000_000),
            "to": Web3.to_checksum_address(to),
            "value": 0,
            "data": data,
            "chainId": chain_id,
            "type": 2,
        }
    )
    async with CdpClient() as cdp:
        result = await cdp.evm.send_transaction(signer.address, transaction, network, idempotency_key=idempotency_key)
    if not isinstance(result, str) or not result.startswith("0x") or len(result) != 66:
        raise RuntimeError("CDP send_transaction returned an invalid tx hash")
    return result


async def _broadcast_transaction(
    *,
    signer: RelayerSigner,
    rpc_url: str,
    to: str,
    data: str,
    chain_id: int,
    idempotency_key: str | None = None,
) -> str:
    """Sign and broadcast a gas-only relayer transaction; return its tx hash."""
    if signer.mode == "cdp":
        return await _broadcast_cdp_transaction(
            signer=signer,
            rpc_url=rpc_url,
            to=to,
            data=data,
            chain_id=chain_id,
            idempotency_key=idempotency_key,
        )
    account = Account.from_key(signer.private_key)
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
        result = await _rpc(client, rpc_url, "eth_sendRawTransaction", [signed.raw_transaction.to_0x_hex()])
    if not isinstance(result, str) or not result.startswith("0x") or len(result) != 66:
        raise RuntimeError("eth_sendRawTransaction returned an invalid tx hash")
    return result


async def _authorization_nonce_used(*, rpc_url: str, usdc_address: str, owner: str, nonce: str) -> bool:
    """Read USDC.nonces(owner, nonce). Raises on RPC failure so callers fail closed."""
    calldata = (
        _NONCES_SELECTOR
        + abi_encode(
            ["address", "bytes32"],
            [Web3.to_checksum_address(owner), bytes.fromhex(nonce.removeprefix("0x"))],
        ).hex()
    )
    async with httpx.AsyncClient(timeout=15.0) as client:
        raw = await _rpc(client, rpc_url, "eth_call", [{"to": usdc_address, "data": calldata}, "latest"])
    if not isinstance(raw, str) or len(raw) != 66:
        raise RuntimeError("USDC nonces() returned an invalid eth_call result")
    return bool(abi_decode(["bool"], bytes.fromhex(raw.removeprefix("0x")))[0])


async def execute_authorized_payment(grant_id: str, to_address: str, amount_usdc: int, *, org_id: str) -> dict[str, Any]:
    """Consume one pre-signed authorization and broadcast its USDC transfer.

    Returns ``{"tx_hash": ..., "value_usdc": ...}``. Never holds user funds:
    the relayer key signs gas only.
    """
    settings = get_settings()
    if not settings.agent_signing_enabled:
        raise AgentSigningDisabled("Agent signing is disabled")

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

    # Resolve the signer before consuming an authorization: a broken or retired
    # key config must never burn the user's pre-signed payload.
    signer = await resolve_relayer_signer(chain_id=grant.chain_id)
    cap = min(grant.rolling_24h_cap_usdc, settings.session_grant_daily_cap_usdc)
    authorization = await session_grants.consume_authorization(grant_id, recipient, amount, global_daily_cap_usdc=cap)
    usdc_address = usdc_address_for_chain(grant.chain_id)
    calldata = _encode_transfer_with_authorization(grant, authorization, amount, recipient)

    tx_hash: str | None = None
    try:
        await _verify_simulation(
            relayer_address=signer.address,
            recipient=recipient,
            usdc_address=usdc_address,
            calldata=calldata,
            chain_id=grant.chain_id,
            amount_usdc=amount,
        )
        tx_hash = await _broadcast_transaction(
            signer=signer,
            rpc_url=_rpc_url_for_chain(grant.chain_id),
            to=usdc_address,
            data=calldata,
            chain_id=grant.chain_id,
            idempotency_key=authorization.nonce,
        )
    except Exception as exc:
        if tx_hash is None:
            released = False
            if isinstance(exc, SimulationMismatch):
                # No broadcast was attempted, so the reservation is safe to free.
                await session_grants.mark_authorization_failed(authorization.id)
                released = True
                event_type = "simulation_mismatch"
            else:
                # A send timeout is ambiguous: the tx may already be on-chain.
                # Release only when the USDC contract says the nonce is unused.
                try:
                    used = await _authorization_nonce_used(
                        rpc_url=_rpc_url_for_chain(grant.chain_id),
                        usdc_address=usdc_address,
                        owner=grant.owner_address,
                        nonce=authorization.nonce,
                    )
                    if not used:
                        await session_grants.mark_authorization_failed(authorization.id)
                        released = True
                except Exception:
                    logger.exception("Could not read on-chain nonce for grant=%s auth=%s", grant.id, authorization.id)
                event_type = "broadcast_failed" if released else "broadcast_unconfirmed"
            await session_grants.record_grant_event(
                org_id=grant.org_id,
                grant_id=grant.id,
                event_type=event_type,
                actor_id="agent_signing",
                amount_usdc=amount,
                detail={"nonce": authorization.nonce, "to_address": recipient, "signer_version": signer.version},
            )
        raise
    await session_grants.set_authorization_tx_hash(authorization.id, tx_hash)
    await session_grants.record_grant_event(
        org_id=grant.org_id,
        grant_id=grant.id,
        event_type="payment_broadcast",
        actor_id="agent_signing",
        amount_usdc=amount,
        detail={"nonce": authorization.nonce, "tx_hash": tx_hash, "to_address": recipient, "signer_version": signer.version},
    )

    if not await verify_usdc_transfer(tx_hash, chain_id=grant.chain_id):
        await session_grants.record_grant_event(
            org_id=grant.org_id,
            grant_id=grant.id,
            event_type="payment_reverted",
            actor_id="agent_signing",
            amount_usdc=amount,
            detail={"tx_hash": tx_hash, "signer_version": signer.version},
        )
        raise TransferVerificationFailed(f"Transfer transaction {tx_hash} reverted on-chain")

    return {"tx_hash": tx_hash, "value_usdc": amount}
