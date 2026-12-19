# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Session-grant registration and revocation route tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

from teardrop.session_grants import SessionGrant

_OWNER = "0x" + "11" * 20
_RECIPIENT = "0x" + "22" * 20


def _grant() -> SessionGrant:
    return SessionGrant(
        id="grant-1",
        org_id="test-org-id",
        owner_address=_OWNER,
        chain_id=84532,
        destinations=[_RECIPIENT],
        per_tx_cap_usdc=1_000_000,
        rolling_24h_cap_usdc=5_000_000,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )


def _body() -> dict:
    return {
        "owner_address": _OWNER,
        "chain_id": 84532,
        "destinations": [_RECIPIENT],
        "per_tx_cap_usdc": 1_000_000,
        "rolling_24h_cap_usdc": 5_000_000,
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "authorizations": [],
    }


class TestRegisterGrant:
    async def test_register_success(self, api_client, monkeypatch):
        monkeypatch.setattr("teardrop.routers.agent_signing.is_wallet_linked_to_org", AsyncMock(return_value=True))
        monkeypatch.setattr("teardrop.routers.agent_signing.create_grant", AsyncMock(return_value=_grant()))
        response = await api_client.post("/agent/signing/grants", json=_body())
        assert response.status_code == 201, response.text
        assert response.json()["id"] == "grant-1"
        assert response.json()["status"] == "active"

    async def test_requires_linked_wallet(self, api_client, monkeypatch):
        linked = AsyncMock(return_value=False)
        create = AsyncMock(return_value=_grant())
        monkeypatch.setattr("teardrop.routers.agent_signing.is_wallet_linked_to_org", linked)
        monkeypatch.setattr("teardrop.routers.agent_signing.create_grant", create)
        response = await api_client.post("/agent/signing/grants", json=_body())
        assert response.status_code == 403
        assert "not linked" in response.json()["detail"]
        create.assert_not_awaited()

    async def test_unauthenticated_register_rejected(self, anon_client):
        response = await anon_client.post("/agent/signing/grants", json=_body())
        assert response.status_code == 401


class TestRevokeGrant:
    async def test_revoke_success(self, api_client, monkeypatch):
        monkeypatch.setattr("teardrop.routers.agent_signing.get_grant", AsyncMock(return_value=_grant()))
        revoke = AsyncMock(return_value=True)
        monkeypatch.setattr("teardrop.routers.agent_signing.revoke_grant", revoke)
        response = await api_client.post("/agent/signing/grants/grant-1/revoke")
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "revoked"
        revoke.assert_awaited_once_with("grant-1", "test-org-id")

    async def test_revoke_foreign_grant_not_found(self, api_client, monkeypatch):
        monkeypatch.setattr("teardrop.routers.agent_signing.get_grant", AsyncMock(return_value=None))
        response = await api_client.post("/agent/signing/grants/other/revoke")
        assert response.status_code == 404
