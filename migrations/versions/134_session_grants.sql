-- Migration 134: non-custodial EIP-3009 session grants
-- Domain: payments / agent signing
-- Invariant: monetary values are atomic USDC BIGINT (1_000_000 = $1).
-- Authorizations are append-only apart from the terminal pending -> consumed/failed
-- transition; every broadcast emits an immutable session_grant_events row.

CREATE TABLE IF NOT EXISTS session_grants (
    id                   TEXT PRIMARY KEY,
    org_id               TEXT NOT NULL REFERENCES orgs(id),
    owner_address        TEXT NOT NULL,
    chain_id             INTEGER NOT NULL,
    destinations         TEXT[] NOT NULL,
    per_tx_cap_usdc      BIGINT NOT NULL CHECK (per_tx_cap_usdc > 0),
    rolling_24h_cap_usdc BIGINT NOT NULL CHECK (rolling_24h_cap_usdc > 0),
    expires_at           TIMESTAMPTZ NOT NULL,
    status               TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_session_grants_org ON session_grants (org_id);

CREATE TABLE IF NOT EXISTS session_authorizations (
    id           TEXT PRIMARY KEY,
    grant_id     TEXT NOT NULL REFERENCES session_grants(id),
    chain_id     INTEGER NOT NULL,
    nonce        TEXT NOT NULL,
    to_address   TEXT NOT NULL,
    value_usdc   BIGINT NOT NULL CHECK (value_usdc > 0),
    valid_after  BIGINT NOT NULL CHECK (valid_after >= 0),
    valid_before BIGINT NOT NULL CHECK (valid_before > valid_after),
    signature    TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'consumed', 'failed')),
    tx_hash      TEXT NOT NULL DEFAULT '',
    consumed_at  TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (chain_id, nonce)
);

-- Serves both per-grant consumption scans and the rolling 24h outflow SUM.
CREATE INDEX IF NOT EXISTS idx_session_authorizations_consumed
    ON session_authorizations (grant_id) WHERE status = 'consumed';
CREATE INDEX IF NOT EXISTS idx_session_authorizations_24h
    ON session_authorizations (status, consumed_at) WHERE status = 'consumed';

-- Immutable audit trail for grant lifecycle and each broadcast attempt.
CREATE TABLE IF NOT EXISTS session_grant_events (
    id          TEXT PRIMARY KEY,
    org_id      TEXT NOT NULL,
    grant_id    TEXT NOT NULL,
    event_type  TEXT NOT NULL,
    amount_usdc BIGINT NOT NULL DEFAULT 0,
    detail      JSONB NOT NULL DEFAULT '{}'::jsonb,
    actor_id    TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_session_grant_events_grant ON session_grant_events (grant_id, created_at);
