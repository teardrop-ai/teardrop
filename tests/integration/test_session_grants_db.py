# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Real-Postgres round-trip for EIP-3009 session grants."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from eth_account import Account
from eth_account.messages import encode_typed_data

import teardrop.session_grants as sg
from migrations.runner import apply_pending
from teardrop.users.accounts import create_org

_OWNER_KEY = "0x" + "77" * 32
_RECIPIENT = "0x" + "88" * 20


@pytest.mark.anyio
async def test_grant_lifecycle_against_postgres(db_pool, monkeypatch):
    monkeypatch.setattr(
        sg,
        "get_settings",
        lambda: SimpleNamespace(
            agent_signing_enabled=False,
            agent_signing_relayer_private_key="",
            session_grant_max_authorizations=20,
            session_grant_max_validity_hours=24,
            session_grant_daily_cap_usdc=5_000_000,
        ),
    )
    await apply_pending(db_pool)
    await sg.init_session_grants_db(db_pool)
    try:
        org = await create_org("Session Grant Test Org")
        owner = Account.from_key(_OWNER_KEY).address
        grant = await sg.create_grant(
            org_id=org.id,
            owner_address=owner,
            chain_id=84532,
            destinations=[_RECIPIENT],
            per_tx_cap_usdc=1_000_000,
            rolling_24h_cap_usdc=5_000_000,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            authorizations=[],
        )
        now = int(time.time())
        auth = {
            "nonce": "0x" + "ab" * 32,
            "to_address": _RECIPIENT,
            "value_usdc": 100_000,
            "valid_after": now - 60,
            "valid_before": now + 3600,
        }
        signable = encode_typed_data(full_message=sg._typed_data(grant, auth))
        auth["signature"] = Account.from_key(_OWNER_KEY).sign_message(signable).signature.to_0x_hex()
        created = await sg.add_authorizations(grant.id, org.id, [auth])
        assert len(created) == 1

        consumed = await sg.consume_authorization(grant.id, _RECIPIENT, 100_000)
        assert consumed.id == created[0].id
        with pytest.raises(sg.AuthorizationExhausted):
            await sg.consume_authorization(grant.id, _RECIPIENT, 100_000)

        row = await db_pool.fetchrow("SELECT status, tx_hash FROM session_authorizations WHERE id = $1", consumed.id)
        assert row["status"] == "consumed"
        assert row["tx_hash"] == ""

        assert await sg.revoke_grant(grant.id, org.id) is True
        assert (await sg.get_grant(grant.id, org.id)).status == "revoked"
    finally:
        await db_pool.execute("TRUNCATE TABLE session_grant_events, session_authorizations, session_grants CASCADE")
        await sg.close_session_grants_db()
