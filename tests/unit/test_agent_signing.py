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
_L1_USDC = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
_RECIPIENT = "0x" + "33" * 20
_OWNER = "0x" + "55" * 20
_RELAYER = Account.from_key(_KEY).address


def _grant(*, status: str = "active", chain_id: int = 84532) -> SessionGrant:
    return SessionGrant(
        id="grant-1",
        org_id="org-1",
        owner_address=_OWNER,
        chain_id=chain_id,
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
        agent_signing_relayer_mode="local",
        agent_signing_relayer_private_key=_KEY,
        agent_signing_relayer_cdp_account="",
        agent_signing_relayer_key_version="v1",
        agent_signing_relayer_retired_accounts="",
        cdp_configured=False,
        session_grant_daily_cap_usdc=5_000_000,
        authority_chain_id=1,
        execution_chain_id=8453,
        ethereum_rpc_url="https://l1.invalid",
        base_rpc_url="https://rpc.invalid",
        base_sepolia_rpc_url="https://sepolia.invalid",
        usdc_tx_confirm_timeout_seconds=1,
    )
    monkeypatch.setattr(signing, "get_settings", lambda: value)
    return value


def _mock_pipeline(monkeypatch, *, delta: str = "100000", status: str = "active", usdc_address: str = _USDC):
    async def fake_simulate(*, from_address: str, calls, chain_id: int):
        changes = [] if from_address == _RELAYER else [{"token": usdc_address, "delta_raw": delta}]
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
    mocks["_authorization_nonce_used"] = AsyncMock(return_value=False)
    monkeypatch.setattr(signing, "_authorization_nonce_used", mocks["_authorization_nonce_used"])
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
        assert signing._broadcast_transaction.await_args.kwargs["signer"].mode == "local"
        assert all(call.kwargs["detail"].get("signer_version") == "v1" for call in mocks["record_grant_event"].await_args_list)
        assert any(call.kwargs.get("event_type") == "payment_broadcast" for call in mocks["record_grant_event"].await_args_list)

    async def test_authority_chain_uses_local_relayer(self, settings, monkeypatch):
        settings.agent_signing_relayer_mode = "auto"
        settings.cdp_configured = True
        settings.agent_signing_relayer_cdp_account = "td-relayer-v2"
        mocks = _mock_pipeline(monkeypatch, usdc_address=_L1_USDC)
        monkeypatch.setattr(signing.session_grants, "get_grant", AsyncMock(return_value=_grant(chain_id=1)))
        monkeypatch.setattr(signing, "_rpc_url_for_chain", lambda chain_id: "https://l1.invalid")

        result = await signing.execute_authorized_payment("grant-1", _RECIPIENT, 100_000, org_id="org-1")
        assert result == {"tx_hash": "0xtx", "value_usdc": 100_000}
        broadcast = signing._broadcast_transaction.await_args.kwargs
        assert broadcast["signer"].mode == "local"
        assert broadcast["chain_id"] == 1
        mocks["consume_authorization"].assert_awaited_once()

    async def test_simulation_mismatch_never_broadcasts(self, settings, monkeypatch):
        mocks = _mock_pipeline(monkeypatch, delta="0")
        with pytest.raises(SimulationMismatch):
            await signing.execute_authorized_payment("grant-1", _RECIPIENT, 100_000, org_id="org-1")
        mocks["mark_authorization_failed"].assert_awaited_once_with("auth-1")
        signing._broadcast_transaction.assert_not_awaited()

    async def test_broadcast_failure_releases_unused_authorization(self, settings, monkeypatch):
        mocks = _mock_pipeline(monkeypatch)
        signing._broadcast_transaction.side_effect = RuntimeError("RPC timeout")
        with pytest.raises(RuntimeError, match="RPC timeout"):
            await signing.execute_authorized_payment("grant-1", _RECIPIENT, 100_000, org_id="org-1")
        mocks["mark_authorization_failed"].assert_awaited_once_with("auth-1")
        mocks["set_authorization_tx_hash"].assert_not_awaited()
        assert any(call.kwargs.get("event_type") == "broadcast_failed" for call in mocks["record_grant_event"].await_args_list)

    async def test_ambiguous_broadcast_keeps_reservation_when_nonce_used(self, settings, monkeypatch):
        mocks = _mock_pipeline(monkeypatch)
        mocks["_authorization_nonce_used"].return_value = True
        signing._broadcast_transaction.side_effect = RuntimeError("RPC timeout")
        with pytest.raises(RuntimeError, match="RPC timeout"):
            await signing.execute_authorized_payment("grant-1", _RECIPIENT, 100_000, org_id="org-1")
        mocks["mark_authorization_failed"].assert_not_awaited()
        assert any(
            call.kwargs.get("event_type") == "broadcast_unconfirmed" for call in mocks["record_grant_event"].await_args_list
        )

    async def test_nonce_check_failure_keeps_reservation(self, settings, monkeypatch):
        mocks = _mock_pipeline(monkeypatch)
        mocks["_authorization_nonce_used"].side_effect = RuntimeError("eth_call failed")
        signing._broadcast_transaction.side_effect = RuntimeError("RPC timeout")
        with pytest.raises(RuntimeError, match="RPC timeout"):
            await signing.execute_authorized_payment("grant-1", _RECIPIENT, 100_000, org_id="org-1")
        mocks["mark_authorization_failed"].assert_not_awaited()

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

    async def test_bad_signer_config_never_consumes_authorization(self, settings, monkeypatch):
        mocks = _mock_pipeline(monkeypatch)
        monkeypatch.setattr(signing, "resolve_relayer_signer", AsyncMock(side_effect=RuntimeError("retired relayer")))
        with pytest.raises(RuntimeError, match="retired relayer"):
            await signing.execute_authorized_payment("grant-1", _RECIPIENT, 100_000, org_id="org-1")
        mocks["consume_authorization"].assert_not_awaited()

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


class TestAuthorizationNonceLookup:
    async def test_reads_nonces_selector_and_decodes_bool(self, monkeypatch):
        class _Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

        rpc = AsyncMock(return_value="0x" + "00" * 31 + "01")
        monkeypatch.setattr(signing.httpx, "AsyncClient", lambda **_kwargs: _Client())
        monkeypatch.setattr(signing, "_rpc", rpc)

        used = await signing._authorization_nonce_used(
            rpc_url="https://rpc.invalid", usdc_address=_USDC, owner=_OWNER, nonce="0x" + "ab" * 32
        )
        assert used is True
        method, params = rpc.await_args.args[2:4]
        assert method == "eth_call"
        assert params[0]["to"] == _USDC
        assert params[0]["data"].startswith("0xd7233651")


class _CdpStub:
    def __init__(self):
        self.evm = SimpleNamespace(
            get_account=AsyncMock(return_value=SimpleNamespace(address=_RELAYER)),
            send_transaction=AsyncMock(return_value="0x" + "ab" * 32),
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


class _HttpClientStub:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


class TestRelayerSignerResolution:
    async def test_cdp_mode_uses_tee_account_and_no_private_key(self, settings, monkeypatch):
        import cdp

        settings.agent_signing_relayer_mode = "cdp"
        settings.agent_signing_relayer_cdp_account = "td-relayer-v2"
        settings.cdp_configured = True
        monkeypatch.setattr(cdp, "CdpClient", _CdpStub)

        signer = await signing.resolve_relayer_signer()
        assert signer.mode == "cdp"
        assert signer.address == _RELAYER
        assert signer.version == "v1"
        assert signer.private_key == ""

    async def test_retired_account_fails_closed(self, settings, monkeypatch):
        import cdp

        settings.agent_signing_relayer_mode = "cdp"
        settings.agent_signing_relayer_cdp_account = "td-relayer-old"
        settings.agent_signing_relayer_retired_accounts = "td-relayer-old"
        settings.cdp_configured = True
        monkeypatch.setattr(cdp, "CdpClient", _CdpStub)

        with pytest.raises(RuntimeError, match="retired"):
            await signing.resolve_relayer_signer()

    async def test_authority_chain_forces_local_even_when_cdp_is_configured(self, settings, monkeypatch):
        import cdp

        settings.agent_signing_relayer_mode = "auto"
        settings.agent_signing_relayer_cdp_account = "td-relayer-v2"
        settings.cdp_configured = True
        monkeypatch.setattr(cdp, "CdpClient", _CdpStub)

        signer = await signing.resolve_relayer_signer(chain_id=1)
        assert signer.mode == "local"
        assert signer.private_key == _KEY

    async def test_authority_chain_without_local_key_fails_closed(self, settings):
        settings.agent_signing_relayer_mode = "auto"
        settings.cdp_configured = True
        settings.agent_signing_relayer_cdp_account = "td-relayer-v2"
        settings.agent_signing_relayer_private_key = ""

        with pytest.raises(RuntimeError, match="AGENT_SIGNING_RELAYER_PRIVATE_KEY"):
            await signing.resolve_relayer_signer(chain_id=1)

    async def test_local_mode_derives_address_from_key(self, settings):
        signer = await signing.resolve_relayer_signer()
        assert signer.mode == "local"
        assert signer.address == _RELAYER
        assert signer.private_key == _KEY

    async def test_auto_prefers_cdp_when_configured(self, settings, monkeypatch):
        import cdp

        settings.agent_signing_relayer_mode = "auto"
        settings.agent_signing_relayer_cdp_account = "td-relayer-v2"
        settings.cdp_configured = True
        monkeypatch.setattr(cdp, "CdpClient", _CdpStub)

        signer = await signing.resolve_relayer_signer()
        assert signer.mode == "cdp"


class TestCdpBroadcast:
    async def test_sends_eip1559_tx_with_idempotency_key(self, monkeypatch):
        import cdp

        stub = _CdpStub()
        monkeypatch.setattr(cdp, "CdpClient", lambda: stub)
        monkeypatch.setattr(signing.httpx, "AsyncClient", lambda **_kwargs: _HttpClientStub())
        rpc = AsyncMock(side_effect=["0x1", "0x5208", "0x3b9aca00"])
        monkeypatch.setattr(signing, "_rpc", rpc)

        signer = signing.RelayerSigner(mode="cdp", address=_RELAYER, version="v2")
        tx_hash = await signing._broadcast_cdp_transaction(
            signer=signer,
            rpc_url="https://rpc.invalid",
            to=_USDC,
            data="0xcf092995",
            chain_id=84532,
            idempotency_key="0x" + "ab" * 32,
        )
        assert tx_hash == "0x" + "ab" * 32
        args = stub.evm.send_transaction.await_args.args
        assert args[0] == _RELAYER
        assert type(args[1]).__name__ == "DynamicFeeTransaction"
        assert args[2] == "base-sepolia"
        assert stub.evm.send_transaction.await_args.kwargs["idempotency_key"] == "0x" + "ab" * 32

    async def test_ethereum_l1_uses_ethereum_network(self, monkeypatch):
        import cdp

        stub = _CdpStub()
        monkeypatch.setattr(cdp, "CdpClient", lambda: stub)
        monkeypatch.setattr(signing.httpx, "AsyncClient", lambda **_kwargs: _HttpClientStub())
        monkeypatch.setattr(signing, "_rpc", AsyncMock(side_effect=["0x1", "0x5208", "0x3b9aca00"]))

        signer = signing.RelayerSigner(mode="cdp", address=_RELAYER, version="v2")
        await signing._broadcast_cdp_transaction(
            signer=signer,
            rpc_url="https://rpc.invalid",
            to=_USDC,
            data="0xcf092995",
            chain_id=1,
            idempotency_key="0x" + "ab" * 32,
        )
        args = stub.evm.send_transaction.await_args.args
        assert args[1].as_dict()["chainId"] == 1
        assert args[2] == "ethereum"
