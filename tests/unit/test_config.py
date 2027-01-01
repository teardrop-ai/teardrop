# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.

"""Unit tests for config.py — settings loading and derived properties."""

from __future__ import annotations

import pytest

import teardrop.config as config
from teardrop.config import Settings


def test_default_env_is_development(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)
    config.get_settings.cache_clear()
    s = Settings()
    assert s.app_env == "development"


def test_onboarding_credit_is_disabled_by_default():
    s = Settings()
    assert s.onboarding_credit_enabled is False
    assert s.onboarding_credit_usdc == 500_000


def test_grant_chain_scope_classifies_authority_and_execution():
    s = Settings()
    assert s.authority_chain_id == 1
    assert s.execution_chain_id == 8453
    assert s.grant_chain_scope(1) == "authority"
    assert s.grant_chain_scope(8453) == "execution"
    assert s.grant_chain_scope(84532) == "execution"
    with pytest.raises(ValueError, match="no configured USDC contract"):
        s.grant_chain_scope(999)


def test_authority_and_execution_chains_must_be_distinct_and_usdc_backed():
    with pytest.raises(ValueError, match="must differ"):
        Settings(authority_chain_id=8453)
    with pytest.raises(ValueError, match="configured Circle USDC"):
        Settings(execution_chain_id=999)


def test_onboarding_credit_amount_is_bounded():
    with pytest.raises(ValueError):
        Settings(onboarding_credit_usdc=0)
    with pytest.raises(ValueError):
        Settings(onboarding_credit_usdc=10_000_001)
    config.get_settings.cache_clear()


def test_scheduled_run_timeout_must_exceed_per_turn_budgets():
    s = Settings()
    minimum_timeout = s.agent_llm_timeout_seconds + s.agent_tool_executor_timeout_seconds + 60
    assert s.scheduled_runs_execution_timeout_seconds >= minimum_timeout
    with pytest.raises(ValueError, match="scheduled_runs_execution_timeout_seconds must be at least"):
        Settings(
            scheduled_runs_execution_timeout_seconds=359,
            agent_llm_timeout_seconds=180,
            agent_tool_executor_timeout_seconds=120,
        )
    config.get_settings.cache_clear()


@pytest.mark.parametrize("max_hops", [-1, 32_768])
def test_event_chain_max_hops_rejects_invalid_storage_bounds(max_hops):
    with pytest.raises(ValueError, match="event_chain_max_hops"):
        Settings(event_chain_max_hops=max_hops)


def test_mpp_rejects_unsafe_configuration():
    treasury = "0x" + "aa" * 20
    base = dict(mpp_enabled=True, x402_pay_to_address=treasury, mpp_currency="0x" + "cd" * 20)
    # A shared treasury lets x402/top-up settlements be re-presented as MPP hash credentials.
    with pytest.raises(ValueError, match="dedicated address"):
        Settings(**base, mpp_recipient=treasury.upper().replace("0X", "0x"))
    with pytest.raises(ValueError, match="at least 32"):
        Settings(**base, mpp_recipient="0x" + "bb" * 20, mpp_secret_key="short")
    with pytest.raises(ValueError, match="20-byte EVM address"):
        Settings(mpp_recipient="0xnope")
    with pytest.raises(ValueError, match="between 30 and 3600"):
        Settings(mpp_challenge_ttl_seconds=86_400)
    Settings(**base, mpp_recipient="0x" + "bb" * 20, mpp_secret_key="k" * 32)
    config.get_settings.cache_clear()


def test_pg_dsn_strips_asyncpg_prefix(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://user:pass@host/db")
    s = Settings()
    assert s.pg_dsn == "postgresql://user:pass@host/db"


def test_pg_dsn_passthrough_plain(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@host/db")
    s = Settings()
    assert s.pg_dsn == "postgresql://user:pass@host/db"


def test_effective_siwe_domain_uses_siwe_domain(monkeypatch):
    monkeypatch.setenv("SIWE_DOMAIN", "example.com")
    monkeypatch.setenv("APP_HOST", "0.0.0.0")
    s = Settings()
    assert s.effective_siwe_domain == "example.com"


def test_effective_siwe_domain_falls_back_to_app_host(monkeypatch):
    monkeypatch.setenv("SIWE_DOMAIN", "")
    monkeypatch.setenv("APP_HOST", "myapp.example.com")
    s = Settings()
    assert s.effective_siwe_domain == "myapp.example.com"


def test_cors_origins_wildcard():
    s = Settings(cors_origins="*")
    assert s.cors_origins_list == ["*"]


def test_cors_origins_list_parsing():
    s = Settings(cors_origins="https://a.com, https://b.com")
    assert s.cors_origins_list == ["https://a.com", "https://b.com"]


def test_get_settings_is_cached():
    config.get_settings.cache_clear()
    s1 = config.get_settings()
    s2 = config.get_settings()
    assert s1 is s2
    config.get_settings.cache_clear()


def test_jwt_algorithm_defaults_to_rs256():
    s = Settings()
    assert s.jwt_algorithm == "RS256"


def test_jwt_algorithm_rejects_insecure_value(monkeypatch):
    from pydantic import ValidationError

    monkeypatch.setenv("JWT_ALGORITHM", "HS256")
    with pytest.raises(ValidationError):
        Settings()


def test_agent_max_tool_iterations_default():
    s = Settings()
    assert s.agent_max_tool_iterations == 4


def test_a2a_delegation_concurrency_default_and_bounds():
    s = Settings()
    assert s.a2a_delegation_max_concurrent_per_run == 2

    with pytest.raises(ValueError):
        Settings(a2a_delegation_max_concurrent_per_run=0)
    with pytest.raises(ValueError):
        Settings(a2a_delegation_max_concurrent_per_run=65)


def test_event_trigger_cluster_control_defaults_and_bounds():
    settings = Settings()
    assert settings.event_triggers_max_concurrency == 8
    assert settings.event_triggers_max_concurrency_per_org == 4
    assert settings.event_triggers_recovery_interval_seconds == 30
    assert settings.event_triggers_recovery_batch_size == 100

    with pytest.raises(ValueError):
        Settings(event_triggers_max_concurrency_per_org=0)
    with pytest.raises(ValueError):
        Settings(event_triggers_recovery_interval_seconds=4)
    with pytest.raises(ValueError):
        Settings(event_triggers_recovery_batch_size=1001)


def test_recovery_intervals_allow_hourly_bounds():
    assert Settings(a2a_inbound_task_recovery_interval_seconds=900).a2a_inbound_task_recovery_interval_seconds == 900
    assert Settings(event_triggers_recovery_interval_seconds=900).event_triggers_recovery_interval_seconds == 900
    with pytest.raises(ValueError):
        Settings(a2a_inbound_task_recovery_interval_seconds=3601)
    with pytest.raises(ValueError):
        Settings(event_triggers_recovery_interval_seconds=3601)


def test_agent_max_tool_iterations_env_override(monkeypatch):
    monkeypatch.setenv("AGENT_MAX_TOOL_ITERATIONS", "5")
    s = Settings()
    assert s.agent_max_tool_iterations == 5


def test_retention_defaults_and_bounds():
    settings = Settings()
    assert settings.retention_sweep_enabled is True
    assert settings.retention_sweep_interval_seconds == 3600
    assert settings.retention_sweep_batch_size == 500
    assert settings.checkpoint_ttl_days == 45
    assert settings.scheduled_run_results_ttl_days == 30
    assert settings.org_tool_execution_events_ttl_days == 90
    assert settings.telemetry_run_starts_ttl_days == 120

    with pytest.raises(ValueError):
        Settings(retention_sweep_interval_seconds=0)
    with pytest.raises(ValueError):
        Settings(retention_sweep_batch_size=5001)
    with pytest.raises(ValueError):
        Settings(checkpoint_ttl_days=-1)
    with pytest.raises(ValueError):
        Settings(telemetry_run_starts_ttl_days=-1)


def test_agent_tool_max_calls_per_run_default():
    s = Settings()
    assert s.agent_tool_max_calls_per_run == {"get_yield_rates": 2, "resolve_ens": 1, "get_protocol_tvl": 3}


def test_agent_tool_max_calls_per_run_env_override(monkeypatch):
    monkeypatch.setenv("AGENT_TOOL_MAX_CALLS_PER_RUN", '{"get_yield_rates":2}')
    s = Settings()
    assert s.agent_tool_max_calls_per_run == {"get_yield_rates": 2}


def test_agent_synthesis_max_tokens_default():
    s = Settings()
    assert s.agent_synthesis_max_tokens == 12288


def test_agent_planner_overrides_default_empty():
    s = Settings()
    assert s.agent_planner_provider == "google"
    assert s.agent_planner_model == "gemini-3.8-flash"


def test_agent_planner_overrides_env(monkeypatch):
    monkeypatch.setenv("AGENT_PLANNER_PROVIDER", "google")
    monkeypatch.setenv("AGENT_PLANNER_MODEL", "gemini-3.8-flash")
    s = Settings()
    assert s.agent_planner_provider == "google"
    assert s.agent_planner_model == "gemini-3.8-flash"


def test_agent_llm_timeout_default():
    s = Settings()
    assert s.agent_llm_timeout_seconds == 180


def test_test_settings_fixture_uses_test_env(test_settings):
    assert test_settings.app_env == "test"


def test_jwt_key_paths_readable(test_settings):
    # cached_property reads the actual files — should not raise
    priv = test_settings.jwt_private_key
    pub = test_settings.jwt_public_key
    assert "BEGIN PRIVATE KEY" in priv
    assert "BEGIN PUBLIC KEY" in pub


def test_x402_upto_max_amount_atomic_default():
    s = Settings(x402_upto_max_amount="$0.50")
    assert s.x402_upto_max_amount_atomic == 500_000


def test_x402_upto_max_amount_atomic_one_dollar():
    s = Settings(x402_upto_max_amount="$1.00")
    assert s.x402_upto_max_amount_atomic == 1_000_000


def test_x402_upto_max_amount_atomic_one_cent():
    s = Settings(x402_upto_max_amount="$0.01")
    assert s.x402_upto_max_amount_atomic == 10_000


def test_x402_upto_max_amount_atomic_no_dollar_sign():
    s = Settings(x402_upto_max_amount="0.25")
    assert s.x402_upto_max_amount_atomic == 250_000


def test_x402_upto_max_amount_atomic_unparseable_returns_zero():
    s = Settings(x402_upto_max_amount="invalid")
    assert s.x402_upto_max_amount_atomic == 0


def test_x402_failover_lists_fall_back_to_singular_settings():
    settings = Settings(x402_facilitator_url="https://facilitator.example", x402_pay_to_address="0x" + "a" * 40)

    assert settings.effective_x402_facilitator_urls == ["https://facilitator.example"]
    assert settings.effective_x402_treasury_addresses == ["0x" + "a" * 40]


def test_x402_failover_lists_override_singular_settings():
    settings = Settings(
        x402_facilitator_urls=["https://one.example", "https://two.example"],
        x402_treasury_addresses=["0x" + "a" * 40, "0x" + "b" * 40],
    )

    assert settings.effective_x402_facilitator_urls == ["https://one.example", "https://two.example"]
    assert settings.effective_x402_treasury_addresses == ["0x" + "a" * 40, "0x" + "b" * 40]


@pytest.mark.parametrize(
    "urls",
    [
        ["http://facilitator.example"],
        ["https://user:secret@facilitator.example"],
        ["https://facilitator.example", "https://facilitator.example"],
    ],
)
def test_x402_facilitator_lists_reject_unsafe_or_duplicate_urls(urls):
    with pytest.raises(ValueError, match="x402_facilitator_urls"):
        Settings(x402_facilitator_urls=urls)


@pytest.mark.parametrize(
    "addresses",
    [["not-an-address"], ["0x" + "a" * 40, "0x" + "A" * 40]],
)
def test_x402_treasury_lists_reject_invalid_or_duplicate_addresses(addresses):
    with pytest.raises(ValueError, match="x402_treasury_addresses"):
        Settings(x402_treasury_addresses=addresses)


def test_pg_pool_size_defaults():
    s = Settings()
    assert s.pg_pool_open_timeout_seconds == 60.0
    assert s.pg_pool_min_size == 2
    assert s.pg_pool_max_size == 6


def test_pg_pool_size_env_overrides(monkeypatch):
    monkeypatch.setenv("PG_POOL_OPEN_TIMEOUT_SECONDS", "75")
    monkeypatch.setenv("PG_POOL_MIN_SIZE", "3")
    monkeypatch.setenv("PG_POOL_MAX_SIZE", "9")
    s = Settings()
    assert s.pg_pool_open_timeout_seconds == 75.0
    assert s.pg_pool_min_size == 3
    assert s.pg_pool_max_size == 9


def test_pg_pool_size_invalid_bounds():
    with pytest.raises(ValueError, match="pg_pool_max_size"):
        Settings(pg_pool_min_size=8, pg_pool_max_size=4)


def test_pg_pool_open_timeout_must_be_positive():
    with pytest.raises(ValueError, match="greater than 0"):
        Settings(pg_pool_open_timeout_seconds=0)


def test_default_model_pool_excludes_retired_opus_alias():
    """The default pool must not advertise the Opus alias without explicit pricing."""
    s = Settings()
    assert all(entry.get("model") != "~anthropic/claude-opus-latest" for entry in s.default_model_pool)
