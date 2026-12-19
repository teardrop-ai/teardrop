# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Executor policy tests: simulate, broadcast, audit, and fail closed."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from eth_account import Account

import teardrop.agent_signing as signing
from teardrop.agent_signing import AgentSigningDisabled, SimulationMismatch
from teardrop.session_grants import (
    AuthorizationDestinationInvalid,
    GrantOrgMismatch,
    GrantRevoked,
    SessionAuthorization,
    SessionGrant,
)

_KEY = "0x" + "44" * 32
_USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
_RECIPIENT = "0x" + "33" * 20
_OWNER = "0x" + "55" * 20
_RELAYER = Account.from_key(_KEY).address


def _grant(*, status: str = "active") -> SessionGrant:
    return SessionGrant(
        id="grant-1",
        org_id="org-1",
        owner_address=_OWNER,
        chain_id=84532,
        destinations=[_RECIPIENT],
        per_tx_cap_usdc=1_000_000,
        rolling_24h_cap_usdc=5_000_000,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        status=status,
    )


def _auth() -> SessionAuthorization:
    return SessionAuthorization(
        id="auth-1",
        grant_id="grant-1",
        nonce="0x" + "ab" * 32,
        to_address=_RECIPIENT,
        value_usdc=100_000,
        valid_after=1,
        valid_before=2,
        signature="0x" + "11" * 65,
    )


@pytest.fixture
def settings(monkeypatch):
    value = SimpleNamespace(
        agent_signing_enabled=True,
        agent_signing_relayer_private_key=_KEY,
        session_grant_daily_cap_usdc=5_000_000,
        base_rpc_url="https://rpc.invalid",
        base_sepolia_rpc_url="https://sepolia.invalid",
        usdc_tx_confirm_timeout_seconds=1,
    )
    monkeypatch.setattr(signing, "get_settings", lambda: value)
    return value


def _mock_pipeline(monkeypatch, *, delta: str = "100000", status: str = "active"):
    async def fake_simulate(*, from_address: str, calls, chain_id: int):
        changes = [] if from_address == _RELAYER else [{"token": _USDC, "delta_raw": delta}]
        return {"all_succeeded": True, "calls": [{"status": "success"}], "balance_changes": changes}

    mocks = {
        "get_grant": AsyncMock(return_value=_grant(status=status)),
        "consume_authorization": AsyncMock(return_value=_auth()),
        "mark_authorization_failed": AsyncMock(),
        "set_authorization_tx_hash": AsyncMock(),
        "record_grant_event": AsyncMock(),
    }
    for name, mock in mocks.items():
        monkeypatch.setattr(signing.session_grants, name, mock)
    monkeypatch.setattr(signing, "simulate_transaction", AsyncMock(side_effect=fake_simulate))
    monkeypatch.setattr(signing, "_broadcast_transaction", AsyncMock(return_value="0xtx"))
    monkeypatch.setattr(signing, "verify_usdc_transfer", AsyncMock(return_value=True))
    return mocks


class TestExecuteAuthorizedPayment:
    async def test_happy_path_broadcasts_and_audits(self, settings, monkeypatch):
        mocks = _mock_pipeline(monkeypatch)
        result = await signing.execute_authorized_payment("grant-1", _RECIPIENT, 100_000, org_id="org-1")
        assert result == {"tx_hash": "0xtx", "value_usdc": 100_000}
        mocks["consume_authorization"].assert_awaited_once_with("grant-1", _RECIPIENT, 100_000, global_daily_cap_usdc=5_000_000)
        mocks["set_authorization_tx_hash"].assert_awaited_once_with("auth-1", "0xtx")
        assert signing._broadcast_transaction.await_count == 1
        assert any(call.kwargs.get("event_type") == "payment_broadcast" for call in mocks["record_grant_event"].await_args_list)

    async def test_simulation_mismatch_never_broadcasts(self, settings, monkeypatch):
        mocks = _mock_pipeline(monkeypatch, delta="0")
        with pytest.raises(SimulationMismatch):
            await signing.execute_authorized_payment("grant-1", _RECIPIENT, 100_000, org_id="org-1")
        mocks["mark_authorization_failed"].assert_awaited_once_with("auth-1")
        signing._broadcast_transaction.assert_not_awaited()

    async def test_reverted_simulation_never_broadcasts(self, settings, monkeypatch):
        mocks = _mock_pipeline(monkeypatch)
        monkeypatch.setattr(
            signing,
            "simulate_transaction",
            AsyncMock(return_value={"all_succeeded": False, "calls": [{"status": "reverted"}]}),
        )
        with pytest.raises(SimulationMismatch):
            await signing.execute_authorized_payment("grant-1", _RECIPIENT, 100_000, org_id="org-1")
        mocks["mark_authorization_failed"].assert_awaited_once()
        signing._broadcast_transaction.assert_not_awaited()

    async def test_revoked_grant_never_consumes(self, settings, monkeypatch):
        mocks = _mock_pipeline(monkeypatch, status="revoked")
        with pytest.raises(GrantRevoked):
            await signing.execute_authorized_payment("grant-1", _RECIPIENT, 100_000, org_id="org-1")
        mocks["consume_authorization"].assert_not_awaited()
        signing._broadcast_transaction.assert_not_awaited()

    async def test_disabled_signing_fails_before_db(self, settings, monkeypatch):
        settings.agent_signing_enabled = False
        mocks = _mock_pipeline(monkeypatch)
        with pytest.raises(AgentSigningDisabled):
            await signing.execute_authorized_payment("grant-1", _RECIPIENT, 100_000, org_id="org-1")
        mocks["get_grant"].assert_not_awaited()

    async def test_recipient_outside_allowlist_rejected(self, settings, monkeypatch):
        mocks = _mock_pipeline(monkeypatch)
        with pytest.raises(AuthorizationDestinationInvalid):
            await signing.execute_authorized_payment("grant-1", "0x" + "66" * 20, 100_000, org_id="org-1")
        mocks["consume_authorization"].assert_not_awaited()

    async def test_foreign_org_cannot_spend_grant(self, settings, monkeypatch):
        mocks = _mock_pipeline(monkeypatch)
        with pytest.raises(GrantOrgMismatch, match="different organization"):
            await signing.execute_authorized_payment("grant-1", _RECIPIENT, 100_000, org_id="other-org")
        mocks["consume_authorization"].assert_not_awaited()
        signing._broadcast_transaction.assert_not_awaited()

    async def test_missing_org_context_fails_closed(self, settings, monkeypatch):
        mocks = _mock_pipeline(monkeypatch)
        with pytest.raises(GrantOrgMismatch, match="unavailable"):
            await signing.execute_authorized_payment("grant-1", _RECIPIENT, 100_000, org_id="")
        mocks["get_grant"].assert_not_awaited()


class TestToolOrgContext:
    async def test_tool_forwards_trusted_run_org(self, settings, monkeypatch):
        from agent.runtime_context import AgentRunContext, agent_run_context
        from tools.definitions.execute_usdc_payment import execute_usdc_payment

        captured: list[str] = []

        async def fake_execute(grant_id, to_address, amount_usdc, *, org_id):
            captured.append(org_id)
            return {"tx_hash": "0xtx", "value_usdc": amount_usdc}

        monkeypatch.setattr("teardrop.agent_signing.execute_authorized_payment", fake_execute)
        with agent_run_context(AgentRunContext([], {}, org_id="org-1")):
            result = await execute_usdc_payment("grant-1", _RECIPIENT, 100_000)
        assert captured == ["org-1"]
        assert result["tx_hash"] == "0xtx"

    async def test_tool_without_any_context_fails_closed(self, settings, monkeypatch):
        from tools.definitions.execute_usdc_payment import execute_usdc_payment

        with pytest.raises(GrantOrgMismatch, match="unavailable"):
            await execute_usdc_payment("grant-1", _RECIPIENT, 100_000)

    async def test_tool_uses_trusted_mcp_org_when_no_agent_context(self, settings, monkeypatch):
        from teardrop.mcp_gateway._org_context import reset_caller_org_id, set_caller_org_id
        from tools.definitions.execute_usdc_payment import execute_usdc_payment

        captured: list[str] = []

        async def fake_execute(grant_id, to_address, amount_usdc, *, org_id):
            captured.append(org_id)
            return {"tx_hash": "0xtx", "value_usdc": amount_usdc}

        monkeypatch.setattr("teardrop.agent_signing.execute_authorized_payment", fake_execute)
        token = set_caller_org_id("mcp-org")
        try:
            result = await execute_usdc_payment("grant-1", _RECIPIENT, 100_000)
        finally:
            reset_caller_org_id(token)
        assert captured == ["mcp-org"]
        assert result["tx_hash"] == "0xtx"
