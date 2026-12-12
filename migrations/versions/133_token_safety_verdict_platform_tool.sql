-- Migration 133: register token_safety_verdict platform tool
-- Domain: billing / tools / risk
-- Invariant: atomic USDC values are BIGINT (20000 atomic = $0.02 USDC); idempotent insert.
-- Without this row, resolve_tool_cost falls back to the global default tool cost.

INSERT INTO platform_tool_prices (
    tool_name,
    display_name,
    base_price_usdc,
    description,
    category,
    tags,
    marketplace_description
)
VALUES (
    'token_safety_verdict',
    'Token Safety Verdict',
    20000,
    'Buy/caution/avoid/insufficient_data token safety verdict from GoPlus token security and CoinGecko liveness',
    'defi',
    ARRAY['risk', 'security', 'token', 'honeypot', 'decision'],
    'Decides whether an ERC-20 is buy, caution, avoid, or insufficient_data from honeypot flags, buy/sell tax, owner and mint rights, holder concentration, and a live-price liveness check'
)
ON CONFLICT (tool_name) DO NOTHING;