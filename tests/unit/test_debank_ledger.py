# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.

"""Unit tests for scripts.debank_ledger — personal DeBank position-diff ledger.

All DeBank access is faked via the injectable fetcher; no network, no key.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from scripts.debank_ledger import ledger
from scripts.debank_ledger.wallets import WalletError, load_wallets, parse_wallets
from tools._internals._debank import DebankEndpointSnapshot, DebankError

_WALLET_A = "0x" + "a" * 40
_WALLET_B = "0x" + "b" * 40
_WALLET_C = "0x" + "c" * 40

MIN_USD = 10_000.0


def _token(token_id: str, usd: float, *, symbol: str = "TKN", chain: str = "eth") -> dict:
    return {
        "id": token_id,
        "chain_id": chain,
        "symbol": symbol,
        "usd_value": usd,
        "amount": usd,  # price == 1 keeps amounts simple
        "price": 1.0,
    }


def _snapshot(payload=None, error: DebankError | None = None) -> DebankEndpointSnapshot:
    return DebankEndpointSnapshot(payload=payload, error=error, source_fetched_at=None, source_url="test")


class FakeFetcher:
    """Async fetcher returning queued responses per wallet (last one repeats)."""

    def __init__(self, responses: dict[str, list[DebankEndpointSnapshot]]):
        self._responses = {wallet: list(queue) for wallet, queue in responses.items()}
        self.calls: list[str] = []

    async def __call__(self, wallet: str) -> DebankEndpointSnapshot:
        self.calls.append(wallet)
        queue = self._responses[wallet]
        return queue.pop(0) if len(queue) > 1 else queue[0]


def _write_ledger(data_dir, wallet: str, *, tokens: dict, diffs: list | None = None, updated_at: str = "2026-11-01T00:00:00Z"):
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / f"{wallet}.json"
    path.write_text(
        json.dumps({"wallet": wallet, "updated_at": updated_at, "tokens": tokens, "diffs": diffs or []}),
        encoding="utf-8",
    )
    return path


def _config(data_dir, **overrides) -> ledger.LedgerConfig:
    return ledger.LedgerConfig(
        data_dir=data_dir,
        min_usd=overrides.get("min_usd", MIN_USD),
        exit_pct=overrides.get("exit_pct", 50.0),
        batch=overrides.get("batch", 2),
        stale_days=overrides.get("stale_days", 7),
    )


# ---------------------------------------------------------------------------
# Wallet list
# ---------------------------------------------------------------------------


class TestParseWallets:
    def test_accepts_checksum_case_comments_and_quotes(self):
        text = f'# header\n\n{_WALLET_A.upper().replace("0X", "0x")}  # vitalik\n"{_WALLET_B}",\n'
        addresses, dupes = parse_wallets(text)
        assert addresses == [_WALLET_A, _WALLET_B]
        assert dupes == []

    def test_dedupes_case_insensitively_preserving_order(self):
        addresses, dupes = parse_wallets(f"{_WALLET_A}\n{_WALLET_A.upper().replace('0X', '0x')}\n{_WALLET_B}\n")
        assert addresses == [_WALLET_A, _WALLET_B]
        assert dupes == [_WALLET_A]

    def test_invalid_line_fails_closed_with_line_number(self):
        with pytest.raises(WalletError, match=r"wl:2: invalid EVM address 'not-an-address'"):
            parse_wallets(f"{_WALLET_A}\nnot-an-address\n", source="wl")

    def test_empty_list_is_an_error(self):
        with pytest.raises(WalletError, match="no addresses"):
            parse_wallets("# only a comment\n\n")


class TestLoadWallets:
    def test_configured_missing_path_never_falls_back_to_sample(self, monkeypatch, tmp_path):
        monkeypatch.setenv("DEBANK_LEDGER_WALLETS", str(tmp_path / "missing.txt"))
        with pytest.raises(WalletError, match="does not exist"):
            load_wallets()

    def test_unset_path_uses_sample_and_flags_it(self, monkeypatch):
        monkeypatch.delenv("DEBANK_LEDGER_WALLETS", raising=False)
        wallet_list = load_wallets()
        assert wallet_list.is_sample is True
        assert wallet_list.addresses == ["0xd8da6bf26964af9d7eed9e03e53415d37aa96045"]


# ---------------------------------------------------------------------------
# Rotation
# ---------------------------------------------------------------------------


class TestSelectBatch:
    def test_batch_at_least_wallet_count_returns_all(self):
        assert ledger.select_batch([_WALLET_A, _WALLET_B], 5, day=100) == [_WALLET_A, _WALLET_B]

    def test_is_deterministic_per_day(self):
        wallets = [_WALLET_A, _WALLET_B, _WALLET_C]
        assert ledger.select_batch(wallets, 2, day=100) == ledger.select_batch(wallets, 2, day=100)

    def test_rotation_covers_every_wallet_across_consecutive_days(self):
        wallets = [_WALLET_A, _WALLET_B, _WALLET_C]
        covered: set[str] = set()
        for day in range(100, 100 + len(wallets)):
            covered.update(ledger.select_batch(wallets, 1, day=day))
        assert covered == set(wallets)

    def test_nonpositive_batch_rejected(self):
        with pytest.raises(ledger.LedgerError, match="batch must be > 0"):
            ledger.select_batch([_WALLET_A], 0, day=1)


# ---------------------------------------------------------------------------
# Payload normalization + diffing
# ---------------------------------------------------------------------------


class TestNormalizeTokens:
    def test_maps_rows_by_token_id_with_defaults(self):
        tokens = ledger.normalize_tokens([_token("eth:0x1", 5.0), {"id": "eth:0x2"}])
        assert tokens["eth:0x1"]["usd_value"] == 5.0
        assert tokens["eth:0x2"]["usd_value"] == 0.0
        assert tokens["eth:0x2"]["chain_id"] == "eth"

    def test_skips_rows_without_id(self):
        assert ledger.normalize_tokens([{"chain_id": "eth"}, "garbage"]) == {}

    def test_non_list_payload_raises(self):
        with pytest.raises(ledger.LedgerError, match="unexpected token payload"):
            ledger.normalize_tokens({"error": "boom"})


class TestDiffPositions:
    def _diff(self, prev, curr, prev_diffs=None, **cfg):
        return ledger.diff_positions(
            wallet=_WALLET_A,
            prev_tokens=prev,
            curr_tokens=curr,
            prev_diffs=prev_diffs or [],
            min_usd=cfg.get("min_usd", MIN_USD),
            exit_pct=cfg.get("exit_pct", 50.0),
            ts="2026-11-30T00:00:00Z",
        )

    def test_new_position_at_or_above_threshold_alerts(self):
        alerts = self._diff({}, {"eth:0x1": _token("eth:0x1", 12_000)})
        assert [(a["kind"], a["token_id"]) for a in alerts] == [("new", "eth:0x1")]
        assert alerts[0]["delta_usd"] == 12_000

    def test_new_position_below_threshold_is_silent(self):
        assert self._diff({}, {"eth:0x1": _token("eth:0x1", 9_999)}) == []

    def test_growth_by_threshold_alerts_add(self):
        prev = {"eth:0x1": _token("eth:0x1", 20_000)}
        curr = {"eth:0x1": _token("eth:0x1", 40_000)}
        alerts = self._diff(prev, curr)
        assert [(a["kind"], a["delta_usd"]) for a in alerts] == [("add", 20_000)]

    def test_small_growth_is_silent(self):
        prev = {"eth:0x1": _token("eth:0x1", 20_000)}
        curr = {"eth:0x1": _token("eth:0x1", 25_000)}
        assert self._diff(prev, curr) == []

    def test_fifty_percent_drop_from_threshold_base_alerts_exit(self):
        prev = {"eth:0x1": _token("eth:0x1", 40_000)}
        curr = {"eth:0x1": _token("eth:0x1", 20_000)}
        alerts = self._diff(prev, curr)
        assert [(a["kind"], a["delta_usd"]) for a in alerts] == [("exit", -20_000)]

    def test_small_drop_is_silent(self):
        prev = {"eth:0x1": _token("eth:0x1", 40_000)}
        curr = {"eth:0x1": _token("eth:0x1", 30_000)}
        assert self._diff(prev, curr) == []

    def test_vanished_position_above_threshold_alerts_exit(self):
        alerts = self._diff({"eth:0x1": _token("eth:0x1", 15_000)}, {})
        assert [(a["kind"], a["curr_usd"]) for a in alerts] == [("exit", 0)]

    def test_vanished_dust_below_threshold_is_silent(self):
        assert self._diff({"eth:0x1": _token("eth:0x1", 500)}, {}) == []

    def test_repeated_exit_is_suppressed_while_still_below_threshold(self):
        prev = {"eth:0x1": _token("eth:0x1", 40_000)}
        curr = {"eth:0x1": _token("eth:0x1", 10_000)}
        prior = [{"kind": "exit", "token_id": "eth:0x1"}]
        assert self._diff(prev, curr, prev_diffs=prior) == []

    def test_alerts_include_wallet_and_metadata(self):
        alerts = self._diff({}, {"eth:0x1": _token("eth:0x1", 12_000, symbol="PEPE")})
        assert alerts[0]["wallet"] == _WALLET_A
        assert alerts[0]["symbol"] == "PEPE"
        assert alerts[0]["chain_id"] == "eth"


# ---------------------------------------------------------------------------
# Poll (fail-closed behaviour)
# ---------------------------------------------------------------------------


class TestRunPoll:
    def _run(self, data_dir, fetcher, wallets=(_WALLET_A,), **cfg):
        config = _config(data_dir, **cfg)
        return asyncio.run(ledger.run_poll(config, list(wallets), fetcher))

    def test_first_fetch_is_baseline_without_alerts(self, tmp_path, capsys):
        fetcher = FakeFetcher({_WALLET_A: [_snapshot([_token("eth:0x1", 50_000)])]})
        code = self._run(tmp_path / "data", fetcher)
        assert code == 0
        stored = json.loads((tmp_path / "data" / f"{_WALLET_A}.json").read_text(encoding="utf-8"))
        assert stored["diffs"] == []
        assert "baseline" in capsys.readouterr().out

    def test_material_change_appends_alert_and_updates_snapshot(self, tmp_path):
        data = tmp_path / "data"
        first = FakeFetcher({_WALLET_A: [_snapshot([])]})
        assert self._run(data, first) == 0  # empty baseline: no prev snapshot, no alert

        second = FakeFetcher({_WALLET_A: [_snapshot([_token("eth:0x1", 50_000)])]})
        assert self._run(data, second) == 0
        stored = json.loads((data / f"{_WALLET_A}.json").read_text(encoding="utf-8"))
        assert [(a["kind"], a["token_id"]) for a in stored["diffs"]] == [("new", "eth:0x1")]
        assert stored["tokens"]["eth:0x1"]["usd_value"] == 50_000

    def test_fetch_error_skips_wallet_keeps_snapshot_and_exits_1(self, tmp_path):
        data = tmp_path / "data"
        _write_ledger(data, _WALLET_A, tokens={"eth:0x1": _token("eth:0x1", 40_000)})
        before = (data / f"{_WALLET_A}.json").read_bytes()

        error = DebankError("user_token", "rate_limited", "DeBank user_token returned HTTP 429")
        fetcher = FakeFetcher({_WALLET_A: [_snapshot(None, error=error)]})
        assert self._run(data, fetcher) == 1
        assert (data / f"{_WALLET_A}.json").read_bytes() == before

    def test_empty_payload_against_positions_never_diffs(self, tmp_path):
        data = tmp_path / "data"
        _write_ledger(data, _WALLET_A, tokens={"eth:0x1": _token("eth:0x1", 40_000)})
        before = (data / f"{_WALLET_A}.json").read_bytes()

        fetcher = FakeFetcher({_WALLET_A: [_snapshot([])]})
        assert self._run(data, fetcher) == 1
        assert (data / f"{_WALLET_A}.json").read_bytes() == before

    def test_corrupt_snapshot_is_never_overwritten(self, tmp_path):
        data = tmp_path / "data"
        data.mkdir(parents=True)
        path = data / f"{_WALLET_A}.json"
        path.write_text("{not json", encoding="utf-8")

        fetcher = FakeFetcher({_WALLET_A: [_snapshot([_token("eth:0x1", 50_000)])]})
        assert self._run(data, fetcher) == 1
        assert path.read_text(encoding="utf-8") == "{not json"

    def test_partial_failure_polls_remaining_wallets(self, tmp_path):
        data = tmp_path / "data"
        error = DebankError("user_token", "upstream_error", "request failed")
        fetcher = FakeFetcher(
            {
                _WALLET_A: [_snapshot(None, error=error)],
                _WALLET_B: [_snapshot([_token("eth:0x1", 50_000)])],
            }
        )
        code = self._run(data, fetcher, wallets=(_WALLET_A, _WALLET_B), batch=2)
        assert code == 1
        assert (data / f"{_WALLET_B}.json").is_file()  # good wallet still updated

    def test_batch_size_bounds_billable_calls(self, tmp_path):
        fetcher = FakeFetcher(
            {
                _WALLET_A: [_snapshot([])],
                _WALLET_B: [_snapshot([])],
                _WALLET_C: [_snapshot([])],
            }
        )
        assert self._run(tmp_path / "data", fetcher, wallets=(_WALLET_A, _WALLET_B, _WALLET_C), batch=2) == 0
        assert len(fetcher.calls) == 2


# ---------------------------------------------------------------------------
# Query (offline)
# ---------------------------------------------------------------------------


class TestRunQuery:
    def test_no_ledger_data_returns_error_report(self, tmp_path):
        config = _config(tmp_path / "data")
        code, report = ledger.run_query(config, "usdc")
        assert code == 1
        assert "no ledger data" in report["error"]

    def test_matches_alerts_and_positions_by_symbol(self, tmp_path):
        data = tmp_path / "data"
        _write_ledger(
            data,
            _WALLET_A,
            tokens={"eth:0xusdc": _token("eth:0xusdc", 30_000, symbol="USDC")},
            diffs=[
                {
                    "kind": "new",
                    "token_id": "eth:0xusdc",
                    "symbol": "USDC",
                    "chain_id": "eth",
                    "wallet": _WALLET_A,
                    "ts": "2026-11-20T00:00:00Z",
                    "prev_usd": 0,
                    "curr_usd": 30_000,
                    "delta_usd": 30_000,
                }
            ],
            updated_at=(datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        _write_ledger(data, _WALLET_B, tokens={"eth:0xdai": _token("eth:0xdai", 1_000, symbol="DAI")})

        code, report = ledger.run_query(_config(data), "usdc")
        assert code == 0
        assert report["matched_wallets"] == [_WALLET_A]
        assert len(report["alerts"]) == 1
        assert report["positions"][0]["symbol"] == "USDC"
        assert report["stale_wallets"] == []  # updated yesterday: age within stale_days (see next test)

    def test_stale_wallets_flagged_past_stale_days(self, tmp_path):
        data = tmp_path / "data"
        _write_ledger(data, _WALLET_A, tokens={}, updated_at="2020-01-01T00:00:00Z")
        code, report = ledger.run_query(_config(data, stale_days=7), _WALLET_A)
        assert code == 0
        assert report["stale_wallets"] == [_WALLET_A]

    def test_no_match_returns_empty_but_zero_exit(self, tmp_path):
        data = tmp_path / "data"
        _write_ledger(data, _WALLET_A, tokens={"eth:0xdai": _token("eth:0xdai", 1_000, symbol="DAI")})
        code, report = ledger.run_query(_config(data), "pepe")
        assert code == 0
        assert report["alerts"] == [] and report["positions"] == []


# ---------------------------------------------------------------------------
# CLI end-to-end (poll → query, no network)
# ---------------------------------------------------------------------------


class TestMain:
    def test_poll_then_query_full_path(self, tmp_path, capsys):
        data = str(tmp_path / "data")
        wallets_file = tmp_path / "wallets.txt"
        wallets_file.write_text(f"{_WALLET_A}\n", encoding="utf-8")

        baseline = FakeFetcher({_WALLET_A: [_snapshot([])]})
        assert ledger.main(["poll", "--wallets", str(wallets_file), "--data-dir", data, "--batch", "1"], fetcher=baseline) == 0

        mover = FakeFetcher({_WALLET_A: [_snapshot([_token("eth:0x1", 25_000)])]})
        assert ledger.main(["poll", "--wallets", str(wallets_file), "--data-dir", data, "--batch", "1"], fetcher=mover) == 0

        code = ledger.main(["query", "tkn", "--data-dir", data], fetcher=FakeFetcher({}))
        out = capsys.readouterr().out
        assert code == 0
        assert "NEW" in out and "25,000" in out and "HOLD" in out

    def test_poll_refuses_sample_wallet_list_without_fetching(self, tmp_path, monkeypatch):
        monkeypatch.delenv("DEBANK_LEDGER_WALLETS", raising=False)
        fetcher = FakeFetcher({})
        code = ledger.main(["poll", "--data-dir", str(tmp_path / "data")], fetcher=fetcher)
        assert code == 2
        assert fetcher.calls == []

    def test_poll_missing_wallet_file_exits_2(self, tmp_path):
        fetcher = FakeFetcher({})
        code = ledger.main(["poll", "--wallets", str(tmp_path / "nope.txt"), "--data-dir", str(tmp_path)], fetcher=fetcher)
        assert code == 2
        assert fetcher.calls == []

    def test_check_wallets_validates_offline(self, tmp_path, capsys):
        wallets_file = tmp_path / "wallets.txt"
        wallets_file.write_text(f"{_WALLET_A}\n{_WALLET_A}\n", encoding="utf-8")
        assert ledger.main(["check-wallets", "--wallets", str(wallets_file)]) == 0
        assert "1 wallets" in capsys.readouterr().out

    def test_check_wallets_rejects_bad_address(self, tmp_path, capsys):
        wallets_file = tmp_path / "wallets.txt"
        wallets_file.write_text("0x123\n", encoding="utf-8")
        assert ledger.main(["check-wallets", "--wallets", str(wallets_file)]) == 2
        assert "invalid EVM address" in capsys.readouterr().err

    def test_query_without_data_exits_1(self, tmp_path, capsys):
        code = ledger.main(["query", "usdc", "--data-dir", str(tmp_path / "missing")], fetcher=FakeFetcher({}))
        assert code == 1
        assert "no ledger data" in capsys.readouterr().err


def test_load_config_rejects_bad_env(monkeypatch):
    monkeypatch.setenv("DEBANK_LEDGER_MIN_USD", "not-a-number")
    with pytest.raises(ledger.LedgerError, match="must be a number"):
        ledger.load_config()

    monkeypatch.delenv("DEBANK_LEDGER_MIN_USD", raising=False)
    monkeypatch.setenv("DEBANK_LEDGER_EXIT_PCT", "150")
    with pytest.raises(ledger.LedgerError, match=r"\(0, 100\)"):
        ledger.load_config()
