# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.

"""DeBank wallet ledger: slow-burn position snapshots, diffs, and offline queries.

``poll`` refreshes a rotating batch of watched wallets (billable DeBank calls),
diffs each wallet's token positions against its previous snapshot, and appends
alerts to that wallet's local ledger file. ``query`` answers from the ledger
without any API call unless ``--refresh`` is given.

Fail-closed rules (no false alerts, no lost data):
- a fetch error, non-list payload, corrupt snapshot, or suspicious empty
  payload never overwrites a snapshot and never produces diffs;
- the first poll of a wallet is a baseline with no alerts;
- an unconfigured/sample wallet list refuses to poll (exit 2).

Exit codes: poll 0 = all batch wallets updated, 1 = one or more skipped,
2 = configuration error. query 0 = answered, 1 = no ledger data yet.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from scripts.debank_ledger.wallets import WalletError, load_wallets
from tools._internals import _debank
from tools._internals._http_session import close_http_sessions

DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "data"

_MIN_USD_ENV = "DEBANK_LEDGER_MIN_USD"
_EXIT_PCT_ENV = "DEBANK_LEDGER_EXIT_PCT"
_BATCH_ENV = "DEBANK_LEDGER_BATCH"
_STALE_DAYS_ENV = "DEBANK_LEDGER_STALE_DAYS"
_DATA_DIR_ENV = "DEBANK_LEDGER_DATA"

_MAX_DIFFS = 1000

Fetcher = Callable[[str], Awaitable[_debank.DebankEndpointSnapshot]]


class LedgerError(ValueError):
    """Raised on invalid configuration or an unexpected payload shape."""


@dataclass(frozen=True)
class LedgerConfig:
    data_dir: Path
    min_usd: float
    exit_pct: float
    batch: int
    stale_days: int


async def fetch_wallet_tokens(wallet: str) -> _debank.DebankEndpointSnapshot:
    """Default billable fetcher; tests monkeypatch this."""
    return await _debank.get_wallet_tokens(wallet)


def _env_number(name: str, default: float, *, integer: bool = False) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw) if integer else float(raw)
    except ValueError as exc:
        raise LedgerError(f"{name} must be a number, got {raw!r}") from exc
    return value


def load_config(
    *,
    data_dir: str | None = None,
    batch: int | None = None,
) -> LedgerConfig:
    """Build the ledger config from CLI overrides and environment variables."""
    resolved_dir = Path(data_dir) if data_dir else Path(os.getenv(_DATA_DIR_ENV, "").strip() or DEFAULT_DATA_DIR)
    min_usd = float(_env_number(_MIN_USD_ENV, 10_000.0))
    exit_pct = float(_env_number(_EXIT_PCT_ENV, 50.0))
    resolved_batch = int(batch if batch is not None else _env_number(_BATCH_ENV, 2, integer=True))
    stale_days = int(_env_number(_STALE_DAYS_ENV, 7, integer=True))

    if min_usd <= 0:
        raise LedgerError(f"{_MIN_USD_ENV} must be > 0, got {min_usd}")
    if not 0 < exit_pct < 100:
        raise LedgerError(f"{_EXIT_PCT_ENV} must be in (0, 100), got {exit_pct}")
    if resolved_batch <= 0:
        raise LedgerError(f"batch must be > 0, got {resolved_batch}")
    if stale_days <= 0:
        raise LedgerError(f"{_STALE_DAYS_ENV} must be > 0, got {stale_days}")
    return LedgerConfig(data_dir=resolved_dir, min_usd=min_usd, exit_pct=exit_pct, batch=resolved_batch, stale_days=stale_days)


def select_batch(wallets: list[str], batch: int, day: int) -> list[str]:
    """Deterministic daily rotation: consecutive batches cover every wallet."""
    if batch <= 0:
        raise LedgerError(f"batch must be > 0, got {batch}")
    if batch >= len(wallets):
        return list(wallets)
    start = day % len(wallets)
    return [wallets[(start + offset) % len(wallets)] for offset in range(batch)]


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def normalize_tokens(payload: Any) -> dict[str, dict[str, Any]]:
    """Map DeBank ``/v1/user/token`` rows to ``token_id -> fields``; raise on non-list."""
    if not isinstance(payload, list):
        raise LedgerError(f"unexpected token payload type {type(payload).__name__}")
    tokens: dict[str, dict[str, Any]] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        token_id = item.get("id")
        if not isinstance(token_id, str) or not token_id:
            continue
        tokens[token_id] = {
            "chain_id": str(item.get("chain_id") or token_id.split(":", 1)[0]),
            "symbol": str(item.get("symbol") or ""),
            "usd_value": round(_as_float(item.get("usd_value")), 4),
            "amount": _as_float(item.get("amount")),
            "price": _as_float(item.get("price")),
        }
    return tokens


def _alert(
    kind: str,
    wallet: str,
    token_id: str,
    meta: dict[str, Any],
    prev_usd: float,
    curr_usd: float,
    ts: str,
) -> dict[str, Any]:
    return {
        "ts": ts,
        "wallet": wallet,
        "kind": kind,
        "token_id": token_id,
        "symbol": meta.get("symbol", ""),
        "chain_id": meta.get("chain_id", ""),
        "prev_usd": round(prev_usd, 2),
        "curr_usd": round(curr_usd, 2),
        "delta_usd": round(curr_usd - prev_usd, 2),
    }


def diff_positions(
    *,
    wallet: str,
    prev_tokens: dict[str, dict[str, Any]],
    curr_tokens: dict[str, dict[str, Any]],
    prev_diffs: list[dict[str, Any]],
    min_usd: float,
    exit_pct: float,
    ts: str,
) -> list[dict[str, Any]]:
    """Alert on material position changes.

    - ``new``: token not previously held, now >= min_usd.
    - ``add``: existing position grew by >= min_usd.
    - ``exit``: position dropped by >= exit_pct (or vanished) from a >= min_usd
      base; a repeat exit alert for the same token is suppressed while the
      position stays below the threshold.
    """
    alerts: list[dict[str, Any]] = []
    prior_exits = {d.get("token_id") for d in prev_diffs if d.get("kind") == "exit"}

    for token_id, curr in curr_tokens.items():
        curr_usd = curr["usd_value"]
        prev = prev_tokens.get(token_id)
        if prev is None:
            if curr_usd >= min_usd:
                alerts.append(_alert("new", wallet, token_id, curr, 0.0, curr_usd, ts))
            continue
        prev_usd = prev["usd_value"]
        if prev_usd >= min_usd and curr_usd <= prev_usd * (1.0 - exit_pct / 100.0):
            if token_id not in prior_exits:
                alerts.append(_alert("exit", wallet, token_id, curr, prev_usd, curr_usd, ts))
        elif curr_usd - prev_usd >= min_usd:
            alerts.append(_alert("add", wallet, token_id, curr, prev_usd, curr_usd, ts))

    for token_id, prev in prev_tokens.items():
        if token_id in curr_tokens:
            continue
        prev_usd = prev["usd_value"]
        if prev_usd >= min_usd and token_id not in prior_exits:
            alerts.append(_alert("exit", wallet, token_id, prev, prev_usd, 0.0, ts))

    return alerts


def wallet_path(config: LedgerConfig, wallet: str) -> Path:
    return config.data_dir / f"{wallet.lower()}.json"


def read_wallet_file(path: Path) -> dict[str, Any] | None:
    """Return the stored ledger, ``None`` if absent.

    Raises ``LedgerError`` on corrupt JSON so a bad file is never overwritten.
    """
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LedgerError(f"corrupt ledger file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise LedgerError(f"corrupt ledger file {path}: expected a JSON object")
    return data


def write_wallet_file(config: LedgerConfig, wallet: str, payload: dict[str, Any]) -> None:
    """Atomic write: tmp file + replace, so a crash never leaves a half file."""
    config.data_dir.mkdir(parents=True, exist_ok=True)
    path = wallet_path(config, wallet)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def update_wallet(config: LedgerConfig, wallet: str, fetcher: Fetcher) -> tuple[str, list[dict[str, Any]]]:
    """Refresh one wallet's snapshot. Returns ``(status, alerts)`` with status
    ``baseline`` (first fetch), ``updated`` (diffed), or ``skipped`` (failed —
    previous snapshot untouched, caller should count this as an error)."""
    ts = _now_iso()
    snapshot = await fetcher(wallet)
    if snapshot.error is not None:
        print(f"[ledger] skip {wallet}: {snapshot.error.message}", file=sys.stderr)
        return "skipped", []
    try:
        current = normalize_tokens(snapshot.payload)
    except LedgerError as exc:
        print(f"[ledger] skip {wallet}: {exc}", file=sys.stderr)
        return "skipped", []

    path = wallet_path(config, wallet)
    try:
        previous = read_wallet_file(path)
    except LedgerError as exc:
        print(f"[ledger] skip {wallet}: {exc}", file=sys.stderr)
        return "skipped", []

    if previous is None:
        write_wallet_file(config, wallet, {"wallet": wallet, "updated_at": ts, "tokens": current, "diffs": []})
        return "baseline", []

    prev_tokens = previous.get("tokens") or {}
    if not current and prev_tokens:
        print(f"[ledger] skip {wallet}: empty token payload but ledger holds positions; refusing to diff", file=sys.stderr)
        return "skipped", []

    prev_diffs = previous.get("diffs") or []
    alerts = diff_positions(
        wallet=wallet,
        prev_tokens=prev_tokens,
        curr_tokens=current,
        prev_diffs=prev_diffs,
        min_usd=config.min_usd,
        exit_pct=config.exit_pct,
        ts=ts,
    )
    write_wallet_file(
        config,
        wallet,
        {
            "wallet": wallet,
            "updated_at": ts,
            "tokens": current,
            "diffs": (prev_diffs + alerts)[-_MAX_DIFFS:],
        },
    )
    return "updated", alerts


def format_alert(alert: dict[str, Any]) -> str:
    kind = alert["kind"].upper().ljust(3)
    change = f"${alert['prev_usd']:,.0f} -> ${alert['curr_usd']:,.0f}"
    symbol = alert["symbol"] or alert["token_id"]
    return f"{alert['ts']}  {kind}  {alert['wallet'][:10]}…  {alert['chain_id']}:{symbol}  {change}"


def _read_all_wallets(config: LedgerConfig) -> dict[str, dict[str, Any]]:
    ledgers: dict[str, dict[str, Any]] = {}
    if not config.data_dir.is_dir():
        return ledgers
    for path in sorted(config.data_dir.glob("*.json")):
        try:
            data = read_wallet_file(path)
        except LedgerError as exc:
            print(f"[ledger] warning: {exc}", file=sys.stderr)
            continue
        if data is not None:
            ledgers[path.stem] = data
    return ledgers


def _age_days(updated_at: str) -> float | None:
    try:
        updated = datetime.strptime(updated_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return (datetime.now(timezone.utc) - updated).total_seconds() / 86400.0


def _matches(term: str, *fields: str) -> bool:
    return any(term in field.lower() for field in fields)


async def run_poll(config: LedgerConfig, wallets: list[str], fetcher: Fetcher | None = None) -> int:
    """Poll today's rotation batch. Exit 0 = all updated, 1 = any skipped."""
    fetch = fetcher or fetch_wallet_tokens
    day = datetime.now(timezone.utc).toordinal()
    batch = select_batch(wallets, config.batch, day)
    failures = 0
    for wallet in batch:
        status, alerts = await update_wallet(config, wallet, fetch)
        if status == "skipped":
            failures += 1
            continue
        if status == "baseline":
            print(f"baseline  {wallet} (no alerts on first fetch)")
        for alert in alerts:
            print(format_alert(alert))
    print(f"[ledger] polled {len(batch)}/{len(wallets)} wallets, {failures} skipped")
    return 1 if failures else 0


def run_query(config: LedgerConfig, term: str) -> tuple[int, dict[str, Any]]:
    """Offline query over the ledger. Returns (exit_code, report) — exit 1 when
    no ledger data exists yet."""
    ledgers = _read_all_wallets(config)
    if not ledgers:
        return 1, {"error": f"no ledger data in {config.data_dir} — run `poll` first", "matched_wallets": []}

    term = term.lower()
    alerts: list[dict[str, Any]] = []
    positions: list[dict[str, Any]] = []
    matched_wallets: list[str] = []
    stale_wallets: list[str] = []
    for wallet, data in ledgers.items():
        wallet_match = _matches(term, wallet)
        stored_diffs = data.get("diffs") or []
        wallet_alerts = [
            alert
            for alert in stored_diffs
            if wallet_match
            or _matches(term, str(alert.get("token_id", "")), str(alert.get("symbol", "")), str(alert.get("chain_id", "")))
        ]
        wallet_positions = [
            {"wallet": wallet, "token_id": tid, **meta}
            for tid, meta in (data.get("tokens") or {}).items()
            if wallet_match or _matches(term, tid, str(meta.get("symbol", "")), str(meta.get("chain_id", "")))
        ]
        if wallet_match or wallet_alerts or wallet_positions:
            matched_wallets.append(wallet)
            age = _age_days(str(data.get("updated_at", "")))
            if age is None or age > config.stale_days:
                stale_wallets.append(wallet)
            alerts.extend(wallet_alerts)
            positions.extend(wallet_positions)
    alerts.sort(key=lambda a: str(a.get("ts", "")), reverse=True)
    report = {
        "alerts": alerts,
        "positions": positions,
        "matched_wallets": matched_wallets,
        "stale_wallets": stale_wallets,
        "total_wallets": len(ledgers),
    }
    return 0, report


def format_report(term: str, report: dict[str, Any]) -> str:
    if "error" in report:
        return report["error"]
    lines = [
        f'ledger query "{term}": {len(report["alerts"])} alerts, {len(report["positions"])} positions '
        f"across {report['total_wallets']} watched wallets"
    ]
    for alert in report["alerts"]:
        lines.append("  " + format_alert(alert))
    for pos in report["positions"]:
        lines.append(
            f"  HOLD   {pos['wallet'][:10]}…  {pos['chain_id']}:{pos['symbol'] or pos['token_id']}  "
            f"${pos['usd_value']:,.0f} @ ${pos['price']:g}"
        )
    if report["stale_wallets"]:
        lines.append(f"  stale (>refresh needed): {', '.join(report['stale_wallets'])} — run `poll` or add --refresh")
    return "\n".join(lines)


async def _refresh_wallets(config: LedgerConfig, wallets: list[str], fetcher: Fetcher | None = None) -> None:
    """Single call per wallet, only for matched stale wallets (query --refresh)."""
    fetch = fetcher or fetch_wallet_tokens
    for wallet in wallets:
        status, alerts = await update_wallet(config, wallet, fetch)
        if status == "skipped":
            continue
        for alert in alerts:
            print(format_alert(alert))


async def _poll_and_close(config: LedgerConfig, wallets: list[str], fetcher: Fetcher | None = None) -> int:
    try:
        return await run_poll(config, wallets, fetcher)
    finally:
        if fetcher is None:
            await close_http_sessions()


async def _query_and_close(
    config: LedgerConfig,
    term: str,
    stale_wallets: list[str],
    fetcher: Fetcher | None = None,
) -> int:
    try:
        if stale_wallets:
            await _refresh_wallets(config, stale_wallets, fetcher)
        code, report = run_query(config, term)
        print(format_report(term, report))
        return code
    finally:
        if fetcher is None:
            await close_http_sessions()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m scripts.debank_ledger", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    poll = sub.add_parser("poll", help="refresh today's rotation batch and append position-diff alerts")
    poll.add_argument("--wallets", help="path to wallet list (default: $DEBANK_LEDGER_WALLETS)")
    poll.add_argument("--data-dir", help="ledger directory (default: $DEBANK_LEDGER_DATA or scripts/debank_ledger/data)")
    poll.add_argument("--batch", type=int, help="wallets to poll this run (default: $DEBANK_LEDGER_BATCH or 2)")

    query = sub.add_parser("query", help="offline query over snapshots and alerts")
    query.add_argument("term", help="token id, symbol, chain, or wallet substring")
    query.add_argument("--data-dir", help="ledger directory (default: $DEBANK_LEDGER_DATA or scripts/debank_ledger/data)")
    query.add_argument("--refresh", action="store_true", help="make one billable call per matched stale wallet first")

    check = sub.add_parser("check-wallets", help="validate the wallet list without any network call")
    check.add_argument("--wallets", help="path to wallet list (default: $DEBANK_LEDGER_WALLETS)")
    return parser


def main(argv: list[str] | None = None, fetcher: Fetcher | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "check-wallets":
        try:
            wallet_list = load_wallets(args.wallets)
        except WalletError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        source = "sample (poll refuses this)" if wallet_list.is_sample else wallet_list.source
        dupes = f", {len(wallet_list.duplicates)} duplicates" if wallet_list.duplicates else ""
        print(f"{len(wallet_list.addresses)} wallets from {source}{dupes}")
        return 0

    try:
        config = load_config(data_dir=getattr(args, "data_dir", None), batch=getattr(args, "batch", None))
    except LedgerError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.command == "poll":
        try:
            wallet_list = load_wallets(args.wallets)
        except WalletError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if wallet_list.is_sample:
            print("refusing to poll the sample wallet list; set DEBANK_LEDGER_WALLETS or pass --wallets", file=sys.stderr)
            return 2
        if args.batch is not None and args.batch <= 0:
            print(f"--batch must be > 0, got {args.batch}", file=sys.stderr)
            return 2
        return asyncio.run(_poll_and_close(config, wallet_list.addresses, fetcher))

    # query
    code, report = run_query(config, args.term)
    if code == 1 and not args.refresh:
        print(report["error"], file=sys.stderr)
        return 1
    if args.refresh:
        matched_stale = report.get("stale_wallets", [])
        return asyncio.run(_query_and_close(config, args.term, matched_stale, fetcher))
    print(format_report(args.term, report))
    return code


if __name__ == "__main__":
    sys.exit(main())
