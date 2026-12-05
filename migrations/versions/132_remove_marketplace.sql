-- Migration 132: remove the marketplace (paid MCP tool hosting + author revenue).
-- Domain: marketplace / billing
-- Invariant: platform-tool pricing survives as plain billing data — the
-- marketplace_platform_tools table is renamed to platform_tool_prices so
-- resolve_tool_cost keeps working; author config/earnings/withdrawals,
-- subscriptions, call stats, and reputation aggregates die with the feature.
-- pending_settlements loses the retry payout allocations that only fed
-- tool_author_earnings.

-- Child before parent: tool_author_earnings references tool_author_withdrawals.
DROP TABLE IF EXISTS tool_author_earnings;
DROP TABLE IF EXISTS tool_author_config;
DROP TABLE IF EXISTS tool_author_withdrawals;
DROP TABLE IF EXISTS org_marketplace_subscriptions;
DROP TABLE IF EXISTS marketplace_tool_call_stats;

ALTER TABLE pending_settlements
    DROP COLUMN IF EXISTS earnings_allocations;

ALTER TABLE marketplace_platform_tools
    RENAME TO platform_tool_prices;
