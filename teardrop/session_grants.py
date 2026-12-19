# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Non-custodial EIP-3009 session grants (async Postgres).

A user pre-signs bounded ``transferWithAuthorization`` payloads. Teardrop stores
the payloads under a grant with destination and cap policy; the USDC contract,
not Teardrop, enforces the signature bounds at broadcast time.
"""

from __future__ import annotations

import logging
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator

from eth_account import Account
from eth_account.messages import encode_typed_data
from psycopg.errors import UniqueViolation
from pydantic import BaseModel
from web3 import Web3

from shared.db_pool import PgPool
from teardrop.config import get_settings, usdc_address_for_chain

logger = logging.getLogger(__name__)

_NONCE_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
_SIGNATURE_RE = re.compile(r"^0x[0-9a-fA-F]{130}$")
_MAX_DESTINATIONS = 64

_EIP712_DOMAIN_FIELDS = [
    {"name": "name", "type": "string"},
    {"name": "version", "type": "string"},
    {"name": "chainId", "type": "uint256"},
    {"name": "verifyingContract", "type": "address"},
]
_TRANSFER_WITH_AUTHORIZATION_FIELDS = [
    {"name": "from", "type": "address"},
    {"name": "to", "type": "address"},
    {"name": "value", "type": "uint256"},
    {"name": "validAfter", "type": "uint256"},
    {"name": "validBefore", "type": "uint256"},
    {"name": "nonce", "type": "bytes32"},
]


# ─── Errors ───────────────────────────────────────────────────────────────────


class SessionGrantError(Exception):
    """Base class for session-grant policy failures."""


class AuthorizationSignerMismatch(SessionGrantError):
    """Recovered EIP-712 signer is not the grant owner."""


class AuthorizationConflict(SessionGrantError):
    """Nonce already used on this chain, or too many authorizations submitted."""


class AuthorizationExpiryInvalid(SessionGrantError):
    """Authorization validity window is past or beyond the allowed horizon."""


class AuthorizationDestinationInvalid(SessionGrantError):
    """Authorization recipient is not in the grant's destination allowlist."""


class GrantNotFound(SessionGrantError):
    """No grant with the given id (and org, when scoped)."""


class GrantOrgMismatch(SessionGrantError):
    """Trusted caller org does not own the grant, or org context is missing."""


class GrantRevoked(SessionGrantError):
    """Grant has been revoked."""


class GrantExpired(SessionGrantError):
    """Grant validity window has elapsed."""


class AuthorizationExhausted(SessionGrantError):
    """No unused authorization matches the requested payment."""


class ExceedsPerTxCap(SessionGrantError):
    """Requested amount exceeds the grant's per-transaction cap."""


class ExceedsRollingCap(SessionGrantError):
    """Requested amount exceeds the grant's rolling 24h cap."""


# ─── Models ───────────────────────────────────────────────────────────────────


class SessionGrant(BaseModel):
    id: str
    org_id: str
    owner_address: str
    chain_id: int
    destinations: list[str]
    per_tx_cap_usdc: int
    rolling_24h_cap_usdc: int
    expires_at: datetime
    status: str = "active"


class SessionAuthorization(BaseModel):
    id: str
    grant_id: str
    nonce: str
    to_address: str
    value_usdc: int
    valid_after: int
    valid_before: int
    signature: str


# ─── Database pool ────────────────────────────────────────────────────────────

_pool: PgPool | None = None


async def init_session_grants_db(pool: PgPool) -> None:
    """Store the Postgres pool reference; fail closed on a broken signing config."""
    global _pool
    settings = get_settings()
    if settings.agent_signing_enabled:
        mode = settings.agent_signing_relayer_mode
        if mode not in {"auto", "cdp", "local"}:
            raise RuntimeError(f"Unsupported AGENT_SIGNING_RELAYER_MODE: {mode}")
        cdp_ready = bool(settings.cdp_configured and settings.agent_signing_relayer_cdp_account.strip())
        local_ready = bool(settings.agent_signing_relayer_private_key.strip())
        if mode == "cdp" and not cdp_ready:
            raise RuntimeError("cdp mode requires CDP credentials and AGENT_SIGNING_RELAYER_CDP_ACCOUNT")
        if mode == "local" and not local_ready:
            raise RuntimeError("local mode requires AGENT_SIGNING_RELAYER_PRIVATE_KEY")
        if mode == "auto" and not (cdp_ready or local_ready):
            raise RuntimeError("Agent signing requires a CDP relayer account or a local relayer private key")
    _pool = pool
    logger.info("Session grants DB ready (signing_enabled=%s)", settings.agent_signing_enabled)


async def close_session_grants_db() -> None:
    global _pool
    if _pool is not None:
        _pool = None
        logger.info("Session grants DB reference released")


def _get_pool() -> PgPool:
    if _pool is None:
        raise RuntimeError("Session grants DB not initialised — call init_session_grants_db() first")
    return _pool


@asynccontextmanager
async def _transaction() -> AsyncIterator[Any]:
    async with _get_pool().acquire() as conn:
        async with conn.transaction():
            yield conn


# ─── EIP-3009 typed data ──────────────────────────────────────────────────────


def _checksum_address(value: str, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a valid EVM address")
    try:
        return Web3.to_checksum_address(value.strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a valid EVM address") from exc


def _typed_data(grant: SessionGrant, authorization: dict[str, Any]) -> dict[str, Any]:
    return {
        "types": {
            "EIP712Domain": _EIP712_DOMAIN_FIELDS,
            "TransferWithAuthorization": _TRANSFER_WITH_AUTHORIZATION_FIELDS,
        },
        "primaryType": "TransferWithAuthorization",
        "domain": {
            "name": "USD Coin",
            "version": "2",
            "chainId": grant.chain_id,
            "verifyingContract": usdc_address_for_chain(grant.chain_id),
        },
        "message": {
            "from": grant.owner_address,
            "to": authorization["to_address"],
            "value": authorization["value_usdc"],
            "validAfter": authorization["valid_after"],
            "validBefore": authorization["valid_before"],
            "nonce": authorization["nonce"],
        },
    }


def recover_authorization_signer(grant: SessionGrant, authorization: dict[str, Any]) -> str:
    """Recover the EIP-712 signer of a transferWithAuthorization payload."""
    try:
        signable = encode_typed_data(full_message=_typed_data(grant, authorization))
        return Account.recover_message(signable, signature=authorization["signature"])
    except Exception as exc:
        raise AuthorizationSignerMismatch("Authorization signature is malformed or not EIP-3009") from exc


def validate_authorization(grant: SessionGrant, authorization: dict[str, Any]) -> dict[str, Any]:
    """Validate an authorization's bounds and signature; return the normalized payload."""
    settings = get_settings()
    nonce = authorization.get("nonce")
    signature = authorization.get("signature")
    if not isinstance(nonce, str) or not _NONCE_RE.fullmatch(nonce):
        raise ValueError("nonce must be 32 bytes of hex (0x-prefixed)")
    if not isinstance(signature, str) or not _SIGNATURE_RE.fullmatch(signature):
        raise AuthorizationSignerMismatch("signature must be a 65-byte 0x-prefixed hex string")

    to_address = _checksum_address(authorization.get("to_address", ""), "to_address")
    if to_address.lower() not in {addr.lower() for addr in grant.destinations}:
        raise AuthorizationDestinationInvalid("Recipient is not in the grant destination allowlist")

    try:
        value_usdc = int(authorization["value_usdc"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("value_usdc must be an integer amount of atomic USDC") from exc
    if value_usdc <= 0 or value_usdc > grant.per_tx_cap_usdc:
        raise ExceedsPerTxCap("Authorization value is outside the grant per-transaction cap")

    try:
        valid_after = int(authorization["valid_after"])
        valid_before = int(authorization["valid_before"])
    except (KeyError, TypeError, ValueError) as exc:
        raise AuthorizationExpiryInvalid("Authorization validity timestamps must be integers") from exc
    now_ts = int(datetime.now(timezone.utc).timestamp())
    max_before = int((datetime.now(timezone.utc) + timedelta(hours=settings.session_grant_max_validity_hours)).timestamp())
    if valid_after < 0 or valid_before <= now_ts or valid_before > max_before or valid_after >= valid_before:
        raise AuthorizationExpiryInvalid("Authorization validity window is past or beyond the allowed horizon")

    normalized = {
        "nonce": nonce.lower(),
        "to_address": to_address,
        "value_usdc": value_usdc,
        "valid_after": valid_after,
        "valid_before": valid_before,
        "signature": signature,
    }
    signer = recover_authorization_signer(grant, normalized)
    if signer.lower() != grant.owner_address.lower():
        raise AuthorizationSignerMismatch("Authorization signer does not match the grant owner")
    return normalized


# ─── Row mapping ──────────────────────────────────────────────────────────────


def _grant_from_row(row: Any) -> SessionGrant:
    return SessionGrant(
        id=str(row["id"]),
        org_id=str(row["org_id"]),
        owner_address=str(row["owner_address"]),
        chain_id=int(row["chain_id"]),
        destinations=list(row["destinations"]),
        per_tx_cap_usdc=int(row["per_tx_cap_usdc"]),
        rolling_24h_cap_usdc=int(row["rolling_24h_cap_usdc"]),
        expires_at=row["expires_at"],
        status=str(row["status"]),
    )


def _auth_from_row(row: Any) -> SessionAuthorization:
    return SessionAuthorization(
        id=str(row["id"]),
        grant_id=str(row["grant_id"]),
        nonce=str(row["nonce"]),
        to_address=str(row["to_address"]),
        value_usdc=int(row["value_usdc"]),
        valid_after=int(row["valid_after"]),
        valid_before=int(row["valid_before"]),
        signature=str(row["signature"]),
    )


_GRANT_COLUMNS = "id, org_id, owner_address, chain_id, destinations, per_tx_cap_usdc, rolling_24h_cap_usdc, expires_at, status"
_AUTH_COLUMNS = "id, grant_id, nonce, to_address, value_usdc, valid_after, valid_before, signature"


# ─── CRUD ─────────────────────────────────────────────────────────────────────


async def get_grant(grant_id: str, org_id: str | None = None) -> SessionGrant | None:
    """Fetch a grant, optionally requiring it to belong to *org_id*."""
    query = f"SELECT {_GRANT_COLUMNS} FROM session_grants WHERE id = $1"
    params: tuple[Any, ...] = (grant_id,)
    if org_id is not None:
        query += " AND org_id = $2"
        params = (grant_id, org_id)
    row = await _get_pool().fetchrow(query, *params)
    return _grant_from_row(row) if row else None


async def create_grant(
    *,
    org_id: str,
    owner_address: str,
    chain_id: int,
    destinations: list[str],
    per_tx_cap_usdc: int,
    rolling_24h_cap_usdc: int,
    expires_at: datetime,
    authorizations: list[dict[str, Any]] | None = None,
) -> SessionGrant:
    """Create a grant and, optionally, its authorizations in one transaction."""
    owner = _checksum_address(owner_address, "owner_address")
    usdc_address_for_chain(chain_id)
    if not destinations or len(destinations) > _MAX_DESTINATIONS:
        raise ValueError(f"destinations must contain 1-{_MAX_DESTINATIONS} addresses")
    clean_destinations = list(dict.fromkeys(_checksum_address(addr, "destination") for addr in destinations))
    if per_tx_cap_usdc <= 0 or rolling_24h_cap_usdc <= 0:
        raise ValueError("Grant caps must be positive atomic USDC amounts")
    if expires_at.tzinfo is None or expires_at <= datetime.now(timezone.utc):
        raise AuthorizationExpiryInvalid("Grant expires_at must be a future timestamp with a timezone")

    grant = SessionGrant(
        id=str(uuid.uuid4()),
        org_id=org_id,
        owner_address=owner,
        chain_id=chain_id,
        destinations=clean_destinations,
        per_tx_cap_usdc=int(per_tx_cap_usdc),
        rolling_24h_cap_usdc=int(rolling_24h_cap_usdc),
        expires_at=expires_at,
    )
    async with _transaction() as conn:
        await conn.execute(
            """
            INSERT INTO session_grants
                (id, org_id, owner_address, chain_id, destinations, per_tx_cap_usdc,
                 rolling_24h_cap_usdc, expires_at, status)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'active')
            """,
            grant.id,
            org_id,
            owner,
            chain_id,
            clean_destinations,
            grant.per_tx_cap_usdc,
            grant.rolling_24h_cap_usdc,
            expires_at,
        )
        if authorizations:
            await _add_authorizations_locked(conn, grant, authorizations)
    return grant


async def add_authorizations(grant_id: str, org_id: str, authorizations: list[dict[str, Any]]) -> list[SessionAuthorization]:
    """Append pre-signed authorizations to an active grant."""
    async with _transaction() as conn:
        row = await conn.fetchrow(
            f"SELECT {_GRANT_COLUMNS} FROM session_grants WHERE id = $1 AND org_id = $2 FOR UPDATE",
            grant_id,
            org_id,
        )
        if row is None:
            raise GrantNotFound("Grant not found")
        grant = _grant_from_row(row)
        if grant.status != "active":
            raise GrantRevoked("Grant is not active")
        return await _add_authorizations_locked(conn, grant, authorizations)


async def _add_authorizations_locked(
    conn: Any, grant: SessionGrant, authorizations: list[dict[str, Any]]
) -> list[SessionAuthorization]:
    settings = get_settings()
    if not authorizations or len(authorizations) > settings.session_grant_max_authorizations:
        raise AuthorizationConflict(f"Grant requires 1-{settings.session_grant_max_authorizations} authorizations")

    created: list[SessionAuthorization] = []
    seen: set[tuple[int, str]] = set()
    for raw in authorizations:
        normalized = validate_authorization(grant, raw)
        key = (grant.chain_id, normalized["nonce"])
        if key in seen:
            raise AuthorizationConflict("Duplicate nonce in grant submission")
        seen.add(key)
        auth = SessionAuthorization(
            id=str(uuid.uuid4()),
            grant_id=grant.id,
            nonce=normalized["nonce"],
            to_address=normalized["to_address"],
            value_usdc=normalized["value_usdc"],
            valid_after=normalized["valid_after"],
            valid_before=normalized["valid_before"],
            signature=normalized["signature"],
        )
        try:
            await conn.execute(
                """
                INSERT INTO session_authorizations
                    (id, grant_id, chain_id, nonce, to_address, value_usdc, valid_after,
                     valid_before, signature, status, tx_hash)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 'pending', '')
                """,
                auth.id,
                grant.id,
                grant.chain_id,
                auth.nonce,
                auth.to_address,
                auth.value_usdc,
                auth.valid_after,
                auth.valid_before,
                auth.signature,
            )
        except UniqueViolation as exc:
            raise AuthorizationConflict("Nonce already used on this chain") from exc
        created.append(auth)
    return created


async def consume_authorization(
    grant_id: str, to_address: str, amount_usdc: int, global_daily_cap_usdc: int | None = None
) -> SessionAuthorization:
    """Atomically claim one matching authorization after checking grant and global policy."""
    if amount_usdc <= 0:
        raise ExceedsPerTxCap("Payment amount must be positive")
    recipient = _checksum_address(to_address, "to_address")

    async with _transaction() as conn:
        row = await conn.fetchrow(
            f"SELECT {_GRANT_COLUMNS} FROM session_grants WHERE id = $1 FOR UPDATE",
            grant_id,
        )
        if row is None:
            raise GrantNotFound("Grant not found")
        grant = _grant_from_row(row)
        if grant.status == "revoked":
            raise GrantRevoked("Grant has been revoked")
        if grant.expires_at <= datetime.now(timezone.utc):
            raise GrantExpired("Grant has expired")
        if amount_usdc > grant.per_tx_cap_usdc:
            raise ExceedsPerTxCap("Payment exceeds the grant per-transaction cap")

        spent = await conn.fetchval(
            """
            SELECT COALESCE(SUM(value_usdc), 0)
            FROM session_authorizations
            WHERE grant_id = $1 AND status = 'consumed' AND consumed_at >= NOW() - INTERVAL '24 hours'
            """,
            grant_id,
        )
        if int(spent or 0) + amount_usdc > grant.rolling_24h_cap_usdc:
            raise ExceedsRollingCap("Payment exceeds the grant rolling 24h cap")

        if global_daily_cap_usdc is not None:
            # Serialized with every other session-grant payment so concurrent calls
            # cannot jointly exceed the process-wide 24h outflow cap.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('session_grant_daily_outflow'))")
            global_spent = await conn.fetchval(
                """
                SELECT COALESCE(SUM(value_usdc), 0)
                FROM session_authorizations
                WHERE status = 'consumed' AND consumed_at >= NOW() - INTERVAL '24 hours'
                """
            )
            if int(global_spent or 0) + amount_usdc > global_daily_cap_usdc:
                raise ExceedsRollingCap("Payment exceeds the global session-grant 24h cap")

        auth_row = await conn.fetchrow(
            f"""
            SELECT {_AUTH_COLUMNS} FROM session_authorizations
            WHERE grant_id = $1 AND LOWER(to_address) = LOWER($2) AND value_usdc = $3
              AND status = 'pending' AND valid_after <= EXTRACT(EPOCH FROM NOW())::bigint
              AND valid_before > EXTRACT(EPOCH FROM NOW())::bigint
            ORDER BY valid_before ASC
            FOR UPDATE SKIP LOCKED
            LIMIT 1
            """,
            grant_id,
            recipient,
            amount_usdc,
        )
        if auth_row is None:
            raise AuthorizationExhausted("No unused authorization matches this payment")
        auth = _auth_from_row(auth_row)
        updated = await conn.execute(
            "UPDATE session_authorizations SET status = 'consumed', consumed_at = NOW() WHERE id = $1 AND status = 'pending'",
            auth.id,
        )
        if "UPDATE 1" not in str(updated):
            raise AuthorizationExhausted("Authorization was claimed concurrently")
        return auth


async def mark_authorization_failed(auth_id: str) -> None:
    """Release a claimed authorization that never reached the network."""
    await _get_pool().execute(
        "UPDATE session_authorizations SET status = 'failed' WHERE id = $1 AND status = 'consumed' AND tx_hash = ''",
        auth_id,
    )


async def set_authorization_tx_hash(auth_id: str, tx_hash: str) -> None:
    """Record the broadcast transaction hash against a consumed authorization."""
    await _get_pool().execute(
        "UPDATE session_authorizations SET tx_hash = $2 WHERE id = $1 AND status = 'consumed'",
        auth_id,
        tx_hash,
    )


async def revoke_grant(grant_id: str, org_id: str) -> bool:
    """Revoke an org-owned grant. Returns False when no active grant matched."""
    result = await _get_pool().execute(
        "UPDATE session_grants SET status = 'revoked' WHERE id = $1 AND org_id = $2 AND status = 'active'",
        grant_id,
        org_id,
    )
    return "UPDATE 1" in str(result)


async def record_grant_event(
    *,
    org_id: str,
    grant_id: str,
    event_type: str,
    actor_id: str,
    amount_usdc: int = 0,
    detail: dict[str, Any] | None = None,
) -> None:
    """Append an immutable audit event. Best-effort — never blocks a payment."""
    try:
        await _get_pool().execute(
            "INSERT INTO session_grant_events "
            "(id, org_id, grant_id, event_type, amount_usdc, detail, actor_id, created_at) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
            str(uuid.uuid4()),
            org_id,
            grant_id,
            event_type,
            amount_usdc,
            detail or {},
            actor_id,
            datetime.now(timezone.utc),
        )
    except Exception:
        logger.exception("Failed to record session grant event type=%s grant=%s", event_type, grant_id)
