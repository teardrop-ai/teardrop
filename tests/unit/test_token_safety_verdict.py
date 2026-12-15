# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.

"""Unit tests for tools/definitions/token_safety_verdict.py."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

import scripts.seed_bazaar_listings as seed
from tools.definitions.token_safety_verdict import (
    TOOL,
    TokenSafetyVerdictInput,
    TokenSafetyVerdictOutput,
    _fetch_goplus_security,
    _fetch_price_liveness,
    token_safety_verdict,
)

_TOKEN = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
_FETCHED_AT = "2026-12-12T00:00:00Z"
_GOPLUS_URL_HINT = "api.gopluslabs.io"
_COINGECKO_URL_HINT = "api.coingecko.com"


def _record(**overrides: str) -> dict[str, Any]:
    """A healthy GoPlus security record; overrides flip individual metrics."""
    record: dict[str, Any] = {
        "is_honeypot": "0",
        "buy_tax": "0.0",
        "sell_tax": "0.0",
        "is_mintable": "0",
        "owner_address": "0x0000000000000000000000000000000000000001",
        "owner_change_balance": "0",
        "hidden_owner": "0",
        "can_take_back_ownership": "0",
        "is_open_source": "1",
        "holders": [{"percent": "0.02"} for _ in range(5)],
    }
    record.update(overrides)
    return record


def _sec(record: dict[str, Any] | None = None, error: str | None = None) -> tuple[Any, str, str | None]:
    """GoPlus source result: healthy record by default, or the given record/error."""
    if error is not None:
        return None, _FETCHED_AT, error
    return (_record() if record is None else record), _FETCHED_AT, None


def _prc(price: float | None = 1.0, error: str | None = None) -> tuple[float | None, str, str | None]:
    """CoinGecko liveness source result: live price by default."""
    return price, _FETCHED_AT, error


def _stub_sources(
    monkeypatch,
    security: tuple[Any, str, str | None] | Exception = _sec(),
    price: tuple[float | None, str, str | None] | Exception = _prc(),
) -> None:
    """Stub both source fetchers; pass an Exception to simulate a per-source failure."""

    async def _call(result: Any) -> Any:
        if isinstance(result, Exception):
            raise result
        return result

    async def _security(chain_id: int, token_address: str) -> Any:
        return await _call(security)

    async def _price(chain_id: int, token_address: str) -> Any:
        return await _call(price)

    monkeypatch.setattr("tools.definitions.token_safety_verdict._fetch_goplus_security", _security)
    monkeypatch.setattr("tools.definitions.token_safety_verdict._fetch_price_liveness", _price)


class _FakeResponse:
    def __init__(self, status: int, payload: Any):
        self.status = status
        self._payload = payload

    async def json(self, content_type: Any = None) -> Any:
        return self._payload

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *exc_info: Any) -> bool:
        return False


class _FakeSession:
    def __init__(self, payload: Any, status: int = 200):
        self._payload = payload
        self._status = status
        self.urls: list[str] = []

    def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.urls.append(url)
        return _FakeResponse(self._status, self._payload)


class TestInputValidation:
    @pytest.mark.anyio
    async def test_invalid_address_rejected(self):
        with pytest.raises(ValidationError):
            await token_safety_verdict(token_address="not-an-address", chain_id=1)

    @pytest.mark.anyio
    async def test_invalid_chain_id_rejected(self):
        with pytest.raises(ValidationError):
            await token_safety_verdict(token_address=_TOKEN, chain_id=56)

    def test_tool_schema_is_gemini_compatible(self):
        from langchain_google_genai._function_utils import convert_to_genai_function_declarations

        schema = TokenSafetyVerdictInput.model_json_schema()
        declaration = convert_to_genai_function_declarations(
            [{"name": TOOL.name, "description": TOOL.description, "parameters": schema}]
        )[0]
        chain_id = declaration.function_declarations[0].parameters.properties["chain_id"]
        assert chain_id.enum is None

    @pytest.mark.parametrize("chain_id", [1, 8453, 10, 42161])
    @pytest.mark.anyio
    async def test_supported_chains_accepted(self, monkeypatch, chain_id):
        _stub_sources(monkeypatch)
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=chain_id)
        assert res["verdict"] == "buy"


class TestVerdictBoundaries:
    @pytest.mark.anyio
    async def test_verdict_buy_clean(self, monkeypatch):
        _stub_sources(monkeypatch)
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert res["verdict"] == "buy"
        assert res["risk_factors"] == []

    @pytest.mark.anyio
    async def test_verdict_avoid_honeypot(self, monkeypatch):
        _stub_sources(monkeypatch, security=_sec(_record(is_honeypot="1")))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert res["verdict"] == "avoid"
        assert any(f["severity"] == "high" and f["category"] == "honeypot" for f in res["risk_factors"])

    @pytest.mark.anyio
    async def test_verdict_avoid_unlimited_mint(self, monkeypatch):
        _stub_sources(monkeypatch, security=_sec(_record(is_mintable="1")))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert res["verdict"] == "avoid"
        assert any(f["severity"] == "high" and f["category"] == "mint_rights" for f in res["risk_factors"])

    @pytest.mark.anyio
    async def test_verdict_avoid_high_tax(self, monkeypatch):
        _stub_sources(monkeypatch, security=_sec(_record(sell_tax="0.5")))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert res["verdict"] == "avoid"
        assert any(f["severity"] == "high" and f["category"] == "tax" for f in res["risk_factors"])

    @pytest.mark.anyio
    async def test_verdict_avoid_owner_balance_control(self, monkeypatch):
        _stub_sources(monkeypatch, security=_sec(_record(owner_change_balance="1")))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert res["verdict"] == "avoid"
        assert any(f["severity"] == "high" and f["category"] == "owner_rights" for f in res["risk_factors"])

    @pytest.mark.anyio
    async def test_verdict_caution_holder_concentration(self, monkeypatch):
        concentrated = {"holders": [{"percent": "0.1"} for _ in range(5)]}  # top-10 sum = 0.5
        _stub_sources(monkeypatch, security=_sec(_record(**concentrated)))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert res["verdict"] == "caution"
        assert any(f["severity"] == "medium" and f["category"] == "concentration" for f in res["risk_factors"])

    @pytest.mark.anyio
    async def test_verdict_caution_unverified_source(self, monkeypatch):
        _stub_sources(monkeypatch, security=_sec(_record(is_open_source="0")))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert res["verdict"] == "caution"
        assert any(f["severity"] == "medium" and f["category"] == "source_verification" for f in res["risk_factors"])

    @pytest.mark.anyio
    async def test_insufficient_data_when_goplus_source_fails(self, monkeypatch):
        _stub_sources(monkeypatch, security=Exception("GoPlus down"))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert res["verdict"] == "insufficient_data"

    @pytest.mark.anyio
    async def test_insufficient_data_when_price_source_fails(self, monkeypatch):
        _stub_sources(monkeypatch, price=Exception("CoinGecko down"))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert res["verdict"] == "insufficient_data"

    @pytest.mark.anyio
    async def test_insufficient_data_when_no_security_record(self, monkeypatch):
        _stub_sources(monkeypatch, security=_sec(error="GoPlus returned no security record for this token"))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert res["verdict"] == "insufficient_data"

    @pytest.mark.anyio
    async def test_high_severity_beats_missing_source(self, monkeypatch):
        _stub_sources(monkeypatch, security=_sec(_record(is_honeypot="1")), price=Exception("CoinGecko down"))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert res["verdict"] == "avoid"


class TestNeverGuess:
    @pytest.mark.anyio
    async def test_missing_metrics_never_raise_buy(self, monkeypatch):
        record = _record()
        del record["buy_tax"], record["sell_tax"], record["holders"]
        _stub_sources(monkeypatch, security=_sec(record))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert res["verdict"] != "buy"
        assert res["verdict"] == "caution"
        assert any(f["category"] == "data_completeness" for f in res["risk_factors"])

    @pytest.mark.anyio
    async def test_missing_live_price_never_raise_buy(self, monkeypatch):
        _stub_sources(monkeypatch, price=_prc(None))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert res["verdict"] != "buy"
        assert res["verdict"] == "caution"
        assert any(f["category"] == "liveness" for f in res["risk_factors"])

    @pytest.mark.anyio
    async def test_undetermined_owner_mint_rights_never_raise_buy(self, monkeypatch):
        # GoPlus omits the owner/mint attributes when it cannot determine the model (as with
        # USDC's masterMinter proxy); undetermined rights must never produce a clean buy.
        record = _record()
        for key in ("is_mintable", "owner_address", "owner_change_balance", "hidden_owner", "can_take_back_ownership"):
            del record[key]
        _stub_sources(monkeypatch, security=_sec(record))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert res["verdict"] == "caution"
        details = " ".join(f["detail"] for f in res["risk_factors"])
        assert "owner/mint rights" in details


class TestOutputContract:
    @pytest.mark.anyio
    async def test_output_field_order(self, monkeypatch):
        _stub_sources(monkeypatch)
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        assert list(res.keys()) == ["verdict", "verdict_reason", "risk_factors", "source_summary", "provenance"]
        TokenSafetyVerdictOutput.model_validate(res)

    @pytest.mark.anyio
    async def test_verdict_reason_is_single_sentence(self, monkeypatch):
        scenarios = [
            (_sec(_record(is_honeypot="1")), _prc()),
            (_sec(_record(is_open_source="0")), _prc()),
            (_sec(), _prc()),
            (_sec(error="GoPlus down"), _prc()),
        ]
        for security, price in scenarios:
            _stub_sources(monkeypatch, security=security, price=price)
            res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
            reason = res["verdict_reason"]
            assert reason.endswith(".")
            assert ". " not in reason

    @pytest.mark.anyio
    async def test_source_summary_maps_metrics_to_sources(self, monkeypatch):
        _stub_sources(monkeypatch)
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        by_metric = {entry["metric"]: entry for entry in res["source_summary"]}
        assert by_metric["is_honeypot"]["source"] == "GoPlus Token Security API"
        assert by_metric["is_honeypot"]["fetched_at"] == _FETCHED_AT
        assert by_metric["live_market_price_usd"]["source"] == "CoinGecko simple token price"
        assert by_metric["live_market_price_usd"]["value"] == "1.0"

    @pytest.mark.anyio
    async def test_failed_source_is_visible_in_summary(self, monkeypatch):
        _stub_sources(monkeypatch, price=Exception("CoinGecko down"))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        failed = [e for e in res["source_summary"] if e["metric"] == "fetch"]
        assert len(failed) == 1
        assert failed[0]["source"] == "CoinGecko simple token price"
        assert failed[0]["value"].startswith("failed: ")

    @pytest.mark.anyio
    async def test_provenance_lists_successful_sources_only(self, monkeypatch):
        _stub_sources(monkeypatch, price=Exception("CoinGecko down"))
        res = await token_safety_verdict(token_address=_TOKEN, chain_id=1)
        urls = res["provenance"]["source_urls"]
        assert len(urls) == 1
        assert _GOPLUS_URL_HINT in urls[0]

    @pytest.mark.anyio
    async def test_tool_alternatives_and_examples(self):
        assert set(TOOL.alternatives) == {"get_token_approvals", "validate_opportunity", "assess_counterparty_risk"}
        assert len(TOOL.examples) == 2
        assert "20,000 atomic USDC" in TOOL.description
        assert "GoPlus" in TOOL.description
        assert "CoinGecko" in TOOL.description


class TestSourceFetches:
    @pytest.mark.anyio
    async def test_both_fetch_urls_pass_ssrf_validation(self, monkeypatch):
        validated: list[str] = []

        async def _validate(url: str) -> str | None:
            validated.append(url)
            return None

        monkeypatch.setattr("tools.definitions.token_safety_verdict.async_validate_url", _validate)
        goplus_session = _FakeSession({"code": 1, "message": "OK", "result": {_TOKEN.lower(): _record()}})
        price_session = _FakeSession({_TOKEN.lower(): {"usd": 1.0}})
        monkeypatch.setattr("tools.definitions.token_safety_verdict.get_goplus_session", AsyncMock(return_value=goplus_session))
        monkeypatch.setattr("tools.definitions.token_safety_verdict.get_coingecko_session", AsyncMock(return_value=price_session))

        security, _, security_err = await _fetch_goplus_security(1, _TOKEN)
        price, _, price_err = await _fetch_price_liveness(1, _TOKEN)

        assert security_err is None
        assert security is not None and security["is_honeypot"] == "0"
        assert price_err is None
        assert price == 1.0
        assert len(validated) == 2
        assert _GOPLUS_URL_HINT in validated[0]
        assert _COINGECKO_URL_HINT in validated[1]

    @pytest.mark.anyio
    async def test_ssrf_rejection_fails_the_source(self, monkeypatch):
        async def _validate(url: str) -> str | None:
            return "blocked: private address range"

        monkeypatch.setattr("tools.definitions.token_safety_verdict.async_validate_url", _validate)
        blocked_session = _FakeSession({})
        monkeypatch.setattr("tools.definitions.token_safety_verdict.get_goplus_session", AsyncMock(return_value=blocked_session))

        record, _, err = await _fetch_goplus_security(1, _TOKEN)
        assert record is None
        assert err is not None and "URL validation failed" in err
        assert blocked_session.urls == []


class TestSeedArguments:
    def test_seed_arguments_validate_against_schema(self):
        assert "token_safety_verdict" in seed.TOOL_ARGUMENTS
        TokenSafetyVerdictInput.model_validate(seed.TOOL_ARGUMENTS["token_safety_verdict"])
        assert seed.resolve_arguments("token_safety_verdict") == seed.TOOL_ARGUMENTS["token_safety_verdict"]
