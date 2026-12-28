# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.

"""Generate the DEX address sidecar from the active CoinGecko watchlist.

For every active watchlist id (commented-out lines are ignored by
``watchlist.load_watchlist``), this calls CoinGecko ``/coins/{id}`` and picks
the first platform in your chain priority:

    ethereum -> solana -> arbitrum -> base -> bsc -> (other known chains)

Native L1s such as ``bitcoin`` have no CoinGecko platform entry. They fall back
to a small curated map; entries marked "verify" have no canonical DEX contract
address and should be checked before the sidecar is deployed. Override any of
them with ``--native-overrides`` (same JSON shape as the sidecar).

    python -m scripts.token_history.build_address_map --dry-run
    python -m scripts.token_history.build_address_map --out addresses.json
    python -m scripts.token_history.build_address_map --validate addresses.json

The generated JSON is printed to stdout; progress and warnings go to stderr.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from scripts.token_history.dexscreener import AddressMapError, DexAddress, load_address_map
from scripts.token_history.fetch_tokens import (
    DEFAULT_BASE_URL,
    CoinGeckoClient,
    CoinGeckoError,
    _err,
)
from scripts.token_history.watchlist import WatchlistError, load_watchlist


def _info(message: str = "") -> None:
    print(message, file=sys.stderr, flush=True)


CHAIN_PRIORITY = ("ethereum", "solana", "arbitrum", "base", "bsc", "polygon", "optimism", "avalanche", "tron")

PLATFORM_TO_CHAIN = {
    "ethereum": "ethereum",
    "solana": "solana",
    "arbitrum-one": "arbitrum",
    "arbitrum-nova": "arbitrum",
    "base": "base",
    "binance-smart-chain": "bsc",
    "polygon-pos": "polygon",
    "optimistic-ethereum": "optimism",
    "avalanche": "avalanche",
    "tron": "tron",
    "fantom": "fantom",
    "cronos": "cronos",
    "cardano": "cardano",
    "bitcoin": "bitcoin",
    "litecoin": "litecoin",
    "dogecoin": "dogecoin",
    "sui": "sui",
    "near": "near",
    "aptos": "aptos",
    "celo": "celo",
    "algorand": "algorand",
    "flow": "flow",
    "hedera-hashgraph": "hedera",
    "xrpl": "xrpl",
    "sei": "sei",
    "blast": "blast",
    "sonic": "sonic",
    "berachain": "berachain",
    "monad": "monad",
    "celestia": "celestia",
    "stellar": "stellar",
    "polkadot": "polkadot",
    "hyperliquid": "hyperliquid",
    "bittensor": "bittensor",
    "kaspa": "kaspa",
    "dash": "dash",
    "decred": "decred",
    "monero": "monero",
    "zcash": "zcash",
}

# Native assets have no CoinGecko platform entry. WETH/wSOL have liquid DEX
# pairs; other native chains are placeholders that need a manual address.
NATIVE_FALLBACKS = {
    "ethereum": DexAddress("ethereum", "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"),
    "solana": DexAddress("solana", "So11111111111111111111111111111111111111112"),
    "bitcoin": DexAddress("bitcoin", "bitcoin"),
    "litecoin": DexAddress("litecoin", "litecoin"),
    "dogecoin": DexAddress("dogecoin", "dogecoin"),
    "ripple": DexAddress("xrpl", "ripple"),
    "cardano": DexAddress("cardano", "cardano"),
    "avalanche-2": DexAddress("avalanche", "avalanche-2"),
    "hyperliquid": DexAddress("hyperliquid", "hyperliquid"),
    "bittensor": DexAddress("bittensor", "bittensor"),
    "akash-network": DexAddress("akash", "akash-network"),
    "decred": DexAddress("decred", "decred"),
    "monero": DexAddress("monero", "monero"),
    "tron": DexAddress("tron", "tron"),
    "kaspa": DexAddress("kaspa", "kaspa"),
    "hedera-hashgraph": DexAddress("hedera", "hedera-hashgraph"),
    "zcash": DexAddress("zcash", "zcash"),
    "vaulta": DexAddress("eos", "vaulta"),
    "sei-network": DexAddress("sei", "sei-network"),
    "berachain-bera": DexAddress("berachain", "berachain-bera"),
    "thorchain": DexAddress("thorchain", "thorchain"),
    "algorand": DexAddress("algorand", "algorand"),
    "filecoin": DexAddress("filecoin", "filecoin"),
    "celestia": DexAddress("celestia", "celestia"),
    "stellar": DexAddress("stellar", "stellar"),
    "blockstack": DexAddress("stacks", "blockstack"),
    "monad": DexAddress("monad", "monad"),
    "pi-network": DexAddress("pi", "pi-network"),
    "dash": DexAddress("dash", "dash"),
    "sonic-3": DexAddress("sonic", "sonic-3"),
    "blast": DexAddress("blast", "blast"),
    "polkadot": DexAddress("polkadot", "polkadot"),
    "aptos": DexAddress("aptos", "aptos"),
    "celo": DexAddress("celo", "celo"),
    "flow": DexAddress("flow", "flow"),
}


def is_placeholder(choice: DexAddress) -> bool:
    """Native ids with no DEX contract are marked cex_only or use address == chain_id."""
    return choice.cex_only or choice.address == choice.chain_id


def choose_address(
    token_id: str,
    platforms: Mapping[str, str],
    priority: Sequence[str] = CHAIN_PRIORITY,
    native_overrides: Mapping[str, DexAddress] | None = None,
) -> DexAddress | None:
    """Pick the first mapped platform by priority, else a native fallback."""
    if native_overrides and token_id in native_overrides:
        return native_overrides[token_id]

    by_chain: dict[str, str] = {}
    for key, address in platforms.items():
        chain = PLATFORM_TO_CHAIN.get(key.lower())
        if chain and address and isinstance(address, str) and chain not in by_chain:
            by_chain[chain] = address.strip()
    for chain in (*priority, *sorted(by_chain)):
        if chain in by_chain:
            return DexAddress(chain, by_chain[chain])
    return NATIVE_FALLBACKS.get(token_id, DexAddress(token_id, token_id))


def generate_map(
    client: Any,
    token_ids: Sequence[str],
    priority: Sequence[str] = CHAIN_PRIORITY,
    native_overrides: Mapping[str, DexAddress] | None = None,
) -> tuple[dict[str, DexAddress], list[str], list[str]]:
    """Return ``(addresses, unresolved_ids, needs_review_ids)``; API errors are non-fatal."""
    addresses: dict[str, DexAddress] = {}
    unresolved: list[str] = []
    review: list[str] = []
    for token_id in token_ids:
        try:
            platforms = client.fetch_coin_platforms(token_id)
        except CoinGeckoError as exc:
            _err(f"[warn] CoinGecko lookup failed for {token_id}: {exc}")
            unresolved.append(token_id)
            continue
        choice = choose_address(token_id, platforms, priority, native_overrides)
        addresses[token_id] = choice
        if is_placeholder(choice) and not (native_overrides and token_id in native_overrides):
            review.append(token_id)
        _info(f"  {token_id}: {choice.chain_id}/{choice.address}")
    return addresses, unresolved, review


def missing_tokens(addresses: Mapping[str, DexAddress], token_ids: Sequence[str]) -> list[str]:
    """Active watchlist ids absent from the sidecar (the pre-deploy gate)."""
    return [token_id for token_id in token_ids if token_id not in addresses]


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build or validate the DEX address sidecar for token_history.")
    parser.add_argument("--watchlist", default=None, help="watchlist file (default: $WATCHLIST_PATH)")
    parser.add_argument("--out", default=None, help="write JSON here (default: stdout only)")
    parser.add_argument("--validate", default=None, metavar="PATH", help="validate an existing sidecar against the watchlist")
    parser.add_argument("--native-overrides", default=None, help="sidecar-shaped JSON of manual chain/address overrides")
    parser.add_argument(
        "--priority",
        default=",".join(CHAIN_PRIORITY),
        help=f"comma-separated chain priority (default: {','.join(CHAIN_PRIORITY)})",
    )
    parser.add_argument("--dry-run", action="store_true", help="report without writing --out")
    parser.add_argument("--force", action="store_true", help="overwrite --out if it already exists")
    parser.add_argument("--strict", action="store_true", help="exit 1 if any active token cannot be mapped")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        watchlist = load_watchlist(args.watchlist)
    except WatchlistError as exc:
        _err(f"[error] {exc}")
        return 2

    if args.validate:
        try:
            addresses = load_address_map(args.validate)
        except AddressMapError as exc:
            _err(f"[error] {exc}")
            return 2
        missing = missing_tokens(addresses, watchlist.token_ids)
        if missing:
            _err(f"[error] sidecar is missing {len(missing)} active token(s): {', '.join(missing)}")
            return 1
        placeholders = [
            token_id for token_id in watchlist.token_ids if token_id in addresses and is_placeholder(addresses[token_id])
        ]
        if placeholders:
            _err(f"[warn] verify native placeholder address(es): {', '.join(placeholders)}")
        _info(f"OK: sidecar covers {len(watchlist.token_ids)} active token(s) from {watchlist.source}")
        return 0

    if watchlist.is_sample and args.out and not args.dry_run:
        _err("[error] WATCHLIST_PATH is not set; refusing to write a sidecar derived from the sample watchlist.")
        return 2
    if args.out and Path(args.out).exists() and not args.force and not args.dry_run:
        _err(f"[error] {args.out} already exists; pass --force to overwrite")
        return 2

    try:
        native_overrides = load_address_map(args.native_overrides)
    except AddressMapError as exc:
        _err(f"[error] {exc}")
        return 2

    priority = tuple(chain.strip() for chain in args.priority.split(",") if chain.strip())
    client = CoinGeckoClient(
        api_key=os.getenv("COINGECKO_API_KEY", ""),
        base_url=os.getenv("COINGECKO_BASE_URL", "") or DEFAULT_BASE_URL,
    )
    try:
        addresses, unresolved, review = generate_map(client, watchlist.token_ids, priority, native_overrides)
    finally:
        client.http.close()

    payload = json.dumps(
        {
            k: {"chain_id": v.chain_id, "address": v.address, **({"cex_only": True} if v.cex_only else {})}
            for k, v in addresses.items()
        },
        indent=2,
        sort_keys=True,
    )
    print(payload)
    _info(f"Mapped {len(addresses)} of {len(watchlist.token_ids)} active token(s) from {watchlist.source}.")
    if review:
        _info(f"Verify native placeholder(s): {', '.join(review)}")
    if args.out and not args.dry_run:
        Path(args.out).write_text(payload + "\n", encoding="utf-8")
        _info(f"Wrote {args.out}")
    elif args.out:
        _info(f"[dry run] would write {args.out}")
    return 1 if (unresolved and args.strict) else 0


if __name__ == "__main__":
    sys.exit(main())
