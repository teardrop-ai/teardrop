# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.

"""DexScreener DEX-volume bridge for the token_history cron job.

CoinGecko does not split DEX from CEX volume, so the job stores DEX 24h volume
from DexScreener's public ``/tokens/v1/{chainId}/{tokenAddresses}`` endpoint in
a separate ``token_dex_volume`` table and joins it at read time. No API key is
required; the client is capped at 45 requests/minute, 25% under the published
60/min limit.

The address bridge is a Render Secret File (``WATCHLIST_ADDRESSES_PATH``):

    {"bitcoin": {"chain_id": "ethereum", "address": "0x..."}}

Tokens without an entry are skipped with a warning; they do not fail the run.
Entries marked ``"cex_only": true`` (native L1s with no canonical DEX contract
or mint) are skipped without a DexScreener request or a ``token_dex_volume``
row, so "no on-chain data" is never recorded as zero liquidity.
"""

from __future__ import annotations

import json
import os
import random
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from scripts.token_history.fetch_tokens import RateLimiter, _log

DEFAULT_BASE_URL = "https://api.dexscreener.com"
_ADDRESS_BATCH_SIZE = 30
_DEX_MAX_RPM = 45
_MAX_RETRY_AFTER = 120.0
_MIN_LIQUIDITY_USD = 10_000.0


class AddressMapError(ValueError):
    """Raised when the DEX address sidecar is unreadable or malformed."""


class DexScreenerError(RuntimeError):
    """Raised when a DexScreener request fails; callers log and continue."""


@dataclass(frozen=True)
class DexAddress:
    chain_id: str
    address: str
    cex_only: bool = False


def load_address_map(path: str | Path | None = None) -> dict[str, DexAddress]:
    """Load the sidecar JSON; an absent path is an empty map, bad content is an error."""
    configured = path if path is not None else os.getenv("WATCHLIST_ADDRESSES_PATH", "").strip()
    if not configured:
        return {}
    target = Path(configured)
    if not target.is_file():
        return {}
    try:
        payload = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise AddressMapError(f"cannot read DEX address map {target}: {exc}") from exc
    if not isinstance(payload, dict):
        raise AddressMapError(f"DEX address map {target} must be a JSON object keyed by CoinGecko id")

    result: dict[str, DexAddress] = {}
    for token_id, entry in payload.items():
        if not isinstance(token_id, str) or not token_id.strip():
            raise AddressMapError(f"DEX address map {target} has an empty token id")
        if not isinstance(entry, dict):
            raise AddressMapError(f"DEX address for {token_id!r} must be an object")
        missing = [key for key in ("chain_id", "address") if not isinstance(entry.get(key), str) or not entry[key].strip()]
        if missing:
            raise AddressMapError(f"DEX address for {token_id!r} is missing {', '.join(missing)}")
        cex_only = entry.get("cex_only", False)
        if not isinstance(cex_only, bool):
            raise AddressMapError(f"DEX address for {token_id!r} has a non-boolean cex_only")
        result[token_id.strip()] = DexAddress(
            chain_id=entry["chain_id"].strip(), address=entry["address"].strip(), cex_only=cex_only
        )
    return result


class DexScreenerClient:
    """Small httpx client for public token-pair lookups with bounded retries."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        http: httpx.Client | None = None,
        limiter: RateLimiter | None = None,
        sleep: Callable[[float], None] = time.sleep,
        retries: int = 3,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.http = http or httpx.Client(timeout=30.0)
        self.limiter = limiter or RateLimiter(max_rpm=_DEX_MAX_RPM, sleep=sleep)
        self._sleep = sleep
        self.retries = retries

    def _fetch_addresses(self, chain_id: str, addresses: Sequence[str], allow_halve: bool = True) -> list[dict[str, Any]]:
        path = f"/tokens/v1/{chain_id}/{','.join(addresses)}"
        url = f"{self.base_url}{path}"
        last_error = "no attempts made"

        for attempt in range(self.retries):
            self.limiter.wait()
            try:
                resp = self.http.get(url)
            except httpx.TransportError as exc:
                last_error = f"{exc.__class__.__name__}: {exc}"
                self._sleep(random.uniform(0, min(60.0, 2.0**attempt)))
                continue

            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise DexScreenerError(f"GET {path} returned invalid JSON: {exc}") from exc
                if not isinstance(data, list):
                    raise DexScreenerError(f"GET {path} returned {type(data).__name__}, expected list")
                return data

            if resp.status_code in (414, 422) and allow_halve and len(addresses) > 1:
                mid = len(addresses) // 2
                _log(f"  [dexscreener] HTTP {resp.status_code}; retrying {len(addresses)} addresses as two halves")
                return self._fetch_addresses(chain_id, addresses[:mid], False) + self._fetch_addresses(
                    chain_id, addresses[mid:], False
                )

            if resp.status_code == 429:
                try:
                    wait = float(resp.headers.get("Retry-After", ""))
                except ValueError:
                    wait = 2.0**attempt
                wait = max(0.0, min(wait, _MAX_RETRY_AFTER))
                last_error = "HTTP 429"
                _log(f"  [dexscreener] 429, waiting {wait:.0f}s (attempt {attempt + 1}/{self.retries})")
                self.limiter.backoff(wait)
                continue

            if resp.status_code >= 500:
                last_error = f"HTTP {resp.status_code}"
                self._sleep(random.uniform(0, min(60.0, 2.0**attempt)))
                continue

            raise DexScreenerError(f"GET {path} returned HTTP {resp.status_code}: {resp.text[:200]}")

        raise DexScreenerError(f"GET {path} failed after {self.retries} attempts ({last_error})")

    def fetch_token_volumes(self, chain_id: str, addresses: Sequence[str]) -> list[dict[str, Any]]:
        """Return all pair objects for *addresses*, batching at most 30 per request."""
        pairs: list[dict[str, Any]] = []
        for start in range(0, len(addresses), _ADDRESS_BATCH_SIZE):
            batch = list(addresses[start : start + _ADDRESS_BATCH_SIZE])
            pairs.extend(self._fetch_addresses(chain_id, batch))
        return pairs


def pairs_by_token(pairs: Iterable[dict[str, Any]], addresses: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """Group fetched pairs by every requested address appearing as base or quote token."""
    grouped: dict[str, list[dict[str, Any]]] = {address.lower(): [] for address in addresses}
    for pair in pairs:
        matched: set[str] = set()
        for side in ("baseToken", "quoteToken"):
            address = str((pair.get(side) or {}).get("address") or "").lower()
            if address in grouped and address not in matched:
                grouped[address].append(pair)
                matched.add(address)
    return grouped


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def aggregate_pairs(pairs: Iterable[dict[str, Any]], min_liquidity_usd: float = _MIN_LIQUIDITY_USD) -> tuple[float, float, int]:
    """Sum h24 volume/liquidity over pairs with enough liquidity; skip volume-less pairs."""
    volume = 0.0
    liquidity = 0.0
    count = 0
    for pair in pairs:
        liq = _number((pair.get("liquidity") or {}).get("usd"))
        if liq is None or liq < min_liquidity_usd:
            continue
        vol = _number((pair.get("volume") or {}).get("h24"))
        if vol is None:
            continue
        volume += vol
        liquidity += liq
        count += 1
    return volume, liquidity, count
