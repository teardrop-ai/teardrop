# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Composite token safety verdict backed by GoPlus token security and CoinGecko price liveness."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

import aiohttp
from pydantic import BaseModel, Field, field_validator
from web3 import Web3

from teardrop.config import get_settings
from tools._internals._http_session import get_coingecko_session, get_goplus_session
from tools._internals.provenance import DataProvenance, cache_age_seconds, utc_now_iso
from tools.definitions.assess_counterparty_risk import RiskFactor
from tools.definitions.http_fetch import async_validate_url
from tools.registry import ToolDefinition

logger = logging.getLogger(__name__)

_GOPLUS_TOKEN_SECURITY_URL = "https://api.gopluslabs.io/api/v1/token_security/{chain_id}"
_COINGECKO_TOKEN_PRICE_URL = "https://api.coingecko.com/api/v3/simple/token_price/{platform}"
_COINGECKO_PLATFORM_BY_CHAIN: dict[int, str] = {
    1: "ethereum",
    8453: "base",
    10: "optimistic-ethereum",
    42161: "arbitrum-one",
}

_SUPPORTED_CHAIN_IDS = tuple(sorted(_COINGECKO_PLATFORM_BY_CHAIN))
_GOPLUS_PROVIDER = "GoPlus Token Security API"
_COINGECKO_PROVIDER = "CoinGecko simple token price"
_HTTP_TIMEOUT_SECONDS = 10
_HIGH_TAX_THRESHOLD = 0.10
_MEDIUM_TAX_THRESHOLD = 0.05
_TOP10_CONCENTRATION_MEDIUM_THRESHOLD = 0.30


# ─── Schemas ─────────────────────────────────────────────────────────────────


class TokenSafetyVerdictInput(BaseModel):
    token_address: str = Field(..., description="ERC-20 token contract address (0x-prefixed)")
    chain_id: int = Field(
        ...,
        description="EVM chain id: 1 Ethereum, 8453 Base, 10 Optimism, 42161 Arbitrum",
    )

    @field_validator("token_address")
    @classmethod
    def _validate_token_address(cls, value: str) -> str:
        try:
            return Web3.to_checksum_address(value.strip())
        except (TypeError, ValueError) as exc:
            raise ValueError("token_address must be a valid 20-byte EVM address") from exc

    @field_validator("chain_id")
    @classmethod
    def _validate_chain(cls, value: int) -> int:
        if value not in _SUPPORTED_CHAIN_IDS:
            raise ValueError(f"Unsupported chain_id={value}. Supported: {_SUPPORTED_CHAIN_IDS}")
        return value


class SourceSummaryEntry(BaseModel):
    metric: str
    source: str
    fetched_at: str
    value: str | None = None


class TokenSafetyVerdictOutput(BaseModel):
    verdict: Literal["buy", "caution", "avoid", "insufficient_data"]
    verdict_reason: str
    risk_factors: list[RiskFactor] = Field(default_factory=list)
    source_summary: list[SourceSummaryEntry] = Field(default_factory=list)
    provenance: DataProvenance


# ─── Source parsing helpers ──────────────────────────────────────────────────


def _flag(entry: dict[str, Any], key: str) -> bool | None:
    """Parse a GoPlus "0"/"1" flag; None when the metric is missing."""
    raw = entry.get(key)
    if raw is None or isinstance(raw, bool):
        return None if raw is None else raw
    return str(raw).strip() == "1"


def _tax(entry: dict[str, Any], key: str) -> float | None:
    """Parse a GoPlus tax fraction in [0, 1]; None when missing or malformed."""
    raw = entry.get(key)
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if 0.0 <= value <= 1.0 else None


def _raw(entry: dict[str, Any], key: str) -> str:
    value = entry.get(key)
    return "missing" if value is None else str(value)


def _top10_concentration(entry: dict[str, Any]) -> float | None:
    """Sum of the top-10 holder percentages; None when holders are missing."""
    holders = entry.get("holders")
    if not isinstance(holders, list) or not holders:
        return None
    total = 0.0
    seen = 0
    for holder in holders[:10]:
        if not isinstance(holder, dict):
            continue
        try:
            percent = float(holder.get("percent"))
        except (TypeError, ValueError):
            continue
        if percent >= 0.0:
            total += percent
            seen += 1
    return total if seen else None


def _pct(value: float | None) -> str:
    return "?" if value is None else f"{value:.0%}"


# ─── Sources ─────────────────────────────────────────────────────────────────


def _goplus_url(chain_id: int, token_address: str) -> str:
    return f"{_GOPLUS_TOKEN_SECURITY_URL.format(chain_id=chain_id)}?contract_addresses={token_address.lower()}"


def _coingecko_url(chain_id: int, token_address: str) -> str:
    platform = _COINGECKO_PLATFORM_BY_CHAIN[chain_id]
    return f"{_COINGECKO_TOKEN_PRICE_URL.format(platform=platform)}?contract_addresses={token_address.lower()}&vs_currencies=usd"


async def _fetch_goplus_security(chain_id: int, token_address: str) -> tuple[dict[str, Any] | None, str, str | None]:
    """Fetch the GoPlus token-security record; returns (record, fetched_at, error)."""
    url = _goplus_url(chain_id, token_address)
    fetched_at = utc_now_iso()
    ssrf_err = await async_validate_url(url)
    if ssrf_err is not None:
        return None, fetched_at, f"URL validation failed: {ssrf_err}"
    session = await get_goplus_session()
    async with session.get(url, timeout=aiohttp.ClientTimeout(total=_HTTP_TIMEOUT_SECONDS)) as resp:
        if resp.status != 200:
            return None, fetched_at, f"GoPlus returned HTTP {resp.status}"
        payload = await resp.json(content_type=None)
    if not isinstance(payload, dict) or payload.get("code") != 1:
        message = payload.get("message") if isinstance(payload, dict) else "invalid payload"
        return None, fetched_at, f"GoPlus error: {message}"
    result = payload.get("result")
    record: dict[str, Any] | None = None
    if isinstance(result, dict):
        for key, value in result.items():
            if key.lower() == token_address.lower() and isinstance(value, dict):
                record = value
                break
    if not record:
        return None, fetched_at, "GoPlus returned no security record for this token"
    return record, fetched_at, None


async def _fetch_price_liveness(chain_id: int, token_address: str) -> tuple[float | None, str, str | None]:
    """CoinGecko contract-address spot price as a liveness check; returns (price_usd, fetched_at, error).

    Reuses the shared CoinGecko price session and API-key handling. A None price with no error means
    CoinGecko answered but does not track a live market for this token.
    """
    url = _coingecko_url(chain_id, token_address)
    fetched_at = utc_now_iso()
    ssrf_err = await async_validate_url(url)
    if ssrf_err is not None:
        return None, fetched_at, f"URL validation failed: {ssrf_err}"
    headers: dict[str, str] = {}
    try:
        api_key = get_settings().coingecko_api_key
        if api_key:
            headers["x-cg-demo-api-key"] = api_key
    except Exception:  # noqa: BLE001 — missing settings must not block the liveness check
        pass
    session = await get_coingecko_session()
    async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=_HTTP_TIMEOUT_SECONDS)) as resp:
        if resp.status != 200:
            return None, fetched_at, f"CoinGecko returned HTTP {resp.status}"
        payload = await resp.json(content_type=None)
    if not isinstance(payload, dict):
        return None, fetched_at, "CoinGecko returned an invalid payload"
    for key, value in payload.items():
        if key.lower() == token_address.lower() and isinstance(value, dict):
            try:
                price = value.get("usd")
                return (float(price) if price is not None else None), fetched_at, None
            except (TypeError, ValueError):
                return None, fetched_at, None
    return None, fetched_at, None


def _source_tuple(result: Any, provider: str) -> tuple[Any, str, str | None]:
    """Normalize one gathered source result into (data, fetched_at, error)."""
    if isinstance(result, BaseException):
        return None, utc_now_iso(), f"{provider} fetch failed: {result}"
    return result


# ─── Verdict fold ────────────────────────────────────────────────────────────


def _evaluate(
    token_address: str,
    chain_id: int,
    security: dict[str, Any] | None,
    security_fetched_at: str,
    security_error: str | None,
    price: float | None,
    price_fetched_at: str,
    price_error: str | None,
) -> TokenSafetyVerdictOutput:
    """Pure fold over the two sources: avoid / caution / insufficient_data / buy.

    Missing metrics never raise buy — they land as a medium data-completeness factor.
    """
    factors: list[RiskFactor] = []
    summary: list[SourceSummaryEntry] = []
    high_categories: list[str] = []
    medium_categories: list[str] = []

    def add_factor(category: str, severity: Literal["high", "medium"], detail: str) -> None:
        factors.append(RiskFactor(category=category, severity=severity, detail=detail))
        seen = high_categories if severity == "high" else medium_categories
        if category not in seen:
            seen.append(category)

    def add_summary(metric: str, source: str, fetched_at: str, value: str | None) -> None:
        summary.append(SourceSummaryEntry(metric=metric, source=source, fetched_at=fetched_at, value=value))

    security_ok = security is not None and security_error is None
    price_ok = price_error is None

    if security_ok:
        honeypot = _flag(security, "is_honeypot")
        mintable = _flag(security, "is_mintable")
        balance_control = _flag(security, "owner_change_balance")
        hidden_owner = _flag(security, "hidden_owner")
        reclaimable = _flag(security, "can_take_back_ownership")
        buy_tax = _tax(security, "buy_tax")
        sell_tax = _tax(security, "sell_tax")
        concentration = _top10_concentration(security)
        verified = _flag(security, "is_open_source")

        add_summary("is_honeypot", _GOPLUS_PROVIDER, security_fetched_at, _raw(security, "is_honeypot"))
        add_summary("buy_tax", _GOPLUS_PROVIDER, security_fetched_at, _raw(security, "buy_tax"))
        add_summary("sell_tax", _GOPLUS_PROVIDER, security_fetched_at, _raw(security, "sell_tax"))
        add_summary("is_mintable", _GOPLUS_PROVIDER, security_fetched_at, _raw(security, "is_mintable"))
        add_summary("owner_change_balance", _GOPLUS_PROVIDER, security_fetched_at, _raw(security, "owner_change_balance"))
        add_summary(
            "top10_holder_concentration",
            _GOPLUS_PROVIDER,
            security_fetched_at,
            "missing" if concentration is None else f"{concentration:.2f}",
        )
        add_summary("is_open_source", _GOPLUS_PROVIDER, security_fetched_at, _raw(security, "is_open_source"))

        if honeypot is True:
            add_factor("honeypot", "high", "GoPlus flags the token as a honeypot")
        if mintable is True:
            add_factor("mint_rights", "high", "Contract mint function can expand supply without limit")
        if balance_control is True:
            add_factor("owner_rights", "high", "Owner can change holder balances at will")
        taxes = [t for t in (buy_tax, sell_tax) if t is not None]
        worst_tax = max(taxes) if taxes else None
        tax_breakdown = f"buy {_pct(buy_tax)}, sell {_pct(sell_tax)}"
        if worst_tax is not None and worst_tax > _HIGH_TAX_THRESHOLD:
            add_factor("tax", "high", f"Buy/sell tax peaks at {_pct(worst_tax)} ({tax_breakdown}), above 10%")
        elif worst_tax is not None and worst_tax > _MEDIUM_TAX_THRESHOLD:
            add_factor("tax", "medium", f"Buy/sell tax peaks at {_pct(worst_tax)} ({tax_breakdown}), above 5%")
        if hidden_owner is True:
            add_factor("owner_rights", "medium", "Contract has a hidden owner")
        if reclaimable is True:
            add_factor("owner_rights", "medium", "Owner can take back ownership after renouncing it")
        if concentration is not None and concentration >= _TOP10_CONCENTRATION_MEDIUM_THRESHOLD:
            add_factor("concentration", "medium", f"Top-10 holders control {concentration:.0%} of supply")
        if verified is False:
            add_factor("source_verification", "medium", "Token source code is unverified on the explorer")

        missing: list[str] = []
        if honeypot is None:
            missing.append("honeypot")
        if buy_tax is None or sell_tax is None:
            missing.append("buy/sell tax")
        owner_mint_keys = ("is_mintable", "owner_address", "owner_change_balance", "hidden_owner", "can_take_back_ownership")
        if any(security.get(key) is None for key in owner_mint_keys):
            missing.append("owner/mint rights")
        if concentration is None:
            missing.append("top-10 holder concentration")
        if verified is None:
            missing.append("source verification")
        if missing:
            add_factor(
                "data_completeness",
                "medium",
                f"Required security metrics missing from the GoPlus record: {', '.join(missing)}",
            )
    else:
        add_summary("fetch", _GOPLUS_PROVIDER, security_fetched_at, f"failed: {security_error or 'no record'}")

    if price_ok:
        add_summary(
            "live_market_price_usd",
            _COINGECKO_PROVIDER,
            price_fetched_at,
            "none" if price is None else str(price),
        )
        if price is None:
            add_factor("liveness", "medium", "No live market price on CoinGecko; trading liveness unconfirmed")
    else:
        add_summary("fetch", _COINGECKO_PROVIDER, price_fetched_at, f"failed: {price_error}")

    sources_succeeded = int(security_ok) + int(price_ok)

    if high_categories:
        verdict: Literal["buy", "caution", "avoid", "insufficient_data"] = "avoid"
        reason = f"Avoid: high-severity risk evidence ({', '.join(high_categories)})."
    elif sources_succeeded < 2:
        verdict = "insufficient_data"
        reason = f"Insufficient data: only {sources_succeeded} of 2 sources answered, so retry or escalate instead of guessing."
    elif medium_categories:
        verdict = "caution"
        reason = f"Caution: medium-severity factors ({', '.join(medium_categories)})."
    else:
        verdict = "buy"
        reason = "Buy: no high- or medium-severity factors across both sources."

    fetched_times = [t for t, ok in ((security_fetched_at, security_ok), (price_fetched_at, price_ok)) if ok]
    latest_fetched_at = max(fetched_times) if fetched_times else None
    provenance = DataProvenance(
        provider=f"{_GOPLUS_PROVIDER} & {_COINGECKO_PROVIDER}",
        source_urls=[
            url
            for url, ok in (
                (_goplus_url(chain_id, token_address), security_ok),
                (_coingecko_url(chain_id, token_address), price_ok),
            )
            if ok
        ],
        retrieved_at=utc_now_iso(),
        source_fetched_at=latest_fetched_at,
        cache_hit=False,
        cache_age_seconds=cache_age_seconds(latest_fetched_at) if latest_fetched_at else None,
        cache_ttl_seconds=60,
    )
    return TokenSafetyVerdictOutput(
        verdict=verdict,
        verdict_reason=reason,
        risk_factors=factors,
        source_summary=summary,
        provenance=provenance,
    )


# ─── Main Tool Implementation ────────────────────────────────────────────────


async def token_safety_verdict(token_address: str, chain_id: int) -> dict[str, Any]:
    """Return a buy/caution/avoid/insufficient_data safety verdict for one ERC-20 token."""
    args = TokenSafetyVerdictInput(token_address=token_address, chain_id=chain_id)

    # Both sources fetch concurrently; return_exceptions isolates a per-source failure.
    security_res, price_res = await asyncio.gather(
        _fetch_goplus_security(args.chain_id, args.token_address),
        _fetch_price_liveness(args.chain_id, args.token_address),
        return_exceptions=True,
    )
    security, security_fetched_at, security_error = _source_tuple(security_res, _GOPLUS_PROVIDER)
    price, price_fetched_at, price_error = _source_tuple(price_res, _COINGECKO_PROVIDER)

    output = _evaluate(
        args.token_address,
        args.chain_id,
        security,
        security_fetched_at,
        security_error,
        price,
        price_fetched_at,
        price_error,
    )
    return output.model_dump()


TOOL = ToolDefinition(
    name="token_safety_verdict",
    version="1.0.1",
    description=(
        "Return a decision-ready token safety verdict — buy, caution, avoid, or insufficient_data — for one ERC-20 "
        "address on Ethereum, Base, Optimism, or Arbitrum, priced at 20,000 atomic USDC ($0.02) per call. Evidence is "
        "named and bounded: GoPlus token security (honeypot flags, buy/sell tax, owner and mint rights, top-10 holder "
        "concentration, source verification) plus a CoinGecko live-price liveness check. It will not audit contract "
        "code, predict prices, measure liquidity, or guess when evidence is missing — incomplete evidence returns "
        "insufficient_data or caution, never a clean buy."
    ),
    use_when=(
        "Call once per token before buying, swapping, or quoting it: the verdict branches to buy, caution, avoid, or "
        "insufficient_data with the risk factors behind it, so the caller acts on the branch instead of reading raw "
        "metrics. avoid means honeypot, unlimited mint, high tax, or owner balance control; caution flags holder "
        "concentration, unverified source, or missing metrics; insufficient_data means fewer than two sources "
        "answered — retry or escalate, never proceed."
    ),
    limitations=(
        "Heuristic screening from GoPlus indexing and CoinGecko price tracking; not a smart-contract audit, "
        "rug-pull guarantee, or investment advice. Tokens GoPlus does not index or CoinGecko does not track can "
        "return insufficient_data or caution instead of buy."
    ),
    alternatives=["get_token_approvals", "validate_opportunity", "assess_counterparty_risk"],
    tags=["risk", "security", "token", "honeypot", "web3", "decision"],
    examples=[
        "Should I buy this token? Give me the safety verdict before I swap.",
        "Is this ERC-20 a honeypot or does it have dangerous owner or mint rights?",
    ],
    input_schema=TokenSafetyVerdictInput,
    output_schema=TokenSafetyVerdictOutput,
    implementation=token_safety_verdict,
)
