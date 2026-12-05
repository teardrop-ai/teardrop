# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.

"""Load the private watched-wallet list for the DeBank ledger.

The production wallet list is a local gitignored file (``DEBANK_LEDGER_WALLETS``,
e.g. ``scripts/debank_ledger/wallets.txt``) so personal addresses never land in
the repo. When the env var is unset, the committed ``wallets.sample.txt`` is
used and the result is flagged ``is_sample`` so callers never make billable
DeBank calls against it.

File format (one EVM address per line):

    # comments and blank lines are ignored
    0xd8dA6BF26964aF9D7eEd9e03E53415D37aA96045
    0x1234...abcd   # inline comments are fine
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

SAMPLE_PATH = Path(__file__).resolve().parent / "wallets.sample.txt"

_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")


class WalletError(ValueError):
    """Raised when the wallet list is missing, empty, or contains invalid lines."""


@dataclass(frozen=True)
class WalletList:
    addresses: list[str]
    source: str
    is_sample: bool
    duplicates: list[str] = field(default_factory=list)


def parse_wallets(text: str, source: str = "<string>") -> tuple[list[str], list[str]]:
    """Return ``(addresses, duplicates)`` in file order; raise on any invalid line."""
    addresses: list[str] = []
    seen: set[str] = set()
    duplicates: list[str] = []
    errors: list[str] = []

    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip().rstrip(",").strip().strip("\"'").strip()
        if not line:
            continue
        if not _ADDRESS_RE.match(line):
            errors.append(f"{source}:{lineno}: invalid EVM address {raw.strip()!r}")
            continue
        address = line.lower()
        if address in seen:
            duplicates.append(address)
            continue
        seen.add(address)
        addresses.append(address)

    if errors:
        raise WalletError("wallet list has invalid lines:\n  " + "\n  ".join(errors))
    if not addresses:
        raise WalletError(f"wallet list {source} contains no addresses")
    return addresses, duplicates


def load_wallets(path: str | None = None) -> WalletList:
    """Load from *path*, else ``DEBANK_LEDGER_WALLETS``, else the committed sample.

    A configured path that is missing or unreadable is an error; it never falls
    back to the sample, because polling the wrong list spends billable API units.
    """
    configured = path if path is not None else os.getenv("DEBANK_LEDGER_WALLETS", "").strip()
    if configured:
        target, is_sample = Path(configured), False
        if not target.is_file():
            raise WalletError(f"DEBANK_LEDGER_WALLETS {configured!r} does not exist or is not a file")
    else:
        target, is_sample = SAMPLE_PATH, True

    try:
        text = target.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise WalletError(f"cannot read wallet list {target}: {exc}") from exc

    addresses, duplicates = parse_wallets(text, source=str(target))
    return WalletList(addresses=addresses, source=str(target), is_sample=is_sample, duplicates=duplicates)
