# API Reference

Teardrop issued RS256 JWTs are required for authorization on most endpoints. Public discovery endpoints, `/health`, `/docs`, `/billing/pricing`, and the payment-gated `POST /message:send` A2A endpoint when `A2A_INBOUND_ENABLED=true` do not require a `Bearer` token.

---

### Core

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/` | — | Redirects to `/docs` |
| `GET` | `/health` | — | Liveness probe |
| `GET` | `/llms.txt` | — | Root LLM-friendly discovery index for public Teardrop surfaces; a `Tools` section lists catalog-visible platform tools (with per-call price when positive) from the shared capability manifest |
| `GET` | `/robots.txt` | — | Public crawler directives with `llms.txt` pointer |
| `POST` | `/agent/run` | Bearer | Main streaming endpoint (SSE) |
| `POST` | `/message:send` | Bearer or x402 | Inbound A2A endpoint; blocking by default, or `202` with `Prefer: respond-async` (when enabled) |
| `GET` | `/message:status/{task_id}` | Bearer or capability | Poll an asynchronous inbound A2A task (when enabled) |
| `GET` | `/agent/tools` | Bearer | Tool inventory for current org (platform and org tools) |
| `GET` | `/agent/tool-exclusions` | Bearer | List the org's persisted tool exclusions |
| `POST` | `/agent/tool-exclusions` | Bearer | Persist a tool exclusion (merged with per-request `tool_policy.exclude_names` on every run) |
| `DELETE` | `/agent/tool-exclusions/{tool_name}` | Bearer | Remove a persisted tool exclusion |
| `GET` | `/.well-known/agent-card.json` | — | A2A agent card with MCP discovery |
| `GET` | `/.well-known/x402` | — | Public x402 discovery metadata for registries and validators; advertises the `grant_type=x402` bootstrap entrypoint when enabled. When `MCP_X402_ENABLED`, the `/tools/mcp` resource lists `tools` (`name`, `description`, `scheme: exact`, `amount_usdc`) for each positively priced, x402-payable, catalog-visible tool from the shared capability manifest — the same per-call amount the gateway challenges for |
| `GET` | `/.well-known/x402.json` | — | Legacy JSON alias for x402 discovery metadata |
| `GET` | `/.well-known/mcp/server-card.json` | — | Static MCP tool catalogue for Smithery; lists catalog-visible platform tools from the shared capability manifest (`tools/capabilities.py`) with the same `_meta` (`teardrop/price`) as live `tools/list`; advertises `bearer` + `x402` auth schemes and an `x402` capability block (network, scheme, discovery URL, bootstrap endpoint) when `MCP_X402_ENABLED` |
| `GET` | `/.well-known/agent.json` | — | Legacy alias for the agent card used by older crawlers |
| `GET` | `/.well-known/jwks.json` | — | RS256 public key in JWKS format (for external JWT verification) |
| `GET` | `/docs` | — | Swagger UI |
| `GET` | `/redoc` | — | ReDoc UI |

### LLM Configuration

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/llm-config` | Bearer | Get org's LLM config (or defaults if not set) |
| `PUT` | `/llm-config` | Bearer | Set or update org's LLM configuration (shared-key configs must use a model with an active pricing rule; BYOK exempt) |
| `DELETE` | `/llm-config` | Bearer | Delete org config, revert to global defaults |

### Models

Shared-key LLM configurations require an explicit, currently effective pricing
rule for the exact provider/model; provider-wide and global fallback rates do
not qualify. This also applies to `AGENT_MODEL` and models selected from
`DEFAULT_MODEL_POOL`. Unpriced stored configurations are rejected before a
non-streaming agent run with HTTP 422, rather than silently switching models.
If configuration or pricing cannot be verified, non-streaming runs return HTTP
503. `/agent/run` has already started streaming at this point, so it emits an
`ERROR` event and terminates without invoking the model instead.
BYOK configurations are
exempt; omitting `api_key` preserves a stored key, `null` clears it, and an empty
string is rejected.

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/models/benchmarks` | — | Public: all models with benchmarks |
| `GET` | `/models/benchmarks/org` | Bearer | Org-scoped: benchmarks for your org's usage |

### Auth

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `POST` | `/token` | — | Issue JWT (client-creds, email, or SIWE), or use `grant_type=x402` for payment-first org bootstrap |
| `GET` | `/auth/me` | Bearer | Return the authenticated user's identity |
| `GET` | `/auth/siwe/nonce` | — | Generate single-use SIWE nonce |
| `POST` | `/register` | — | Self-serve org + user registration (optional normalized `acquisition_source`, invite-only + CAPTCHA gates) |
| `GET` | `/auth/verify-email` | — | Consume one-time email verification token |
| `POST` | `/auth/resend-verification` | Bearer | Re-send verification email |
| `POST` | `/auth/refresh` | — | Exchange refresh token for new access + rotated refresh token |
| `POST` | `/auth/logout` | Bearer | Revoke refresh token (end session) |
| `POST` | `/org/invite` | Bearer | Create org invite link (any authenticated member) |
| `POST` | `/register/invite` | — | Accept invite token + create user account |
| `GET` | `/org/credentials` | Bearer | List org M2M client credentials with their `scope` (`read`/`publish`/`withdraw`) and `disabled_at` |
| `POST` | `/org/credentials/regenerate` | Bearer | Rotate all org M2M credentials (admin or owning SIWE wallet for machine orgs); optional `scope` query parameter (default `publish`) |
| `POST` | `/org/credentials/{client_id}/disable` | Bearer | Disable a single M2M credential immediately (admin or owning SIWE wallet); idempotent |

Protected endpoints return a `401` challenge with `bootstrap_uri="/token"` and `bootstrap_grant="x402"` when bearer authentication is missing or invalid. Agents can follow that hint through payment-first bootstrap, then retry with the issued bearer token.

### Billing

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/billing/pricing` | — | Current pricing rules |
| `GET` | `/billing/history` | Bearer | Settled payment history (cursor paginated) |
| `GET` | `/billing/invoices` | Bearer | All run records including pending (cursor paginated) |
| `GET` | `/billing/invoice/{run_id}` | Bearer | Single run receipt |
| `GET` | `/billing/balance` | Bearer | Org prepaid credit balance |
| `GET` | `/billing/credit-history` | Bearer | Credit ledger — top-ups and debits (cursor paginated) |
| `POST` | `/billing/topup/stripe` | Bearer | Start a Stripe checkout session to add credits |
| `GET` | `/billing/topup/stripe/status` | Bearer | Check Stripe checkout session status |
| `GET` | `/billing/topup/usdc/requirements` | Bearer | Get on-chain USDC top-up payment requirements |
| `POST` | `/billing/topup/usdc` | Bearer | Submit and verify an on-chain USDC top-up |
| `GET` | `/org/principals/spend-limits` | Admin Bearer | List per-principal credit spend limits for the authenticated org |
| `PUT` | `/org/principals/{principal_id}/spend-limit` | Admin Bearer | Idempotently set a principal's 24-hour credit limit and pause state |
| `DELETE` | `/org/principals/{principal_id}/spend-limit` | Admin Bearer | Idempotently remove a principal-specific limit |

`GET /billing/balance` returns atomic USDC fields. For human orgs, a `spending_limit_usdc` value of `0` means unlimited daily spend (`spending_limit_active=false`). For machine-provisioned orgs, zero resolves to `MACHINE_ORG_DAILY_SPEND_LIMIT_USDC`; an explicit org limit is preserved.

When `OPENROUTER_ACTUAL_COST_BILLING_ENABLED=true`, non-BYOK OpenRouter turns use reported upstream cost with the configured credit-fee recovery and LLM markup. A reported cost of zero produces zero LLM charge; missing or null cost falls back to token-rule pricing. Tool charges remain separate. The flag defaults to false.

A new Stripe or on-chain USDC top-up re-queues, best-effort, the org's credit charges from the last 7 days whose settlement retries were exhausted, oldest first, up to the top-up amount. Each recovered charge appears as a normal `debit` in `/billing/credit-history` and still honors pause and spend limits. Admin top-ups and x402 settlements are not re-queued. A re-queue failure is logged, does not undo the top-up, and is not retried; use a later top-up or the admin settlement reset.

Credit admission (agent runs, scheduled runs, and credit-billed MCP tool calls) subtracts the org's outstanding unpaid credit charges from the last 7 days (settlements still pending, retrying, or exhausted) from the available balance, and counts them toward the org daily cap and the caller's principal cap. A request is rejected with `Insufficient credit` naming the owed amount when the net balance cannot cover the required reserve; top up to clear the debt. Orgs with no unpaid charges are admitted exactly as before.

A credit charge whose first debit fails is retried in the background; when the retry succeeds, the debit is recorded exactly once.

If a client disconnects or cancels a `/agent/run` stream, the run is still billed for the tokens and billable tool calls that run checkpointed before the cancellation (settled in the background; no further SSE frames are sent). Nothing is charged when the run checkpointed no billable work. Runs that end with a platform error are not billed.

Principal limits are optional and additive to org controls. The authenticated JWT `sub` identifies the principal; absent configuration leaves org-level behavior unchanged. Every credit debit records that principal when available, including retried settlements. New credit-funded A2A debits are linked to their refund outbox row; a definitive non-delivery refund is an immutable reversal-linked top-up, and rolling org/principal spend totals exclude the reversed debit so the corresponding 24-hour cap headroom returns. Pre-migration refund rows without a debit link credit the balance but do not restore rolling-cap headroom.

### Payment-first bootstrap

Send `POST /token` with `{"grant_type":"x402"}`. Without a payment header it returns `402` with the x402 `PaymentRequired` body and headers. Retry with a signed `Payment-Signature` or `X-Payment` header. The first successful response contains `access_token`, `org_id`, `client_id`, and a one-time `client_secret`; repeated payments for the same machine org reuse `client_id` and omit `client_secret`. No refresh token is issued. Use `GET /billing/topup/usdc/requirements?amount_usdc=...` followed by `POST /billing/topup/usdc` for larger balance-first top-ups. Human-owned wallets receive `409` and must use SIWE. The bootstrap payment is sized to the larger of the live run price and `CREDIT_MIN_RUN_RESERVE_USDC`, and becomes prepaid org credit after settlement. Lost credentials can be replaced through SIWE plus `POST /org/credentials/regenerate`.

Anonymous MCP x402 calls are admitted against a per-payer rolling 24-hour reservation cap. Reservations begin before tool execution, remain replay-protected after settlement, and are released when execution does not reach settlement. The replay guard keys on the signed authorization (payer + nonce), so re-encoded or repackaged copies of the same signed payment are rejected. If the replay store cannot record the claim, the payment is rejected with `Payment verification temporarily unavailable. Retry shortly.` and no tool runs; retry the same payment. Calls whose tool result is `isError` or a JSON-RPC `error` are not settled. A result is released only after settlement succeeds, and configured facilitators must reject unfunded payers at `/verify`.

The zero-cost tools `calculate`, `get_datetime`, `count_text_stats`, and `discover_agents` run free for anonymous callers, without a payment, under the same per-IP limit as anonymous discovery. Any payment header on those calls is ignored. A price override on one of them makes it paid again.

`/tools/mcp` accepts x402 over both transports. HTTP clients send `Payment-Signature`/`X-Payment` and receive a bare `402` with the `PAYMENT-REQUIRED` header. MCP clients (requests with `MCP-Protocol-Version` or an `Accept` that includes `text/event-stream`) receive a `200` JSON-RPC result with `isError: true` and the `PaymentRequired` object in `structuredContent`, then pay by retrying with `params._meta["x402/payment"]`. Settled `_meta` payments return the receipt in `result._meta["x402/payment-response"]`. Every settled x402 call, on either transport, also returns the base64 `SettleResponse` receipt in the `PAYMENT-RESPONSE` header (with a legacy `X-PAYMENT-RESPONSE` alias). Callers without x402 can instead use a Bearer token from `POST /token` for prepaid credits.

The public `/tools/mcp` `tools/list` exposes catalog-visible platform tools by bare name; anonymous and Bearer callers receive the same listing. Catalog-hidden commodity tools (`catalog_visible=False` on their `ToolDefinition`) are not advertised but stay fully callable via `tools/call`. Each listed entry carries `_meta["teardrop/price"] = {"cost_usdc": <atomic USDC>, "unit": "call"}`. Listings refresh every five minutes, and `tools/call` always bills the live price. Bearer callers settle each call against prepaid credit; anonymous callers are challenged with x402, or execute free when the tool's price is `0`.

Credit callers may bound any call with `params._meta["teardrop/max_cost_usdc"]` (non-negative integer, atomic USDC); the charged amount never exceeds it. Org and principal pause and 24-hour caps still apply, and the per-org MCP rate limit applies. Rejected, failed, and unaffordable calls are not charged.

| HTTP | JSON-RPC code | Meaning |
|------|---------------|---------|
| `400` | `-32602` | Invalid `max_cost_usdc` |
| `402` | `-32000` | Credit check failed; the message includes funding guidance |
| `402` | `-32004` | Price exceeds `max_cost_usdc` |
| `200` | `isError: true` | Invalid arguments or tool execution failure (not charged) |

#### MPP charge on MCP

When `MPP_ENABLED` is active ([configuration](configuration.md)), `/tools/mcp` also accepts [MPP](https://mpp.dev) `evm` charge credentials for paid platform tools, without a ******. x402 stays the primary rail and its challenges are unchanged. A no-payment HTTP `402` adds a `WWW-Authenticate: Payment ...` challenge, and an MCP result-level x402 challenge adds `result._meta["org.paymentauth/challenges"]`. Challenges advertise `methodDetails.credentialTypes = ["hash"]` and the Base chain id.

To pay, broadcast a standard ERC-20 transfer of exactly `amount` of `currency` from your wallet to `recipient`, **after** receiving the challenge. Then retry with `{challenge, source, payload: {"type": "hash", "hash": "0x..."}}` in either `params._meta["org.paymentauth/credential"]` or `Authorization: Payment <base64url JSON>`, before the challenge `expires`. Echo the challenge unchanged. `source` must be the sending address, as `0x...` or `did:pkh:eip155:<chainId>:0x...`. Each transaction hash pays for one call. The transfer is final before execution, so the charge stands even when the tool returns `isError`; payer spend caps and failure budgets don't apply. Success returns the receipt (`status`, `method`, `reference` = transaction hash, `challengeId`, `timestamp`) in `result._meta["org.paymentauth/receipt"]` and the `Payment-Receipt` header.

| HTTP | JSON-RPC code | Meaning |
|------|---------------|---------|
| `402` | `-32602` | Malformed credential, a non-`hash` payload, or an invalid `source`; includes a replacement challenge |
| `402` | `-32043` | Challenge not issued by this server, expired, or terms changed; transfer missing, unconfirmed, mismatched, or mined before the challenge; or hash already used. Includes a replacement challenge in `error.data.challenges` |
| `503` | `-32603` | Replay store or chain RPC unavailable; retry the same credential before it expires |

#### `/mcp/v1` gateway (removed)

`POST /mcp/v1` reached its 2026-10-29 sunset and has been removed; requests now return `404`. Use `/tools/mcp`: send `Accept: application/json` (Streamable HTTP), call platform tools by bare name instead of `platform/{tool_name}`, and expect the HTTP statuses above.

### Wallets

#### User Wallets (SIWE-linked)

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `POST` | `/wallets/link` | Bearer | Link additional wallet via SIWE |
| `GET` | `/wallets/me` | Bearer | List your linked wallets |
| `DELETE` | `/wallets/{wallet_id}` | Bearer | Unlink a wallet |

#### Agent Wallets (CDP-managed, per-org)

Each org can provision a single CDP-backed USDC wallet per chain for receiving delegation payments. Enable with `AGENT_WALLET_ENABLED=true` and set CDP credentials.

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `POST` | `/wallets/agent` | Bearer | Provision a CDP-backed agent wallet for your org |
| `GET` | `/wallets/agent` | Bearer | Get org's agent wallet; optionally include on-chain USDC balance |
| `DELETE` | `/wallets/agent` | Admin | Deactivate the org's agent wallet |

**Example: Provision an agent wallet**

```powershell
$token = (Invoke-RestMethod -Uri "http://localhost:8000/token" `
    -Method Post -ContentType "application/json" `
    -Body '{"client_id":"teardrop-client","client_secret":"<secret>"}').access_token

Invoke-RestMethod -Uri "http://localhost:8000/wallets/agent" `
    -Method Post -ContentType "application/json" `
    -Headers @{ Authorization = "Bearer $token" } | ConvertTo-Json
```

**Example: Get agent wallet with balance**

```powershell
Invoke-RestMethod -Uri "http://localhost:8000/wallets/agent?include_balance=true" `
    -Method Get `
    -Headers @{ Authorization = "Bearer $token" } | ConvertTo-Json
```

Response includes `balance_usdc` (atomic units, 6 decimals: 50000000 = $50.00).


### Usage

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/usage/me` | Bearer | Aggregated token/tool usage for current user |

### Admin

Discovery telemetry filters recognized bots at write time from `agent_card`,
`x402_discovery`, `mcp_server_card`, `catalog`, `mcp_request`,
`mcp_modern_envelope`, `tools_list`, `tools_list_anon`, `tools_call_free_anon`,
and anonymous x402 challenge aggregates. Available client-class breakdowns
retain bot counts, so their totals include traffic omitted from the aggregates.
Discovery GETs use User-Agent classification; MCP also uses clientInfo, with the
existing short-lived IP flag applied to anonymous listing, free-call, and
challenge counters. Generic SDK User-Agents are not sufficient to identify bots.
Quote hits, credit-rail challenges, and settlements remain unfiltered. Historical
rows are not rewritten: comparisons spanning the filtering deployment mix
different counting semantics and must not interpret the drop as lost demand.

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `POST` | `/admin/orgs` | Admin | Create organisation |
| `POST` | `/admin/users` | Admin | Create user |
| `POST` | `/admin/client-credentials` | Admin | Create M2M client credentials for an org; optional `scope` (`read`/`publish`/`withdraw`, default `publish`) |
| `GET` | `/admin/usage/{user_id}` | Admin | Usage for a specific user |
| `GET` | `/admin/usage/org/{org_id}` | Admin | Usage for an org |
| `GET` | `/admin/telemetry/machine-funnel` | Admin | Machine acquisition, MCP settlement, wallet-conversion, and repeat-payer metrics |
| `GET` | `/admin/telemetry/discovery-funnel` | Admin | Aggregate discovery-stage hit counts (agent card, x402 discovery, catalog, quote, tools/list, 402 challenges, with anonymous x402 challenges split into `mcp_402_no_payment` and `mcp_402_payment_invalid`), challenge-to-settle rate, and a per-day series for the window |
| `GET` | `/admin/billing/revenue` | Admin | Aggregated revenue summary |
| `GET` | `/admin/billing/charges/reconciliation` | Admin | Compares the unified `billing_charges` ledger with `usage_events`, `mcp_call_events`, and credit-ledger debits over `[start, end)` (default: the 24h ending 5 minutes ago, so in-flight settlements are excluded; max 31 days; naive timestamps are UTC). Returns per-check discrepancy counts, up to 5 sample ids, legacy vs ledger revenue, and `ok` (true only when every discrepancy count is zero). Use windows that start after migration 115 was deployed; direct MCP credit debits reconcile per org and tool, so a call committed within milliseconds of a window edge can show a transient `group_mismatch` |
| `POST` | `/admin/credits/topup` | Admin | Add prepaid USDC credits to an org |
| `POST` | `/admin/pricing/tools` | Admin | Create or update a per-tool pricing override |
| `DELETE` | `/admin/pricing/tools/{tool_name}` | Admin | Remove a per-tool pricing override |
| `GET` | `/admin/tools/{org_id}` | Admin | List custom tools for an org |
| `GET` | `/admin/memories/org/{org_id}` | Admin | List memories for an org |
| `DELETE` | `/admin/memories/org/{org_id}` | Admin | Delete all memories for an org |
| `GET` | `/admin/mcp/servers/{org_id}` | Admin | List MCP servers for an org |
| `GET` | `/admin/billing/pending` | Admin | List pending settlements |
| `POST` | `/admin/billing/pending/{id}/retry` | Admin | Retry a specific failed settlement |
| `GET` | `/admin/orgs/{org_id}/spending` | Admin | Get org spending config (caps, pause status) |
| `PATCH` | `/admin/orgs/{org_id}/spending` | Admin | Update org spending caps and pause status |

### Custom Tools

Per-org webhook-backed tools are injected into the agent at run-time and never appear in the public Agent Card or MCP server.
Custom webhook tools are currently read-only and must use the `GET` HTTP method.

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `POST` | `/tools` | Bearer | Register a custom webhook tool |
| `GET` | `/tools` | Bearer | List org's custom tools |
| `GET` | `/tools/{tool_id}` | Bearer | Get a specific custom tool |
| `PATCH` | `/tools/{tool_id}` | Bearer | Update a custom tool |
| `DELETE` | `/tools/{tool_id}` | Bearer | Delete a custom tool |
| `POST` | `/tools/test-webhook` | Bearer | Fire a test request to a webhook URL |

### Memory

Per-org persistent memory backed by pgvector. Memories are extracted automatically during agent runs and recalled as context on subsequent turns.

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/memories` | Bearer | List org memories (cursor paginated) |
| `POST` | `/memories` | Bearer | Store a memory manually |
| `DELETE` | `/memories/{memory_id}` | Bearer | Delete a specific memory |

### MCP Federation

Connect external MCP servers to your org. Their tools are discovered and made available to the agent alongside the built-in tool set.

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `POST` | `/mcp/servers` | Bearer | Register an external MCP server |
| `GET` | `/mcp/servers` | Bearer | List org's MCP servers |
| `GET` | `/mcp/servers/{server_id}` | Bearer | Get a specific MCP server |
| `PATCH` | `/mcp/servers/{server_id}` | Bearer | Update an MCP server |
| `DELETE` | `/mcp/servers/{server_id}` | Bearer | Remove an MCP server |
| `POST` | `/mcp/servers/{server_id}/discover` | Bearer | Trigger tool re-discovery from an MCP server |
| `POST` | `/mcp/servers/{server_id}/test-tool` | Bearer | Diagnostic: invoke one MCP tool without billing, audit, or circuit-breaker effects |

### A2A Delegation

Agent allowlist and delegation history. Agents must be added to the allowlist before delegating to them.

The planner may call the zero-cost `discover_agents` tool when a remote URL is unknown. It reads the local public directory snapshot, excludes the caller's own organization, derives the remote Agent Card and `/message:send` URLs, and reports allowlist status for context. It does not authorize an agent or make outbound network requests; `delegate_to_agent` remains the authorization and delivery path. Discovery returns an empty result when outbound A2A delegation is disabled.

The planner-facing `discover_agents` tool searches agent name, organization slug,
and active published tool names; it returns at most 20 tool names per agent. An
outbound Agent Card may advertise a positive integer `price_per_task_usdc` in
atomic USDC. When billing is enabled, a price above the effective allowlist cap
returns `error_type=advertised_price_exceeds_cap` before funding or x402; a lower
price is rechecked against the live org and principal budgets and includes the
existing platform fee. Missing or invalid card prices fall back to the per-agent
cap as the pre-debit bound, so a malformed optional price never blocks an
otherwise valid agent. For x402 rows the treasury signs only the cheapest
`exact` offer at or below that bound (fee excluded), the caller is charged the
signed amount plus fee, and a remote that never answers `402` costs nothing.
No financial mutation occurs until validation and budget checks pass.

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `POST` | `/a2a/agents` | Bearer | Add an agent to your org's allowlist. Org admins: any URL. Other members: only another org's registry-listed agent, forced to x402, no JWT forwarding, bounded cap |
| `GET` | `/a2a/agents` | Bearer | List all trusted agents in your allowlist (includes `source`: `admin` or `self_serve`) |
| `DELETE` | `/a2a/agents/{agent_id}` | Bearer | Remove an agent from your allowlist (members may remove only `self_serve` rows) |
| `GET` | `/a2a/delegations` | Bearer | List delegation events for your org (cursor paginated) |

**Admin A2A endpoints:**

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `POST` | `/admin/a2a/agents` | Admin | Add a trusted agent to an org's allowlist (admin can add to any org) |
| `GET` | `/admin/a2a/agents/{org_id}` | Admin | List trusted agents for a specific org |
| `DELETE` | `/admin/a2a/agents/{agent_id}` | Admin | Remove an agent from an org's allowlist |

### Event-Triggered Runs

Org-scoped event-trigger registration requires a Bearer JWT containing `org_id`. The public dispatch endpoint requires the trigger secret header and accepts a JSON object payload.

Dispatch concurrency is enforced cluster-wide through Postgres leases. Saturated requests return `429`; duplicate idempotency keys return the original run identity without executing again.

Registration and PATCH accept optional `next_trigger_id`, which must reference an event trigger in the authenticated organization or return `422`. PATCH `null` clears the link. Completed, finalized runs dispatch the enabled child internally using `{output_text, parent_run_id, parent_trigger_id, chain_id}` as the template payload. Parent output is untrusted and scalar interpolation caps it at 4,000 characters. Chains are linear, capped by `EVENT_CHAIN_MAX_HOPS` child hops (default: `2`, allowing 3 runs including the root; `0` disables child dispatch), and delivered at most once; hop-limit, unavailable-target, saturation, and error skips are audited as `chain_dispatch_skipped` on the parent without retry. Result lists include `chain_id` and zero-based `hop_index`; A2A tasks include `metadata.chainId` and integer `metadata.hopIndex`. The root's `chain_id` equals its `run_id`.

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `POST` | `/agent/event-triggers` | Bearer | Register a prompt template, optional next trigger, and receive a one-time trigger secret |
| `GET` | `/agent/event-triggers` | Bearer | List event triggers for the authenticated org |
| `GET` | `/agent/event-triggers/{id}` | Bearer | Get one event trigger |
| `PATCH` | `/agent/event-triggers/{id}` | Bearer | Update trigger configuration |
| `DELETE` | `/agent/event-triggers/{id}` | Bearer | Delete an event trigger |
| `POST` | `/agent/event-triggers/{id}/rotate-secret` | Bearer | Rotate and return a new one-time trigger secret |
| `GET` | `/agent/event-triggers/{id}/runs` | Bearer | List trigger results with cursor pagination |
| `GET` | `/agent/event-triggers/{id}/runs/{run_id}` | Bearer | Poll one run as an A2A task |
| `POST` | `/agent/events/{trigger_token}` | Trigger secret | Dispatch a JSON event and receive `202 Accepted` with a run ID |

### Labeling and Verified Outcomes

Org-scoped prediction labeling. External submissions require `VOR_ENABLED=true`, a Bearer JWT containing `org_id`, and an EIP-191 `personal_sign` signature from a wallet linked to that org through `POST /wallets/link`. The signed text is:

```text
Teardrop VOR prediction v1
org:{org_id}
definition:{definition_key}@{definition_version}
idempotency_key:{idempotency_key}
payload_sha256:{sha256 of canonical JSON}
```

Canonical JSON is `json.dumps(predictions, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)`. A `401` response includes the server's `payload_sha256` so clients can diagnose canonicalization differences. The server assigns `prediction_at`; request bodies that include it are rejected. Reusing an idempotency key with the same payload returns `200`; a different payload returns `409`. Every earliest target window must close at least twice `VOR_ANCHOR_INTERVAL_SECONDS` after submission. Only EOA signatures are supported.

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/labeling/definitions` | Bearer | List active labeling definitions |
| `POST` | `/labeling/bindings` | Bearer | Bind a scheduled run to a definition |
| `GET` | `/labeling/predictions` | Bearer | List the org's predictions |
| `POST` | `/labeling/predictions` | Bearer + wallet signature | Commit a signed external prediction (free, rate-limited) |
| `GET` | `/labeling/predictions/{id}/proof` | Bearer | Commitment leaf, salt, and RFC 6962 inclusion proof with its Base anchor (`pending`, `submitted`, or `anchored`) |
| `GET` | `/labeling/results` | Bearer | List append-only labeling results |
| `POST` | `/labeling/results/{target_id}/override` | Bearer | Append an external or manual result. On committed predictions an override is rejected until automatic scoring completes and never changes the target's status |

### Public Scorecards

Unauthenticated, IP rate-limited, cached for 300 seconds, and available only when `VOR_ENABLED=true`. Only definitions pre-registered with `config.public = true` are exposed; definitions are immutable except for `active`, and each response carries a `definition_sha256` of the full definition.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/scorecards/tasks` | Public task specs (schema, config, `definition_sha256`) |
| `GET` | `/scorecards/{definition_key}/{definition_version}?window_days=30\|90\|365` | Leaderboard of subjects with at least `min_sample` scored predictions, ordered by `adjusted_brier` (lower is better) |
| `GET` | `/scorecards/{definition_key}/{definition_version}/{subject}?window_days=...` | One subject's scorecard with 10-bin calibration; below `min_sample` only counts are returned |

A subject is the lowercase signer wallet for signed submissions, or `schedule:{schedule_id}` for platform-attested scheduled runs (`platform_attested: true`). A prediction counts only if it is committed, its batch was included on Base before the target window closed and subsequently finalized, and it is the subject's first prediction for that round. Later submissions cannot replace an ineligible first prediction. Only the earliest automatic result with a pinned observation is used; overrides never affect public scores. `adjusted_brier` fills each missed round with the uniform-forecast score (`1 - 1/K`). Prediction payloads are never exposed.

`window_days` measures scheduled settlement time (`window_end + finality`), allowing 30 settled daily rounds in a 30-day window. Coverage starts at the later of first participation and the window boundary; inactivity does not reset it. Known unavailable rounds are excluded task-wide, including for subjects who skipped them. Inactive subjects remain queryable with counts and withheld metrics when below `min_sample`.

**`oracle_deviation@1`** — forecast `deviation_bps = |chainlink - twap| / twap * 10000` between the Chainlink ETH/USD feed and the 30-minute TWAP of the Uniswap v3 WETH/USDC 0.05% pool on Base at the end of the round. Submit five probabilities that sum to 1:

```json
{"deviation_bps": {"lt25": 0.4, "b25_50": 0.3, "b50_100": 0.2, "b100_200": 0.08, "gt200": 0.02}}
```

Rounds are UTC-day aligned: a prediction made at time `t` forecasts the round starting at the next day boundary and ending 24 hours later. Both ends are read at the first Base block with `timestamp >= T`, once that block is finalized. A Chainlink answer older than 1 hour at either end, or missing return data, makes the round `unavailable` and it is excluded from scoring.

The benchmark compares USD and USDC quotes, so USDC depegs also affect the measured deviation. It is a descriptive reputation signal, not a guarantee against oracle/pool manipulation or a payment-release criterion.

---

### Calling the agent (PowerShell)

```powershell
$token = (Invoke-RestMethod -Uri "http://localhost:8000/token" `
    -Method Post -ContentType "application/json" `
    -Body '{"client_id":"teardrop-client","client_secret":"<secret>"}').access_token

$body = '{"message": "What is 42 * 7?", "thread_id": "my-session-1", "emit_ui": false}'
Invoke-RestMethod -Uri "http://localhost:8000/agent/run" `
    -Method Post -ContentType "application/json" `
    -Headers @{ Authorization = "Bearer $token" } `
    -Body $body
```

For multi-turn conversation, reuse the same `thread_id` across requests.
Set `emit_ui` to `false` for CLI and machine-to-machine callers to skip the UI generation pass and reduce latency.

### Pagination

`/billing/history`, `/billing/invoices`, `/billing/credit-history`, and `/memories` support cursor-based pagination:

```
GET /billing/invoices?limit=50
→ { "items": [...], "next_cursor": "2026-04-01T12:00:00.000Z" }

GET /billing/invoices?limit=50&cursor=2026-04-01T12:00:00.000Z
→ { "items": [...], "next_cursor": null }   # no more pages
```

`/agent/schedules/{id}/runs` and `/agent/event-triggers/{id}/runs` return an opaque `next_cursor` that encodes `(created_at, id)`, so results sharing a timestamp are never skipped at a page boundary. Pass it back unchanged; `next_cursor` is `null` when a page is shorter than `limit`. Bare ISO 8601 timestamps are still accepted with timestamp-only semantics.
