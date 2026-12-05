# debank_ledger — personal wallet intelligence (private, slow-burn)

Local-only ledger of watched wallets: rotating DeBank polls → position-diff
alerts → offline query at decision time. Not a product tool; no DB, no server.

- **Data stays on this machine** (`data/<wallet>.json`, gitignored).
- **Billable calls are bounded**: `--batch` wallets per run (default 2), one
  call each via the shared DeBank adapter (60s cache, no retries).
- **Fail-closed**: fetch errors, non-list payloads, corrupt files, or an empty
  payload against a non-empty snapshot skip the wallet, keep the old snapshot,
  and exit 1 (cron notifies you). First fetch per wallet is a baseline with no
  alerts. An unconfigured/sample wallet list refuses to poll (exit 2).

## Setup

```bash
# private wallet list (gitignored): one EVM address per line
cp scripts/debank_ledger/wallets.sample.txt scripts/debank_ledger/wallets.txt
# edit wallets.txt, then:
export DEBANK_LEDGER_WALLETS=scripts/debank_ledger/wallets.txt
# DEBANK_API_KEY must be set (same setting the repo's DeBank tools use)
python -m scripts.debank_ledger check-wallets
```

## Usage

```bash
# rotation poll — run every 8h (cron / Task Scheduler), ~6 calls/day
python -m scripts.debank_ledger poll

# offline query: token id / symbol / chain / wallet substring
python -m scripts.debank_ledger query usdc
python -m scripts.debank_ledger query 0xd8da... --refresh   # +1 call per matched stale wallet
```

Tunables (env): `DEBANK_LEDGER_MIN_USD` (default 10000 — minimum USD for
`new`/`add` and for `exit` bases), `DEBANK_LEDGER_EXIT_PCT` (default 50),
`DEBANK_LEDGER_BATCH` (default 2), `DEBANK_LEDGER_STALE_DAYS` (default 7),
`DEBANK_LEDGER_DATA` (default `scripts/debank_ledger/data`).

## Alert kinds

| kind | meaning |
|---|---|
| `new` | token not previously held, now ≥ `MIN_USD` |
| `add` | existing position grew by ≥ `MIN_USD` since last poll |
| `exit` | position dropped ≥ `EXIT_PCT` (or vanished) from a ≥ `MIN_USD` base; repeated while below threshold is suppressed |

## Tests

```bash
.venv/Scripts/python -m pytest tests/unit/test_debank_ledger.py -n auto --dist load
```