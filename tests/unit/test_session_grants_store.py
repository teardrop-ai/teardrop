# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Unit tests for the Postgres GrantStore adapter."""

from __future__ import annotations

from contextlib import asynccontextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import teardrop.session_grants_store as store_module
from teardrop.session_grants_store import SessionGrantsStore

_RECIPIENT = "0x" + "33" * 20
_USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"


def _grant_row() -> dict:
    return {
        "id": "grant-1",
        "org_id": "org-1",
        "owner_address": "0x" + "55" * 20,
        "chain_id": 84532,
        "destinations": [_RECIPIENT],
        "per_tx_cap_usdc": 1_000_000,
        "rolling_24h_cap_usdc": 5_000_000,
        "expires_at": datetime.now(timezone.utc) + timedelta(hours=1),
        "status": "active",
    }


def _auth_row() -> dict:
    return {
        "id": "auth-1",
        "grant_id": "grant-1",
        "nonce": "0x" + "ab" * 32,
        "to_address": _RECIPIENT,
        "value_usdc": 100_000,
        "valid_after": 1,
        "valid_before": 2,
        "signature": "0x" + "11" * 65,
    }


class _Conn:
    def __init__(self, *, grant_row=None, auth_row=None, spent=0):
        self.grant_row = grant_row
        self.auth_row = auth_row
        self.spent = spent
        self.executed: list[tuple[str, tuple]] = []

    def transaction(self):
        return nullcontext()

    async def fetchrow(self, sql, *args):
        if "FROM session_grants" in sql:
            return self.grant_row
        if "FROM session_authorizations" in sql:
            return self.auth_row
        return None

    async def fetchval(self, sql, *args):
        return self.spent

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "UPDATE 1"


class _Pool:
    def __init__(self, conn):
        self.conn = conn

    @asynccontextmanager
    async def acquire(self):
        yield self.conn

    async def fetchrow(self, sql, *args):
        return await self.conn.fetchrow(sql, *args)

    async def fetchval(self, sql, *args):
        return await self.conn.fetchval(sql, *args)

    async def execute(self, sql, *args):
        return await self.conn.execute(sql, *args)


@pytest.fixture
def settings(monkeypatch):
    value = SimpleNamespace(session_grant_max_validity_hours=24)
    monkeypatch.setattr(store_module, "get_settings", lambda: value)


class TestSessionGrantsStore:
    async def test_get_grant_maps_policy_fields(self, settings):
        conn = _Conn(grant_row=_grant_row())
        grant = await SessionGrantsStore(_Pool(conn)).get_grant("grant-1")
        assert grant.verifying_contract == _USDC
        assert grant.max_validity_hours == 24
        assert grant.destinations == (_RECIPIENT,)

    async def test_global_cap_query_serializes_with_advisory_lock(self, settings):
        conn = _Conn(spent=150_000)
        store = SessionGrantsStore(_Pool(conn))
        total = await store.consumed_usdc_since(grant_id=None, since=datetime.now(timezone.utc))
        assert total == 150_000
        assert any("pg_advisory_xact_lock" in sql for sql, _ in conn.executed)

    async def test_matching_pending_and_claim(self, settings):
        conn = _Conn(auth_row=_auth_row())
        store = SessionGrantsStore(_Pool(conn))
        auth = await store.matching_pending(grant_id="grant-1", to_address=_RECIPIENT, amount_usdc=100_000, now_ts=100)
        assert auth is not None and auth.nonce == "0x" + "ab" * 32
        assert await store.claim(auth.id, now=datetime.now(timezone.utc)) is True
        assert any("UPDATE session_authorizations" in sql for sql, _ in conn.executed)

    async def test_release_and_settle(self, settings):
        conn = _Conn()
        store = SessionGrantsStore(_Pool(conn))
        assert await store.release("auth-1") is True
        await store.settle("auth-1", "0x" + "ef" * 32)
        release_sql, settle_sql = [sql for sql, _ in conn.executed]
        assert "status = 'failed'" in release_sql and "tx_hash = ''" in release_sql
        assert "tx_hash = $2" in settle_sql
