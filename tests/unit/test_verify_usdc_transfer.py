# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.

"""Unit tests for agent_wallets.verify_usdc_transfer — all network calls are mocked."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from teardrop.agent_wallets import verify_usdc_transfer

_TX_HASH = "0xdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
_RPC_URL = "https://sepolia.base.org"


def _mock_settings(base_rpc_url: str = _RPC_URL, timeout: int = 10):
    s = MagicMock()
    s.base_rpc_url = base_rpc_url
    s.base_sepolia_rpc_url = ""
    s.usdc_tx_confirm_timeout_seconds = timeout
    s.cdp_network = "base-sepolia"
    s.agent_wallet_enabled = True
    s.cdp_configured = True
    return s


def _rpc_receipt_response(status: str = "0x1") -> dict:
    """Minimal eth_getTransactionReceipt response with given status."""
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "transactionHash": _TX_HASH,
            "status": status,
            "blockNumber": "0x1a",
        },
    }


def _rpc_pending_response() -> dict:
    """RPC response when tx is not yet mined."""
    return {"jsonrpc": "2.0", "id": 1, "result": None}


# ─── verify_usdc_transfer ─────────────────────────────────────────────────────


class TestVerifyUsdcTransfer:
    @pytest.mark.anyio
    async def test_confirmed_success_returns_true(self, monkeypatch):
        """Mined tx with status 0x1 → True."""
        monkeypatch.setattr("teardrop.agent_wallets.get_settings", lambda: _mock_settings())
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json = MagicMock(return_value=_rpc_receipt_response("0x1"))

        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.post = AsyncMock(return_value=mock_resp)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            result = await verify_usdc_transfer(_TX_HASH, chain_id=84532, timeout_seconds=5)

        assert result is True

    @pytest.mark.anyio
    async def test_reverted_tx_returns_false(self, monkeypatch):
        """Mined tx with status 0x0 → False."""
        monkeypatch.setattr("teardrop.agent_wallets.get_settings", lambda: _mock_settings())
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json = MagicMock(return_value=_rpc_receipt_response("0x0"))

        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.post = AsyncMock(return_value=mock_resp)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            result = await verify_usdc_transfer(_TX_HASH, chain_id=84532, timeout_seconds=5)

        assert result is False

    @pytest.mark.anyio
    async def test_timeout_raises_timeout_error(self, monkeypatch):
        """No receipt within timeout → TimeoutError."""
        monkeypatch.setattr("teardrop.agent_wallets.get_settings", lambda: _mock_settings(timeout=1))
        # Freeze time so the deadline is immediately exceeded after the first poll.
        call_count = 0

        def _fast_time():
            nonlocal call_count
            call_count += 1
            # First call returns a base time; all subsequent calls return base + 2
            # (past the 1s deadline) so the loop exits quickly.
            return 0.0 if call_count == 1 else 2.0

        monkeypatch.setattr("teardrop.agent_wallets.time.monotonic", _fast_time)
        monkeypatch.setattr("teardrop.agent_wallets.asyncio.sleep", AsyncMock())

        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json = MagicMock(return_value=_rpc_pending_response())

        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.post = AsyncMock(return_value=mock_resp)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            with pytest.raises(TimeoutError):
                await verify_usdc_transfer(_TX_HASH, chain_id=84532, timeout_seconds=1)

    @pytest.mark.anyio
    async def test_no_rpc_url_raises_value_error(self, monkeypatch):
        """No base_rpc_url and unsupported chain → ValueError."""
        s = _mock_settings(base_rpc_url="")
        s.cdp_network = "base-sepolia"
        monkeypatch.setattr("teardrop.agent_wallets.get_settings", lambda: s)

        with pytest.raises(ValueError, match="No RPC URL available"):
            # chain_id=1 has no fallback in _FALLBACK_RPC
            await verify_usdc_transfer(_TX_HASH, chain_id=1, timeout_seconds=5)

    @pytest.mark.anyio
    async def test_uses_fallback_rpc_when_no_base_rpc_url(self, monkeypatch):
        """Falls back to public RPC when base_rpc_url is empty but chain is known."""
        monkeypatch.setattr("teardrop.agent_wallets.get_settings", lambda: _mock_settings(base_rpc_url=""))
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json = MagicMock(return_value=_rpc_receipt_response("0x1"))

        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.post = AsyncMock(return_value=mock_resp)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            result = await verify_usdc_transfer(_TX_HASH, chain_id=84532, timeout_seconds=5)

        assert result is True
        # Confirm it called the public fallback URL, not an empty string.
        call_args = mock_client.post.call_args
        assert "sepolia.base.org" in call_args[0][0]

    @pytest.mark.anyio
    async def test_base_sepolia_rpc_takes_precedence(self, monkeypatch):
        """Testnet receipts resolve against the Sepolia endpoint, not mainnet BASE_RPC_URL."""
        s = _mock_settings(base_rpc_url="https://mainnet.invalid")
        s.base_sepolia_rpc_url = "https://sepolia.invalid"
        monkeypatch.setattr("teardrop.agent_wallets.get_settings", lambda: s)
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json = MagicMock(return_value=_rpc_receipt_response("0x1"))
        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.post = AsyncMock(return_value=mock_resp)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client
            assert await verify_usdc_transfer(_TX_HASH, chain_id=84532, timeout_seconds=5) is True
        assert mock_client.post.call_args[0][0] == "https://sepolia.invalid"

    @pytest.mark.anyio
    async def test_polls_until_receipt_appears(self, monkeypatch):
        """Returns True after receiving None then a mined receipt."""
        monkeypatch.setattr("teardrop.agent_wallets.get_settings", lambda: _mock_settings(timeout=30))
        monkeypatch.setattr("teardrop.agent_wallets.asyncio.sleep", AsyncMock())

        responses = [_rpc_pending_response(), _rpc_pending_response(), _rpc_receipt_response("0x1")]
        resp_iter = iter(responses)

        def _next_resp(*_args, **_kwargs):
            data = next(resp_iter)
            mock_resp = MagicMock()
            mock_resp.raise_for_status = MagicMock()
            mock_resp.json = MagicMock(return_value=data)
            return mock_resp

        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.post = AsyncMock(side_effect=_next_resp)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            result = await verify_usdc_transfer(_TX_HASH, chain_id=84532, timeout_seconds=30)

        assert result is True
        assert mock_client.post.call_count == 3

    @pytest.mark.anyio
    async def test_http_error_retries(self, monkeypatch, caplog):
        """HTTPError on first poll → retries and succeeds on second."""
        caplog.set_level("DEBUG", logger="teardrop.agent_wallets")
        monkeypatch.setattr("teardrop.agent_wallets.get_settings", lambda: _mock_settings(timeout=30))
        monkeypatch.setattr("teardrop.agent_wallets.asyncio.sleep", AsyncMock())

        call_count = 0

        def _side_effect(*_args, **_kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise httpx.ConnectError("https://rpc.example/secret-key")
            mock_resp = MagicMock()
            mock_resp.raise_for_status = MagicMock()
            mock_resp.json = MagicMock(return_value=_rpc_receipt_response("0x1"))
            return mock_resp

        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.post = AsyncMock(side_effect=_side_effect)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            result = await verify_usdc_transfer(_TX_HASH, chain_id=84532, timeout_seconds=30)

        assert result is True
        assert call_count == 2
        assert "secret-key" not in caplog.text
        assert "error_type=ConnectError" in caplog.text
