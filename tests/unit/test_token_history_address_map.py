# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.

"""Unit tests for scripts/token_history/build_address_map.py."""

from __future__ import annotations

import json

import httpx

from scripts.token_history import build_address_map as builder
from scripts.token_history import fetch_tokens as job
from scripts.token_history.dexscreener import DexAddress


class FakeClient:
    def __init__(self, platforms):
        self.platforms = platforms
        self.calls: list[str] = []
        self.http = type("Http", (), {"close": lambda self: None})()

    def fetch_coin_platforms(self, token_id):
        self.calls.append(token_id)
        return self.platforms.get(token_id, {})


class FailingClient:
    http = type("Http", (), {"close": lambda self: None})()

    def fetch_coin_platforms(self, token_id):
        raise job.CoinGeckoError("HTTP 429")


def _watchlist(tmp_path, text):
    path = tmp_path / "watchlist.txt"
    path.write_text(text, encoding="utf-8")
    return path


def _run(tmp_path, monkeypatch, platforms, *args):
    client = FakeClient(platforms)
    monkeypatch.setattr(builder, "CoinGeckoClient", lambda **kwargs: client)
    code = builder.main(["--watchlist", str(_watchlist(tmp_path, "bitcoin\nethereum\n")), *args])
    return code, client


class TestChooseAddress:
    def test_chain_priority(self):
        platforms = {
            "binance-smart-chain": "0xbsc",
            "base": "0xbase",
            "solana": "So111",
            "ethereum": "0xeth",
            "arbitrum-one": "0xarb",
        }
        assert builder.choose_address("token", platforms) == DexAddress("ethereum", "0xeth")
        assert builder.choose_address("token", platforms, ("base", "bsc")) == DexAddress("base", "0xbase")
        assert builder.choose_address("token", platforms, ("solana", "base")) == DexAddress("solana", "So111")
        assert builder.choose_address("token", platforms, ("bsc",)) == DexAddress("bsc", "0xbsc")

    def test_unknown_platforms_are_ignored(self):
        assert builder.choose_address("token", {"unknown-chain": "0x1"}) == DexAddress("token", "token")

    def test_native_fallbacks_and_overrides(self):
        assert builder.choose_address("bitcoin", {}) == DexAddress("bitcoin", "bitcoin")
        assert builder.choose_address("solana", {}) == DexAddress("solana", builder.NATIVE_FALLBACKS["solana"].address)
        override = {"bitcoin": DexAddress("bitcoin", "bc1qcustom")}
        assert builder.choose_address("bitcoin", {}, native_overrides=override) == override["bitcoin"]

    def test_new_platform_keys_and_native_l1s(self):
        assert builder.choose_address("sui", {"sui": "0x2::sui::SUI"}) == DexAddress("sui", "0x2::sui::SUI")
        assert builder.choose_address("ripple", {}) == DexAddress("xrpl", "ripple")
        assert builder.choose_address("avalanche-2", {}) == DexAddress("avalanche", "avalanche-2")


class TestGenerate:
    def test_commented_tokens_are_not_queried(self, tmp_path, monkeypatch, capsys):
        path = _watchlist(tmp_path, 'bitcoin\n# ethereum   <- removed\n# "solana", <- removed\n')
        client = FakeClient({"bitcoin": {}, "ethereum": {"ethereum": "0xeth"}})
        monkeypatch.setattr(builder, "CoinGeckoClient", lambda **kwargs: client)
        assert builder.main(["--watchlist", str(path)]) == 0
        assert client.calls == ["bitcoin"]
        captured = capsys.readouterr()
        generated = json.loads(captured.out)
        assert list(generated) == ["bitcoin"]
        assert "Verify native placeholder(s): bitcoin" in captured.err

    def test_native_override_file_is_used(self, tmp_path, monkeypatch, capsys):
        overrides = tmp_path / "overrides.json"
        overrides.write_text('{"bitcoin": {"chain_id": "bitcoin", "address": "bc1qcustom"}}', encoding="utf-8")
        code, _ = _run(tmp_path, monkeypatch, {}, "--native-overrides", str(overrides))
        assert code == 0
        assert json.loads(capsys.readouterr().out)["bitcoin"]["address"] == "bc1qcustom"

    def test_unresolved_token_fails_only_with_strict(self, tmp_path, monkeypatch):
        code, _ = _run(tmp_path, monkeypatch, {"bitcoin": {}})
        assert code == 0  # ethereum has a native fallback
        path = _watchlist(tmp_path, "unknowncoin\n")
        client = FailingClient()
        monkeypatch.setattr(builder, "CoinGeckoClient", lambda **kwargs: client)
        assert builder.main(["--watchlist", str(path), "--strict"]) == 1


class TestOutput:
    def test_dry_run_does_not_write_and_force_guards_overwrite(self, tmp_path, monkeypatch, capsys):
        out = tmp_path / "addresses.json"
        code, _ = _run(tmp_path, monkeypatch, {}, "--out", str(out), "--dry-run")
        assert code == 0 and not out.exists()
        assert json.loads(capsys.readouterr().out)
        _run(tmp_path, monkeypatch, {}, "--out", str(out))
        assert out.exists()
        assert _run(tmp_path, monkeypatch, {}, "--out", str(out))[0] == 2
        assert _run(tmp_path, monkeypatch, {}, "--out", str(out), "--force")[0] == 0

    def test_validate_is_a_predeploy_gate(self, tmp_path, monkeypatch, capsys):
        sidecar = tmp_path / "addresses.json"
        sidecar.write_text('{"bitcoin": {"chain_id": "bitcoin", "address": "bitcoin"}}', encoding="utf-8")
        path = _watchlist(tmp_path, "bitcoin\nethereum\n")
        assert builder.main(["--watchlist", str(path), "--validate", str(sidecar)]) == 1
        assert "missing 1 active token(s): ethereum" in capsys.readouterr().err
        sidecar.write_text(
            '{"bitcoin": {"chain_id": "bitcoin", "address": "bitcoin"}, '
            '"ethereum": {"chain_id": "ethereum", "address": "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"}}',
            encoding="utf-8",
        )
        assert builder.main(["--watchlist", str(path), "--validate", str(sidecar)]) == 0
        captured = capsys.readouterr()
        assert "verify native placeholder address(es): bitcoin" in captured.err


class TestCoinGeckoPlatformFetch:
    def test_fetch_coin_platforms(self):
        def handler(request):
            assert request.url.path.endswith("/coins/bitcoin")
            return httpx.Response(200, json={"platforms": {"": "", "ethereum": "0xabc"}})

        client = job.CoinGeckoClient(
            http=httpx.Client(transport=httpx.MockTransport(handler)),
            limiter=job.RateLimiter(max_rpm=1000, sleep=lambda _: None),
        )
        assert client.fetch_coin_platforms("bitcoin") == {"ethereum": "0xabc"}
