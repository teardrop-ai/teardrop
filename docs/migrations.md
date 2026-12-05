# Database Migrations Catalog

Teardrop automatically manages database schemas using SQL migration scripts. Only active SQL files and `.replaces` manifests belong in [migrations/versions/](../migrations/versions/). Historical source migrations are retained in [migrations/archive/](../migrations/archive/) for auditability and tests, but are not shipped in the production image.

The active baseline is `102_squashed_baseline.sql`, with `102_squashed_baseline.replaces` listing the 107 source migration stems it supersedes. On a fresh database, the runner executes the baseline and records the baseline plus every replaced stem. On an existing database with the complete historical set recorded, it records the baseline without replaying SQL. A partial historical set fails closed and must be completed before deployment.

To run migrations locally:
```powershell
python -m migrations.runner
```

## Historical Migration Catalog

| File | Contents |
|------|----------|
| `001_baseline.sql` | Core tables: `orgs`, `users`, `wallets`, `siwe_nonces`, `usage_events` |
| `002_billing.sql` | Adds billing fields to `usage_events`; creates `pricing_rules` |
| `003_pricing_seed.sql` | Seeds default usage-based pricing (tokens_in, tokens_out, tool_call rates) |
| `004_credits.sql` | Adds `org_credits` table for prepaid credit balances |
| `005_org_client_credentials.sql` | Per-org M2M client credentials (`org_client_credentials`) |
| `006_credit_ledger.sql` | Immutable debit/top-up audit trail (`org_credit_ledger`) |
| `007_stripe_webhook_events.sql` | Stripe webhook idempotency table (`stripe_webhook_events`) |
| `008_usdc_topup_events.sql` | USDC on-chain top-up events (`usdc_topup_events`) |
| `009_a2a_delegation.sql` | A2A delegation allowlist support for remote agents (`a2a_allowed_agents`) |
| `009_tool_pricing_overrides.sql` | Per-tool pricing overrides; seeds web_search, get_token_price, get_wallet_portfolio rates |
| `010_org_tools.sql` | Per-org custom webhook tools (`org_tools`) and audit events |
| `011_org_memories.sql` | Enables `pgvector`; creates `org_memories` table with HNSW index |
| `012_org_mcp_servers.sql` | Per-org MCP server connections (`org_mcp_servers`) and audit events |
| `013_mcp_marketplace.sql` | Marketplace visibility flags (`publish_as_mcp`, `marketplace_description`, `base_price_usdc`) on org tools |
| `013_settlement_retry.sql` | Settlement retry tracking columns for auto-sweep background worker |
| `014_org_spending_limits.sql` | Per-org spending caps and pause/resume controls (`org_spending_limits`) |
| `015_memory_ttl_dedup.sql` | Memory TTL expiry and near-duplicate deduplication support |
| `016_email_verification.sql` | Email verification tokens and `email_verified` flag on users |
| `017_org_invites.sql` | Org invite tokens and acceptance flow (`org_invites`) |
| `018_refresh_tokens.sql` | Persistent refresh tokens for 30-day sessions (`refresh_tokens`) |
| `019_org_llm_config.sql` | Per-org LLM provider/model/BYOK config (`org_llm_config`) |
| `020_usage_provider_model.sql` | Adds `provider` and `model` columns to `usage_events` for per-model billing |
| `021_model_pricing.sql` | Dynamic per-model pricing table (`model_pricing`) |
| `022_model_pricing_seed.sql` | Seeds default pricing for all models in the catalogue |
| `023_siwe_login_sessions.sql` | SIWE session persistence for nonce replay protection |
| `024_a2a_delegation_billing.sql` | A2A delegation billing: extends `a2a_allowed_agents` with cost caps; creates `a2a_delegation_events` audit table |
| `025_org_agent_wallets.sql` | CDP-backed agent wallets (`org_agent_wallets`) and audit events (`agent_wallet_events`) |
| `026_a2a_jwt_forward.sql` | JWT forwarding flag on A2A delegation rules |
| `026_normalize_revenue_share.sql` | Backfills and normalises revenue share in basis points |
| `027_marketplace_tool_pricing.sql` | Per-tool pricing overrides for marketplace authors |
| `028_marketplace_subscriptions.sql` | Org marketplace tool subscriptions (`marketplace_subscriptions`) |
| `029_marketplace_platform_tools.sql` | Platform built-in metered tool enablement in marketplace |
| `029_sweep_retry_columns.sql` | Auto-sweep retry tracking and backoff columns on withdrawal records |
| `030_siwe_nonce_address_binding.sql` | Binds SIWE nonces to the signing address to prevent cross-wallet replay |
| `031_activate_bench_tools.sql` | Activates benchmark tooling entries |
| `031_byok_platform_fee.sql` | BYOK flat platform fee column on `org_llm_config` |
| `032_refresh_token_successor.sql` | Refresh token successor chaining for atomic rotation |
| `033_get_token_approvals.sql` | Schema support for `get_token_approvals` tool |
| `034_get_defi_positions.sql` | Schema support for `get_defi_positions` tool |
| `035_get_liquidation_risk.sql` | Schema support for `get_liquidation_risk` tool |
| `036_get_dex_quote.sql` | Schema support for `get_dex_quote` tool |
| `037_fix_haiku_pricing.sql` | Corrects Claude Haiku 4.5 token pricing to $0.80/$4.00 per 1k |
| `038_org_llm_config_allow_openrouter.sql` | Expands provider CHECK constraint to allow `openrouter` in `org_llm_config` |
| `039_new_model_pricing_seed.sql` | Pricing for DeepSeek V3.2 (superseded), Gemini 3 Flash Preview, and Claude Sonnet 4.6 |
| `040_marketplace_catalog_indexes.sql` | Compiles composite and pricing indexing for marketplace search/filters |
| `040_v4_flash_pricing.sql` | Replaces DeepSeek V3.2 pricing with V4 Flash (same Teardrop rates, lower provider cost) |
| `041_byok_tier_pricing.sql` | BYOK tier pricing: adds `is_byok BOOLEAN` to `pricing_rules`; seeds 5 provider-level BYOK rows at 50 atomic USDC/1k tokens |
| `042_org_tool_schema_hash.sql` | Org tool schema_hash + last_schema_changed_at tracking for change detection |
| `043_marketplace_subscription_schema_hash.sql` | Adds `subscribed_schema_hash TEXT` to `org_marketplace_subscriptions` |
| `044_gemini_3_flash_pricing_fix.sql` | Corrects `google-gemini-3-flash-preview-v1` from 125in/500out → 625in/3750out |
| `045_get_token_price_historical_seed.sql` | Seeds `get_token_price_historical` into marketplace_platform_tools at 4,000 atomic USDC ($0.004) |
| `046_web3_marketplace_seed.sql` | Marketplace seeding for web3 tools: `get_eth_balance`, `get_erc20_balance`, `get_block`, `get_transaction` |
| `047_get_protocol_tvl_seed.sql` | Seeds `get_protocol_tvl` into marketplace_platform_tools at 3,000 atomic USDC ($0.003) |
| `048_get_yield_rates_seed.sql` | Seeds `get_yield_rates` into marketplace_platform_tools at 4,000 atomic USDC ($0.004) |
| `049_org_tool_output_schema_validation.sql` | Org tool output schema validation support |
| `050_billable_tool_calls_accounting.sql` | Adds `billable_tool_calls`, `billable_tool_names`, `failed_tool_calls`, `failed_tool_names` to `usage_events` |
| `051_gpt54_mini_pricing_seed.sql` | Seeds `openai-gpt54-mini-v1`: 938in/5625out per 1k tokens, run_price=10000 atomic USDC |
| `052_get_lending_rates_marketplace_seed.sql` | `get_lending_rates` added to marketplace platform tools ($0.003) |
| `053_zero_cost_tool_overrides.sql` | Zero-cost `tool_pricing_overrides` for `calculate`, `get_datetime`, `count_text_stats` |
| `054_usage_events_cache_tokens.sql` | Adds `cache_read_tokens`, `cache_creation_tokens` to `usage_events` for telemetry |
| `055_org_tool_get_only_constraint.sql` | Enforces GET-only active org webhook tools (`chk_active_tool_get_only` constraint) |
| `056_web_search_price_alignment.sql` | Aligns `web_search` marketplace price to 15,000 atomic USDC ($0.015) |
| `057_credit_ledger_debit_index.sql` | Partial index `idx_credit_ledger_debit_time` on `org_credit_ledger(org_id, created_at DESC) WHERE operation='debit'` |
| `058_marketplace_dashboard_catalog.sql` | Public marketplace dashboard metadata: tool categories, aggregate call stats, catalog indexes, and platform category seeds |
| `059_x402_payment_nonces.sql` | x402 payment-header replay guard table (`x402_payment_nonces`) |
| `060_org_tools_partial_unique_name.sql` | Swaps table-level UNIQUE tool name constraint for partial index on active tools only |
| `061_marketplace_catalog_search.sql` | Trigram indexes for marketplace catalog free-text search (trgm across tool/author metadata) |
| `062_a2a_inbound_events.sql` | Inbound A2A audit ledger table (`a2a_inbound_events`) for caller identity and billing outcomes |
| `063_org_tools_mcp_backed.sql` | Extends `org_tools` to support MCP-backed tool references alongside webhooks |
| `064_scheduled_runs.sql` | Schedules and execution logs for recurring prompt runs (`scheduled_runs` & `scheduled_run_results`) |
| `065_event_triggers.sql` | Event-triggered reactive prompt runs via webhook dispatches (adds `trigger_token` & `secret_hash`) |
| `066_tool_call_events.sql` | Telemetry event logs (`tool_call_events`) for ML parameters and reputation tracking/user ratings (`run_feedback`) |
| `067_run_decisions.sql` | Per-run decision ledger with task, tool, and outcome labels for routing telemetry |
| `068_org_tool_exclusions.sql` | Persisted org-scoped tool exclusions |
| `069_onboarding_credit_grants.sql` | Idempotent verified-email onboarding-credit grants and retry outbox |
| `070_a2a_delegation_task_type.sql` | Bounded task type on immutable A2A delegation audit events |
| `071_mcp_client_schema_hash.sql` | External MCP inventory hash tracking for schema-drift detection |
| `072_reserve_platform_org_slug.sql` | Reserves the `platform` organization slug for built-in marketplace tools |
| `073_data_foundations.sql` | Run-source attribution, versioned ML telemetry, first-touch acquisition attribution, and retention support for disposable operational records |
| `074_usage_events_runner_version.sql` | Deployment version provenance for canonical agent-run records |
| `075_marketplace_reputation_v2.sql` | Recency-aware marketplace reputation diagnostics |
| `076_telemetry_run_starts.sql` | Source-split run-start denominator for telemetry completeness reporting |
| `077_telemetry_run_starts_retention.sql` | Ordered index for bounded telemetry run-start retention |
| `081_reputation_public_metrics.sql` | Public success-rate, average-latency, and privacy-thresholded caller-count reputation metrics |
| `082_deepseek_v4_flash_0731_openrouter_us_pricing.sql` | Seeds DeepSeek V4 Flash 0731 OpenRouter pricing |
| `083_defi_landscape_tools.sql` | Adds `get_chain_metrics` and `get_dex_volume` to the marketplace platform catalog at $0.003 each |
| `084_telemetry_source_propagation.sql` | Propagates canonical run source into tool-call and decision ML telemetry; backfills matched legacy rows |
| `085_agent_commerce_discoverability.sql` | Adds commerce-facing `marketplace_description` and search `tags` to platform tools, and `tags` to org tools; seeds flagship descriptions/tags |
| `086_event_trigger_a2a_control_plane.sql` | Adds org/trigger/run result lookup indexing and insert-only event-trigger audit events for A2A task polling and lifecycle governance |
| `087_event_trigger_control_plane_hardening.sql` | Adds multi-instance event-dispatch leases, global/per-org admission, heartbeat ownership, and abandoned-run recovery |
| `088_withdrawal_in_flight.sql` | Links claimed earnings to withdrawals and adds the manual-reconciliation `in_flight` state |
| `091_labeling_pipeline.sql` | Generalized prediction labeling definitions, schedule bindings, bounded targets, observations, append-only results, and zero-cost `record_predictions` capture |
| `092_scheduled_callback_format.sql` | Adds opt-in plain-text callback delivery while retaining JSON as the default |
| `093_a2a_delegation_refund_outbox.sql` | Durable, idempotent A2A delegation refund/cancel state for credit-funded calls |
| `094_a2a_inbound_tasks.sql` | Transient asynchronous inbound A2A task projections, ownership indexes, and bounded terminal retention |
| `095_a2a_inbound_task_leases.sql` | Adds process leases and explicit settlement amounts to inbound A2A task and audit projections |
| `096_a2a_delegation_delivery_state.sql` | Adds a mutable delivery projection so ambiguous x402 retries wait for explicit reconciliation before refund |
| `097_machine_org_provisioning.sql` | Machine-org provenance, runtime-applied hard credit caps for new provisioning, idempotent external topup references, and append-only provisioning/settlement audit events; does not rewrite existing credit limits |
| `098_credit_ledger_principal.sql` | Optional authenticated-principal attribution on immutable credit-ledger entries |
| `099_org_principal_spend_limits.sql` | Sparse, org-scoped 24-hour spend limits and pause controls for authenticated principals |
| `100_pending_settlement_principal.sql` | Preserves principal attribution across asynchronous credit-settlement retries |
| `101_a2a_agent_registry.sql` | Opt-in organization A2A endpoint registry, normalized failure-origin telemetry, and agent-directory lookup index |
| `103_a2a_refund_ledger_link.sql` | Links new credit-funded A2A refund outbox rows to immutable debit/reversal ledger entries and seeds zero-cost planner agent discovery; existing unlinked rows retain balance-only refund behavior |
| `104_counterparty_risk_platform_tool.sql` | Registers `assess_counterparty_risk` composite platform tool at $0.035 USDC |
| `105_opportunity_validation_platform_tool.sql` | Registers `validate_opportunity` composite platform tool at $0.015 USDC |
| `106_x_broadcast_sink.sql` | Adds X (Twitter) broadcast sink to `scheduled_runs` and durable `x_broadcasts` audit ledger |
| `107_mcp_call_events.sql` | Adds immutable MCP settlement outcome events for machine-volume conversion and retention metrics |
| `110_vor_commitments.sql` | Source-agnostic `commitment_batches`, signed/committed prediction columns, and triggers that make committed rows append-only and confirmed batches immutable |
| `111_vor_scorecards.sql` | Makes labeling definitions immutable except `active`, guards committed targets/results/evidence against mutation, and pre-registers the public `oracle_deviation@1` task (Chainlink ETH/USD vs Uniswap v3 TWAP on Base) |
| `112_org_tool_price_default_null.sql` | Makes `org_tools.base_price_usdc` tri-state (`NULL` = platform default, `0` = free, `> 0` = author price); backfills legacy `0` to `NULL` once, so re-runs keep explicit `0` |
| `113_a2a_self_serve_allowlist.sql` | Adds `a2a_allowed_agents.source` (`admin` / `self_serve`) with a constraint forcing self-serve rows to x402, no JWT forwarding, and a positive cap; adds the append-only `a2a_allowed_agent_events` log |
| `114_a2a_treasury_outflow_index.sql` | Partial index on `a2a_delegation_refund_outbox.delivery_started_at` for the rolling 24h treasury outflow cap |
| `115_billing_charges.sql` | Unified `billing_charges` ledger (one row per billed agent run or MCP call, unique on `source` + `invocation_id`); a trigger keeps rows append-only except `failed → settled` (credit retry) and `settled → reverted` (on-chain receipt check); adds `pending_settlements.charge_id`. Dual-write only; revenue reads are unchanged |
| `116_platform_tool_price_floor.sql` | Raises every paid `marketplace_platform_tools` price and `tool_pricing_overrides` cost below 5,000 atomic USDC ($0.005) to that floor; free (`0`) rows are untouched and re-runs are no-ops |
| `117_market_resolution_platform_tool.sql` | Registers `assess_market_resolution` composite platform tool at $0.025 USDC (Polymarket resolution-risk verdict) |
| `118_org_credential_scopes.sql` | Adds `scope` (`read`/`publish`/`withdraw`, CHECK-constrained, default `publish`) and `disabled_at` to `org_client_credentials`; partial index over active rows. Existing credentials keep publish capability (backfill by default), so live machine publishing behavior is unchanged |
| `119_mpp_billing_method.sql` | Widens the `billing_method` CHECK on `mcp_call_events` and `billing_charges` to allow `mpp` (MPP charges recorded `settled` with the payer's tx hash). Additive; no rows rewritten |
| `126_credit_outstanding_obligations_index.sql` | Partial index on `pending_settlements (org_id, created_at)` for unpaid credit rows (`pending`/`retrying`/`exhausted`) so credit admission can subtract outstanding obligations from the balance. Additive; no rows rewritten |
| `127_pending_settlement_earnings_allocations.sql` | Adds `pending_settlements.earnings_allocations` (JSONB array, default `[]`) holding marketplace author earnings (`author_org_id`, `caller_org_id`, `tool_name`, atomic `total_cost_usdc`) for failed credit charges; a successful retry inserts the `tool_author_earnings` rows in the same transaction as the debit. Additive; no rows rewritten |
| `128_eval_telemetry_source.sql` | Widens the `source` CHECK on `usage_events`, `telemetry_run_starts`, `tool_call_events` and `run_decisions` to allow `eval` (benchmark-org runs). `billing_charges` is unchanged. Additive; deploy before code that sets `EVAL_ORG_IDS`, since telemetry writes swallow CHECK violations |
| `129_event_trigger_chains.sql` | Adds optional `scheduled_runs.next_trigger_id` and dispatch-only `chain_id` / `hop_index` lineage; backfills legacy roots, enforces nonnegative hops, root identity, and unique chain/hop pairs, and permits `chain_dispatch_skipped` audit events. The hop policy cap is controlled by `EVENT_CHAIN_MAX_HOPS`, not the database |
| `130_simulate_transaction_platform_tool.sql` | Registers `simulate_transaction` platform tool at $0.01 USDC (10,000 atomic) so marketplace-enabled pricing does not treat it as a free org tool. Idempotent insert |
| `131_remove_x_broadcast.sql` | Removes the X (Twitter) broadcast feature: drops the `x_broadcasts` audit ledger, restores `scheduled_runs.callback_format` to `('json', 'text')`, and rewrites legacy `'x'` rows to inert `'json'` rows (their `callback_url` was already NULL) |
