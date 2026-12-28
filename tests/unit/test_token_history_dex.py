# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.

"""Unit tests for scripts/token_history/dexscreener.py — DEX volume bridge."""

from __future__ import annotations

import httpx
import pytest

from scripts.token_history import dexscreener as dex


def _pair(volume: float | None, liquidity: float, address: str = "0xabc") -> dict:
    return {
        "baseToken": {"address": address},
        "volume": {"h24": volume},
        "liquidity": {"usd": liquidity},
    }


def _client(handler, **kwargs):
    sleeps: list[float] = []
    client = dex.DexScreenerClient(
        http=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=sleeps.append,
        **kwargs,
    )
    return client, sleeps


class TestLoadAddressMap:
    def test_reads_valid_sidecar(self, tmp_path):
        path = tmp_path / "addresses.json"
        path.write_text(
            '{"bitcoin": {"chain_id": "ethereum", "address": "0xabc"}, "solana": {"chain_id": "solana", "address": "So111"}, '
            '"zcash": {"chain_id": "zcash", "address": "zcash", "cex_only": true}}'
        )
        assert dex.load_address_map(path) == {
            "bitcoin": dex.DexAddress("ethereum", "0xabc"),
            "solana": dex.DexAddress("solana", "So111"),
            "zcash": dex.DexAddress("zcash", "zcash", cex_only=True),
        }

    def test_absent_path_is_empty(self, tmp_path, monkeypatch):
        assert dex.load_address_map(tmp_path / "missing.json") == {}
        monkeypatch.delenv("WATCHLIST_ADDRESSES_PATH", raising=False)
        assert dex.load_address_map() == {}

    @pytest.mark.parametrize(
        "contents",
        [
            "{not json",
            '["bitcoin"]',
            '{"bitcoin": {"chain_id": "ethereum"}}',
            '{"bitcoin": 3}',
            '{"bitcoin": {"chain_id": "ethereum", "address": "0xabc", "cex_only": "yes"}}',
        ],
    )
    def test_malformed_sidecar_raises(self, tmp_path, contents):
        path = tmp_path / "addresses.json"
        path.write_text(contents)
        with pytest.raises(dex.AddressMapError):
            dex.load_address_map(path)

    def test_env_path_is_used_when_no_argument(self, tmp_path, monkeypatch):
        path = tmp_path / "addresses.json"
        path.write_text('{"bitcoin": {"chain_id": "ethereum", "address": "0xabc"}}')
        monkeypatch.setenv("WATCHLIST_ADDRESSES_PATH", str(path))
        assert dex.load_address_map() == {"bitcoin": dex.DexAddress("ethereum", "0xabc")}


class TestAggregatePairs:
    def test_filters_thin_and_volume_less_pairs(self):
        pairs = [
            _pair(100.0, 20_000.0),
            _pair(250.0, 30_000.0),
            _pair(999.0, 9_999.0),  # below liquidity floor
            _pair(None, 50_000.0),  # no h24 volume: skipped, not counted as zero
        ]
        assert dex.aggregate_pairs(pairs) == (350.0, 50_000.0, 2)

    def test_empty_is_zero(self):
        assert dex.aggregate_pairs([]) == (0.0, 0.0, 0)

    def test_custom_liquidity_floor(self):
        pairs = [_pair(5.0, 100.0)]
        assert dex.aggregate_pairs(pairs, min_liquidity_usd=50) == (5.0, 100.0, 1)
        assert dex.aggregate_pairs(pairs, min_liquidity_usd=200) == (0.0, 0.0, 0)


class TestPairsByToken:
    def test_groups_pairs_by_either_token_address_case_insensitively(self):
        pairs = [
            _pair(100.0, 20_000.0, "0xAbC"),
            {
                "baseToken": {"address": "0xother"},
                "quoteToken": {"address": "0xDEF"},
                "volume": {"h24": 250.0},
                "liquidity": {"usd": 30_000.0},
            },
            _pair(9.0, 20_000.0, "0xunrelated"),
        ]
        assert dex.pairs_by_token(pairs, ["0xabc", "0xDEF", "0xmissing"]) == {
            "0xabc": [pairs[0]],
            "0xdef": [pairs[1]],
            "0xmissing": [],
        }

    def test_pair_between_two_tracked_tokens_counts_for_both(self):
        pair = {
            "baseToken": {"address": "0xAbC"},
            "quoteToken": {"address": "0xdef"},
            "volume": {"h24": 100.0},
            "liquidity": {"usd": 20_000.0},
        }
        assert dex.pairs_by_token([pair], ["0xabc", "0xdef"]) == {"0xabc": [pair], "0xdef": [pair]}


class TestDexScreenerClient:
    def test_honours_retry_after(self):
        responses = iter([httpx.Response(429, headers={"Retry-After": "1"}), httpx.Response(200, json=[])])
        client, sleeps = _client(lambda request: next(responses))
        assert client.fetch_token_volumes("ethereum", ["0xabc"]) == []
        assert sleeps == [1.0]

    def test_retry_after_is_capped(self):
        responses = iter([httpx.Response(429, headers={"Retry-After": "999"}), httpx.Response(200, json=[])])
        client, sleeps = _client(lambda request: next(responses))
        client.fetch_token_volumes("ethereum", ["0xabc"])
        assert sleeps == [120.0]

    def test_31_addresses_take_two_requests(self):
        paths = []

        def handler(request):
            paths.append(request.url.path)
            return httpx.Response(200, json=[])

        client, _ = _client(handler)
        addresses = [f"0x{i:040x}" for i in range(31)]
        assert client.fetch_token_volumes("ethereum", addresses) == []
        assert len(paths) == 2
        assert paths[0] == f"/tokens/v1/ethereum/{','.join(addresses[:30])}"
        assert paths[1] == f"/tokens/v1/ethereum/{addresses[30]}"

    def test_414_halves_the_batch_once(self):
        paths = []

        def handler(request):
            paths.append(request.url.path)
            return httpx.Response(414) if len(paths) == 1 else httpx.Response(200, json=[])

        client, _ = _client(handler)
        addresses = [f"0x{i:040x}" for i in range(30)]
        assert client.fetch_token_volumes("ethereum", addresses) == []
        assert len(paths) == 3  # failed request + two halves
        assert paths[1].count(",") == 14 and paths[2].count(",") == 14

    def test_other_4xx_is_not_retried(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(400, text="bad address")

        client, _ = _client(handler)
        with pytest.raises(dex.DexScreenerError, match="HTTP 400"):
            client.fetch_token_volumes("ethereum", ["0xabc"])
        assert len(calls) == 1

    def test_5xx_backs_off_then_succeeds(self):
        responses = iter([httpx.Response(503), httpx.Response(200, json=[_pair(1.0, 20_000.0)])])
        client, sleeps = _client(lambda request: next(responses))
        assert len(client.fetch_token_volumes("ethereum", ["0xabc"])) == 1
        assert len(sleeps) == 1

    def test_exhausted_retries_raise(self):
        client, _ = _client(lambda request: httpx.Response(500), retries=2)
        with pytest.raises(dex.DexScreenerError, match="after 2 attempts"):
            client.fetch_token_volumes("ethereum", ["0xabc"])
