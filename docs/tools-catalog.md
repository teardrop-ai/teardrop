# Platform Tools Catalog

Teardrop exposes built-in, metered tools. Callers can invoke them:
- Via the **MCP gateway** at `GET /tools/mcp` (direct tool invocation, billed per call).
- As **tools called during agent runs** (via `POST /agent/run` when the agent decides to use them; billed in the run's usage cost).

Pricing is fixed per call in atomic USDC (1,000,000 = $1.00). Paid platform
tools have a $0.005 (5,000 atomic) floor so a per-settlement x402 facilitator
fee stays a small share of each call; free tools stay at $0.000.

| Tool | Price/call |
|------|------------|
| `get_wallet_portfolio` | $0.005 (5,000 atomic) |
| `get_wallet_positions` | $0.020 (20,000 atomic) |
| `get_wallet_approvals` | $0.005 (5,000 atomic) |
| `get_wallet_history` | $0.006 (6,000 atomic) |
| `web_search` | $0.015 (15,000 atomic) |
| `get_token_price` | $0.005 (5,000 atomic) |
| `get_token_price_historical` | $0.005 (5,000 atomic) |
| `get_protocol_tvl` | $0.005 (5,000 atomic) |
| `get_chain_metrics` | $0.005 (5,000 atomic) |
| `get_dex_volume` | $0.005 (5,000 atomic) |
| `get_yield_rates` | $0.005 (5,000 atomic) |
| `get_lending_rates` | $0.005 (5,000 atomic) |
| `http_fetch` | $0.005 (5,000 atomic) |
| `convert_currency` | $0.005 (5,000 atomic) |
| `get_eth_balance` | $0.005 (5,000 atomic) |
| `get_erc20_balance` | $0.005 (5,000 atomic) |
| `get_block` | $0.005 (5,000 atomic) |
| `get_transaction` | $0.005 (5,000 atomic) |
| `get_token_approvals` | $0.005 (5,000 atomic) |
| `get_defi_positions` | $0.013 (13,000 atomic) |
| `get_liquidation_risk` | $0.010 (10,000 atomic) |
| `get_dex_quote` | $0.005 (5,000 atomic) |
| `get_gas_price` | $0.005 (5,000 atomic) |
| `resolve_ens` | $0.005 (5,000 atomic) |
| `discover_agents` | $0.000 (0 atomic) |
| `delegate_to_agent` | $0.001 (1,000 atomic) |
| `assess_counterparty_risk` | $0.035 (35,000 atomic) |
| `validate_opportunity` | $0.015 (15,000 atomic) |
| `assess_market_resolution` | $0.025 (25,000 atomic) |
| `simulate_transaction` | $0.010 (10,000 atomic) |
| `token_safety_verdict` | $0.020 (20,000 atomic) |

`delegate_to_agent` is deliberately not seeded into marketplace platform
pricing (its dedicated `a2a_delegation` billing path would double-bill the
delegation; see the baseline seed comments), so the table lists the
x402-advertised per-call amount — exempt from the $0.005 seeded-tool floor.
The remote delegation cost itself is charged separately through that path.

## Agent Discovery

Public discovery surfaces — `/llms.txt`, `/.well-known/x402`, the MCP server
card, and live MCP `tools/list` — advertise only tools with
`catalog_visible=True` on their `ToolDefinition`; commodity primitives set the
flag to `False` and stay fully callable via `tools/call` and agent runs. The
authenticated inventory at `GET /agent/tools` stays complete.

Public A2A skills/tools and the MCP server card expose each built-in tool's
description, tags, version, input schema, and output schema. Live MCP
`tools/list` responses include `use_when`, `limitations`, and `alternatives`
guidance rendered into each tool description.
Programmatic MCP clients receive structured pricing in each tool's `_meta`
under the namespaced key `teardrop/price` (`{"cost_usdc": <atomic USDC>, "unit": "call"}`).
The MCP server card is projected from the same capability snapshot
(`tools/capabilities.py`), so its platform-tool `_meta` matches `tools/list`.
`/tools/mcp` is the x402 endpoint for platform tools; the former `POST /mcp/v1`
gateway was removed.
Every registered tool defines `use_when`, `limitations`, and `alternatives`
guidance to help agents choose the right capability and avoid redundant calls;
this contract is enforced by `tests/unit/test_tool_definition_standard.py`.
The guidance is published on the MCP server card, on live MCP `tools/list`
descriptions, and — for tools with `show_on_agent_card=True` — on the A2A
skills/tools sections. LangChain tool binding carries `description` only, so each
description stays self-sufficient. Tool text is written for agent consumers —
no env-var setup instructions or human-workflow assumptions; configuration
guidance lives in [configuration.md](configuration.md).

The zero-cost `discover_agents` tool searches registered agent names, organization
slugs, and active published tool names without fetching remote cards. Results are
bounded and include up to 20 published tool names per agent; allowlisting and
delegation budget checks remain separate.

In-process utility tools `calculate`, `get_datetime`, and `count_text_stats` have zero marginal cost and are billed at $0.000 per call.

`get_yield_rates` supports an optional `stable_only` filter for consistency-focused stablecoin discovery and returns both `apy_mean_7d` and `apy_mean_30d` so clients can avoid short-window APY spikes. Use `max_apy` (e.g. `30`) to exclude leveraged/boosted pools so genuine stablecoin yields surface; combine with `stable_only=true` and rank by `apy_mean_30d` for durable, risk-averse screening.

`get_wallet_portfolio` tracks the major assets used by the Ethereum and Base lending/staking adapters, including `wstETH`, `cbETH`, `rETH`, `weETH`, and `cbBTC` where deployed. The same tracked-asset registry supplies the default token set for `get_token_approvals`; untracked assets remain explicitly excluded from both default scans.

`get_wallet_positions` uses DeBank Cloud for broad, all-chain protocol positions and optional net worth. Its data is third-party portfolio analytics and may be stale, including occasional long refresh delays; use raw-RPC tools for liquidation, swap quotes, and transaction-critical checks. Set `include_net_worth=false` when only protocol positions are needed. Set `include_token_lists=false` when only protocol balances, debt, and the derived `total_asset_usd`, `total_debt_usd`, and `total_net_usd` aggregates are needed; this omits nested protocol position token lists without adding a provider request. Set `include_token_balances=true` when complete cross-chain wallet token discovery is required; this adds one DeBank provider request and returns `token_balances`.

`get_wallet_approvals` uses DeBank's token authorization discovery for one requested chain at a time. It returns spender exposure, protocol attribution, and hacked/abandoned flags, but is not block-accurate and does not inspect NFT approvals or off-chain Permit2 sub-permits. Use `get_token_approvals` for the free, block-accurate Ethereum/Base scan of curated tokens and spenders; call `get_wallet_approvals` once per chain when broad discovery is more important than cost.

`get_wallet_history` returns one page (maximum 20 entries) of DeBank's decoded cross-chain wallet activity, including protocol, token, exchange, and gas metadata. Use `next_cursor` as the next `start_time` to page backward. It is activity data, not a complete ledger, PnL, or cost-basis engine.

DeFiLlama analytics tools `get_yield_rates`, `get_protocol_tvl`, and `get_chain_metrics` include an optional machine-readable `provenance` object. It reports the provider, source URL(s), response retrieval time, source fetch time, cache hit status, source age, and cache TTL. Cached responses preserve the original source timestamp and receive a new retrieval timestamp; failed upstream fetches leave `source_fetched_at` null.

---

## Tool Definitions

All system tool implementations are under [tools/definitions/](tools/definitions/). The following 35 caller-facing tools are currently registered in the catalog:

| Tool | Description |
|------|-------------|
| `calculate` | Evaluates arithmetic expressions safely (no `eval`). Supports `+`, `-`, `*`, `/`, `**`, `%`, `sqrt`, `abs`, `round`, `floor`, `ceil`, `log`, `sin`, `cos`, `tan`, `pi`, `e`. |
| `convert_currency` | Converts between fiat and crypto currencies using CoinGecko and live fiat exchange rates. |
| `decode_transaction` | Decodes transaction calldata into human-readable form using the supplied ABI or 4byte.directory. |
| `delegate_to_agent` | Delegate a task to a remote A2A-compliant agent. Discovers capabilities, sends a message, handles optional x402 payment, debits org credits, and records audit events. |
| `discover_agents` | Finds opt-in remote A2A agents from the local directory snapshot, including derived endpoints, allowlist status, tool counts, and public reputation status; it makes no network requests and does not authorize delegation. |
| `get_block` | Block metadata (timestamp, gas, miner, tx count) by number or `"latest"`. |
| `get_chain_metrics` | Blockchain ecosystem health via DeFiLlama: current TVL, 7d/30d TVL change, aggregate chain fees, and provenance metadata. |
| `get_datetime` | Returns current UTC date/time. Accepts an optional `strftime` format string. |
| `get_erc20_balance` | ERC-20 token balance for an address. |
| `get_eth_balance` | ETH balance for an Ethereum address (mainnet or Base). Requires `ETHEREUM_RPC_URL` or `BASE_RPC_URL`. |
| `get_gas_price` | Current gas price (gwei) and EIP-1559 fee components on Ethereum or Base. |
| `get_token_price` | Crypto asset price in USD (or any supported currency) via CoinGecko. |
| `get_transaction` | Transaction details and status by hash. |
| `get_wallet_portfolio` | Aggregated token holdings and USD value for an Ethereum or Base wallet, including major spot, lending, liquid-staking, restaking, and stablecoin assets. |
| `get_wallet_positions` | All-chain DeBank protocol positions, optional token lists, derived asset/debt/net aggregates, and optional net worth for an EVM wallet. |
| `get_wallet_approvals` | DeBank token authorization exposure, spender protocol attribution, and risk flags for one chain. |
| `get_wallet_history` | One paginated page of DeBank decoded wallet transaction history with protocol, token, exchange, and gas metadata. |
| `http_fetch` | Fetches and extracts content from a URL. Includes SSRF protection — private/cloud-metadata IPs are blocked, and every redirect hop is re-validated before being followed. |
| `read_contract` | Calls `view`/`pure` functions on any smart contract by ABI fragment, with optional `caller_address` context for `msg.sender`-dependent views. Calls are read-only and use bounded RPC timeout/retry handling. |
| `resolve_ens` | Resolves ENS name → address or address → ENS primary name. |
| `simulate_transaction` | Dry-runs one call or an ordered bundle (up to 8, e.g. approve then swap) from a wallet on Ethereum or Base via `eth_simulateV1`, without signing or broadcasting. Returns per-call success or decoded revert reason (`Error(string)`, `Panic`, custom selector), gas used, the wallet's net ETH/ERC-20 balance changes, new approvals (flagging effectively unlimited ones), and a leaf-v2 execution-receipt `content_sha256`. Falls back to independent `eth_call` + `eth_estimateGas` per call (`mode: eth_call_fallback`, no balance/approval changes) when the RPC lacks `eth_simulateV1`. Receipts are not yet persisted or anchored. |
| `count_text_stats` | Returns character, word, sentence, and paragraph counts for a given text. |
| `web_search` | Web search via Tavily. Set `TAVILY_API_KEY` to activate. |
| `get_defi_positions` | Aggregate DeFi positions (expanded Aave v3 reserves, Compound v3 markets, Uniswap v3 LP, and canonical Ethereum Lido stETH/wstETH balances) for a wallet on Ethereum or Base. |
| `get_dex_quote` | Best Uniswap v3 swap quote across all fee tiers on Ethereum or Base via on-chain QuoterV2. |
| `get_dex_volume` | DEX landscape activity via DeFiLlama: 24h/7d/30d volume, period changes, and reported global 24h volume share. |
| `get_liquidation_risk` | Assess DeFi liquidation risk for up to 50 wallets across expanded Aave v3 and Compound v3 coverage. |
| `get_token_approvals` | Audit ERC-20 token allowances and flag risky unlimited approvals across major DeFi spenders. Returns an `error` field when the full RPC approval batch fails so consumers can treat results as incomplete instead of "clean". |
| `get_lending_rates` | Current on-chain lending supply/borrow rates for expanded Aave v3 reserves and Compound v3 markets on Ethereum or Base. Returns per-asset APY snapshots and Compound utilization for stablecoin yield comparisons. |
| `get_protocol_tvl` | Total Value Locked (TVL) for a DeFi protocol via DeFiLlama: current USD TVL, 7d/30d change, fees/revenue when reported, optional daily historical series, and provenance metadata. Single-protocol calls include chain/history detail; batch calls return a compact TVL/fee/revenue summary to preserve all requested records in planner context. Upstream revenue failures are exposed as `revenue_error_type`; null economic fields remain data gaps. Supports batching and 3,000+ protocols. |
| `get_token_price_historical` | Historical crypto price data via CoinGecko over a 1–365 day window. Returns period statistics, a downsampled daily series, `high_30d`, `std_30d` (population standard deviation of daily returns), and `dca_baseline_90d` from weekly samples over the preceding 90 UTC days; check `dca_baseline_90d_partial` for incomplete history. |
| `get_yield_rates` | DeFi yield pool rates from DeFiLlama across 1,000+ protocols and all chains. Returns pools sorted by APY with TVL, base/reward APY, 7d/30d mean APY context, and provenance metadata. |
| `assess_counterparty_risk` | Composite counterparty risk assessment fanning out to token approvals, liquidation health, and activity history to return an agent-branchable risk verdict without raw transaction payloads. |
| `validate_opportunity` | Composite DeFi yield pool sustainability verdict and risk factor analysis fanning out to pool metrics, historical charts, and token price stability. |
| `assess_market_resolution` | Composite Polymarket resolution-risk verdict (`tradeable`, `ambiguous`, `avoid`, `insufficient_data`) from one Gamma API market read: resolution basis, UMA dispute state, rule-wording flags, and liquidity/spread executability. Accepts a market slug, numeric market id, or polymarket.com URL; results are cached for 120 seconds. |
| `token_safety_verdict` | Composite ERC-20 token safety verdict (`buy`, `caution`, `avoid`, `insufficient_data`) from GoPlus token security (honeypot flags, buy/sell tax, owner/mint rights, top-10 holder concentration, source verification) plus a CoinGecko live-price liveness check on Ethereum, Base, Optimism, or Arbitrum. Missing evidence never yields a clean buy. |

The internal `record_predictions` tool is registered for scheduled analysis but is
not exposed as a caller-facing tool.
