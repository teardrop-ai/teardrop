# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Postgres-backed ``GrantStore`` for the external wallet-policy package.

Policy rules live in ``teardrop-wallet-policy``; this module only translates
rows and supplies atomicity. No authorization bounds are implemented here.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any, AsyncIterator

from psycopg.errors import UniqueViolation
from teardrop_wallet_policy import Authorization, AuthorizationDraft, Grant, NonceConflict

from shared.db_pool import PgPool
from teardrop.config import get_settings, usdc_address_for_chain

_GRANT_COLUMNS = "id, org_id, owner_address, chain_id, destinations, per_tx_cap_usdc, rolling_24h_cap_usdc, expires_at, status"
_AUTH_COLUMNS = "id, grant_id, nonce, to_address, value_usdc, valid_after, valid_before, signature"

_conn_ctx: ContextVar[Any] = ContextVar("session_grants_conn", default=None)


def _field(row: Any, key: str, default: Any = None) -> Any:
    try:
        return row[key]
    except (KeyError, IndexError):
        return default


def policy_grant(row: Any) -> Grant:
    """Map a ``session_grants`` row to the policy package's Grant."""
    chain_id = int(row["chain_id"])
    return Grant(
        id=str(row["id"]),
        owner_address=str(row["owner_address"]),
        chain_id=chain_id,
        verifying_contract=usdc_address_for_chain(chain_id),
        destinations=tuple(str(item) for item in row["destinations"]),
        per_tx_cap_usdc=int(row["per_tx_cap_usdc"]),
        rolling_24h_cap_usdc=int(row["rolling_24h_cap_usdc"]),
        max_validity_hours=get_settings().session_grant_max_validity_hours,
        expires_at=row["expires_at"],
        status=str(row["status"]),
    )


def policy_authorization(row: Any) -> Authorization:
    """Map a ``session_authorizations`` row to the policy package's Authorization."""
    return Authorization(
        id=str(row["id"]),
        grant_id=str(row["grant_id"]),
        nonce=str(row["nonce"]),
        to_address=str(row["to_address"]),
        value_usdc=int(row["value_usdc"]),
        valid_after=int(row["valid_after"]),
        valid_before=int(row["valid_before"]),
        signature=str(row["signature"]),
        status=str(_field(row, "status", "pending")),
        tx_hash=str(_field(row, "tx_hash", "")),
        consumed_at=_field(row, "consumed_at"),
    )


class SessionGrantsStore:
    """Postgres implementation of the wallet-policy ``GrantStore`` protocol."""

    def __init__(self, pool: PgPool) -> None:
        self._pool = pool

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                token = _conn_ctx.set(conn)
                try:
                    yield
                finally:
                    _conn_ctx.reset(token)

    def _conn(self) -> Any:
        return _conn_ctx.get() or self._pool

    async def get_grant(self, grant_id: str) -> Grant | None:
        row = await self._conn().fetchrow(f"SELECT {_GRANT_COLUMNS} FROM session_grants WHERE id = $1", grant_id)
        return policy_grant(row) if row is not None else None

    async def add_authorization(self, grant_id: str, draft: AuthorizationDraft) -> Authorization:
        grant = await self.get_grant(grant_id)
        if grant is None:
            raise NonceConflict("Grant not found")
        auth_id = str(uuid.uuid4())
        try:
            await self._conn().execute(
                """
                INSERT INTO session_authorizations
                    (id, grant_id, chain_id, nonce, to_address, value_usdc, valid_after,
                     valid_before, signature, status, tx_hash)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 'pending', '')
                """,
                auth_id,
                grant_id,
                grant.chain_id,
                draft.nonce,
                draft.to_address,
                draft.value_usdc,
                draft.valid_after,
                draft.valid_before,
                draft.signature,
            )
        except UniqueViolation as exc:
            raise NonceConflict("Nonce already used on this chain") from exc
        return Authorization(
            id=auth_id,
            grant_id=grant_id,
            nonce=draft.nonce,
            to_address=draft.to_address,
            value_usdc=draft.value_usdc,
            valid_after=draft.valid_after,
            valid_before=draft.valid_before,
            signature=draft.signature,
        )

    async def consumed_usdc_since(self, *, grant_id: str | None, since: datetime) -> int:
        conn = self._conn()
        if grant_id is None:
            # Serialized with every other session-grant payment so concurrent
            # calls cannot jointly exceed the process-wide 24h outflow cap.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('session_grant_daily_outflow'))")
            spent = await conn.fetchval(
                """
                SELECT COALESCE(SUM(value_usdc), 0)
                FROM session_authorizations
                WHERE status = 'consumed' AND consumed_at >= $1
                """,
                since,
            )
        else:
            spent = await conn.fetchval(
                """
                SELECT COALESCE(SUM(value_usdc), 0)
                FROM session_authorizations
                WHERE grant_id = $1 AND status = 'consumed' AND consumed_at >= $2
                """,
                grant_id,
                since,
            )
        return int(spent or 0)

    async def matching_pending(self, *, grant_id: str, to_address: str, amount_usdc: int, now_ts: int) -> Authorization | None:
        row = await self._conn().fetchrow(
            f"""
            SELECT {_AUTH_COLUMNS} FROM session_authorizations
            WHERE grant_id = $1 AND LOWER(to_address) = LOWER($2) AND value_usdc = $3
              AND status = 'pending' AND valid_after <= $4 AND valid_before > $4
            ORDER BY valid_before ASC
            FOR UPDATE SKIP LOCKED
            LIMIT 1
            """,
            grant_id,
            to_address,
            amount_usdc,
            now_ts,
        )
        return policy_authorization(row) if row is not None else None

    async def claim(self, auth_id: str, *, now: datetime) -> bool:
        result = await self._conn().execute(
            "UPDATE session_authorizations SET status = 'consumed', consumed_at = NOW() WHERE id = $1 AND status = 'pending'",
            auth_id,
        )
        return "UPDATE 1" in str(result)

    async def release(self, auth_id: str) -> bool:
        result = await self._conn().execute(
            "UPDATE session_authorizations SET status = 'failed' WHERE id = $1 AND status = 'consumed' AND tx_hash = ''",
            auth_id,
        )
        return "UPDATE 1" in str(result)

    async def settle(self, auth_id: str, tx_hash: str) -> None:
        await self._conn().execute(
            "UPDATE session_authorizations SET tx_hash = $2 WHERE id = $1 AND status = 'consumed'",
            auth_id,
            tx_hash,
        )
