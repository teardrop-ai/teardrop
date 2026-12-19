# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Policy and replay-safety tests for EIP-3009 session grants."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from eth_account import Account
from eth_account.messages import encode_typed_data
from psycopg.errors import UniqueViolation

import teardrop.session_grants as sg

_OWNER_KEY = "0x" + "11" * 32
_OTHER_KEY = "0x" + "22" * 32
_RECIPIENT = "0x" + "33" * 20
_OWNER = Account.from_key(_OWNER_KEY).address


class _FakeConn:
    def __init__(self, *, grant_row=None, auth_row=None, spent=0, global_spent=0, auth_update="UPDATE 1"):
        self.grant_row = grant_row
        self.auth_row = auth_row
        self.spent = spent
        self.global_spent = global_spent
        self.auth_update = auth_update
        self.executed: list[tuple[str, tuple]] = []

    def transaction(self):
        return nullcontext()

    async def fetchrow(self, sql: str, *args):
        if "FROM session_grants" in sql:
            return self.grant_row
        if "FROM session_authorizations" in sql:
            return self.auth_row
        return None

    async def fetchval(self, sql: str, *args):
        return self.spent if "grant_id = $1" in sql else self.global_spent

    async def execute(self, sql: str, *args):
        self.executed.append((sql, args))
        return self.auth_update


class _FakePool:
    def __init__(self, conn: _FakeConn):
        self.conn = conn
        self.execute = AsyncMock(return_value="UPDATE 1")

    @asynccontextmanager
    async def acquire(self):
        yield self.conn


def _grant_row(*, status="active", expires_in_hours=1, caps=(1_000_000, 5_000_000)):
    return {
        "id": "grant-1",
        "org_id": "org-1",
        "owner_address": _OWNER,
        "chain_id": 84532,
        "destinations": [_RECIPIENT],
        "per_tx_cap_usdc": caps[0],
        "rolling_24h_cap_usdc": caps[1],
        "expires_at": datetime.now(timezone.utc) + timedelta(hours=expires_in_hours),
        "status": status,
    }


def _auth_row():
    return {
        "id": "auth-1",
        "grant_id": "grant-1",
        "nonce": "0x" + "ab" * 32,
        "to_address": _RECIPIENT,
        "value_usdc": 100_000,
        "valid_after": int(time.time()) - 60,
        "valid_before": int(time.time()) + 3600,
        "signature": "0x" + "00" * 65,
    }


def _grant(owner=_OWNER, *, chain_id=84532):
    row = _grant_row()
    return sg.SessionGrant(
        id=row["id"],
        org_id=row["org_id"],
        owner_address=owner,
        chain_id=chain_id,
        destinations=row["destinations"],
        per_tx_cap_usdc=row["per_tx_cap_usdc"],
        rolling_24h_cap_usdc=row["rolling_24h_cap_usdc"],
        expires_at=row["expires_at"],
    )


def _signed_auth(key=_OWNER_KEY, *, value=100_000, nonce="ab" * 32):
    now = int(time.time())
    auth = {
        "nonce": "0x" + nonce,
        "to_address": _RECIPIENT,
        "value_usdc": value,
        "valid_after": now - 60,
        "valid_before": now + 3600,
    }
    grant = _grant(Account.from_key(key).address)
    signable = encode_typed_data(full_message=sg._typed_data(grant, auth))
    auth["signature"] = Account.from_key(key).sign_message(signable).signature.to_0x_hex()
    return auth


@pytest.fixture
def settings(monkeypatch):
    value = SimpleNamespace(
        agent_signing_enabled=False,
        agent_signing_relayer_private_key="",
        session_grant_max_authorizations=20,
        session_grant_max_validity_hours=24,
        session_grant_daily_cap_usdc=5_000_000,
    )
    monkeypatch.setattr(sg, "get_settings", lambda: value)
    return value


class TestAuthorizations:
    async def test_signer_mismatch_rejected(self, settings, monkeypatch):
        conn = _FakeConn()
        monkeypatch.setattr(sg, "_pool", _FakePool(conn))
        with pytest.raises(sg.AuthorizationSignerMismatch):
            await sg.create_grant(
                org_id="org-1",
                owner_address=_OWNER,
                chain_id=84532,
                destinations=[_RECIPIENT],
                per_tx_cap_usdc=1_000_000,
                rolling_24h_cap_usdc=5_000_000,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                authorizations=[_signed_auth(key=_OTHER_KEY)],
            )

    async def test_duplicate_nonce_in_submission_rejected(self, settings, monkeypatch):
        conn = _FakeConn()
        monkeypatch.setattr(sg, "_pool", _FakePool(conn))
        auth = _signed_auth()
        with pytest.raises(sg.AuthorizationConflict, match="Duplicate nonce"):
            await sg.create_grant(
                org_id="org-1",
                owner_address=_OWNER,
                chain_id=84532,
                destinations=[_RECIPIENT],
                per_tx_cap_usdc=1_000_000,
                rolling_24h_cap_usdc=5_000_000,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                authorizations=[auth, dict(auth)],
            )

    async def test_on_chain_nonce_conflict_rejected(self, settings, monkeypatch):
        conn = _FakeConn()
        monkeypatch.setattr(sg, "_pool", _FakePool(conn))

        async def execute(sql: str, *args):
            if "INSERT INTO session_authorizations" in sql:
                raise UniqueViolation("duplicate key")
            return "INSERT 0 1"

        conn.execute = execute
        with pytest.raises(sg.AuthorizationConflict, match="Nonce already used"):
            await sg.create_grant(
                org_id="org-1",
                owner_address=_OWNER,
                chain_id=84532,
                destinations=[_RECIPIENT],
                per_tx_cap_usdc=1_000_000,
                rolling_24h_cap_usdc=5_000_000,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                authorizations=[_signed_auth()],
            )

    async def test_validity_horizon_enforced(self, settings, monkeypatch):
        monkeypatch.setattr(sg, "_pool", _FakePool(_FakeConn()))
        auth = _signed_auth()
        auth["valid_before"] = int(time.time()) + 48 * 3600
        with pytest.raises(sg.AuthorizationExpiryInvalid):
            await sg.create_grant(
                org_id="org-1",
                owner_address=_OWNER,
                chain_id=84532,
                destinations=[_RECIPIENT],
                per_tx_cap_usdc=1_000_000,
                rolling_24h_cap_usdc=5_000_000,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                authorizations=[auth],
            )


class TestConsumption:
    async def test_revoked_grant_never_consumes(self, settings, monkeypatch):
        conn = _FakeConn(grant_row=_grant_row(status="revoked"), auth_row=_auth_row())
        monkeypatch.setattr(sg, "_pool", _FakePool(conn))
        with pytest.raises(sg.GrantRevoked):
            await sg.consume_authorization("grant-1", _RECIPIENT, 100_000)
        assert not any("UPDATE session_authorizations" in sql for sql, _ in conn.executed)

    async def test_expired_grant_never_consumes(self, settings, monkeypatch):
        conn = _FakeConn(grant_row=_grant_row(expires_in_hours=-1), auth_row=_auth_row())
        monkeypatch.setattr(sg, "_pool", _FakePool(conn))
        with pytest.raises(sg.GrantExpired):
            await sg.consume_authorization("grant-1", _RECIPIENT, 100_000)
        assert not any("UPDATE session_authorizations" in sql for sql, _ in conn.executed)

    async def test_over_per_tx_cap_rejected(self, settings, monkeypatch):
        conn = _FakeConn(grant_row=_grant_row(), auth_row=_auth_row())
        monkeypatch.setattr(sg, "_pool", _FakePool(conn))
        with pytest.raises(sg.ExceedsPerTxCap):
            await sg.consume_authorization("grant-1", _RECIPIENT, 1_000_001)

    async def test_over_rolling_cap_rejected(self, settings, monkeypatch):
        conn = _FakeConn(grant_row=_grant_row(caps=(1_000_000, 200_000)), auth_row=_auth_row(), spent=150_000)
        monkeypatch.setattr(sg, "_pool", _FakePool(conn))
        with pytest.raises(sg.ExceedsRollingCap):
            await sg.consume_authorization("grant-1", _RECIPIENT, 100_000)

    async def test_global_cap_lock_and_check(self, settings, monkeypatch):
        conn = _FakeConn(grant_row=_grant_row(), auth_row=_auth_row(), global_spent=4_950_000)
        monkeypatch.setattr(sg, "_pool", _FakePool(conn))
        with pytest.raises(sg.ExceedsRollingCap, match="global"):
            await sg.consume_authorization("grant-1", _RECIPIENT, 100_000, global_daily_cap_usdc=5_000_000)
        assert any("pg_advisory_xact_lock" in sql for sql, _ in conn.executed)

    async def test_one_consume_per_nonce(self, settings, monkeypatch):
        conn = _FakeConn(grant_row=_grant_row(), auth_row=_auth_row())
        monkeypatch.setattr(sg, "_pool", _FakePool(conn))
        first = await sg.consume_authorization("grant-1", _RECIPIENT, 100_000)
        assert first.nonce == _auth_row()["nonce"]

        conn.auth_row = None
        with pytest.raises(sg.AuthorizationExhausted):
            await sg.consume_authorization("grant-1", _RECIPIENT, 100_000)

    async def test_failed_authorization_cannot_be_reused(self, settings, monkeypatch):
        pool = _FakePool(_FakeConn())
        monkeypatch.setattr(sg, "_pool", pool)
        await sg.mark_authorization_failed("auth-1")
        sql, auth_id = pool.execute.await_args.args
        assert "status = 'failed'" in sql and "tx_hash = ''" in sql
        assert auth_id == "auth-1"

    async def test_revoke_grant_is_org_scoped(self, settings, monkeypatch):
        pool = _FakePool(_FakeConn())
        monkeypatch.setattr(sg, "_pool", pool)
        assert await sg.revoke_grant("grant-1", "org-1") is True
        sql, *params = pool.execute.await_args.args
        assert "org_id = $2" in sql and params == ["grant-1", "org-1"]


def _signing_settings(**overrides) -> SimpleNamespace:
    defaults = dict(
        agent_signing_enabled=True,
        agent_signing_relayer_mode="auto",
        agent_signing_relayer_private_key="",
        agent_signing_relayer_cdp_account="",
        cdp_configured=False,
        session_grant_max_authorizations=20,
        session_grant_max_validity_hours=24,
        session_grant_daily_cap_usdc=5_000_000,
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_init_fails_closed_without_relayer_signer(monkeypatch):
    monkeypatch.setattr(sg, "get_settings", lambda: _signing_settings())
    with pytest.raises(RuntimeError, match="requires a CDP relayer account or a local relayer private key"):
        asyncio.run(sg.init_session_grants_db(_FakePool(_FakeConn())))


def test_init_accepts_configured_cdp_relayer(monkeypatch):
    monkeypatch.setattr(sg, "_pool", None)
    settings = _signing_settings(
        agent_signing_relayer_mode="cdp", cdp_configured=True, agent_signing_relayer_cdp_account="td-relayer"
    )
    monkeypatch.setattr(sg, "get_settings", lambda: settings)
    asyncio.run(sg.init_session_grants_db(_FakePool(_FakeConn())))
    assert sg._pool is not None
