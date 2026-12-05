# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Read-only public A2A agent directory: cached snapshot and cursor helpers.

The directory is derived from ``a2a_agent_registry`` plus active org tools and
the org's outbound delegation history. Registration (publishing an endpoint)
lives with its HTTP routes; this module only serves the snapshot that
``tools.definitions.discover_agents`` projects into planner tool output.

Reputation fields are derived from ``a2a_delegation_events`` (the A2A
exception allowed by convention C3), never from tool call-aggregate tables.
"""

from __future__ import annotations

import base64
import json
import logging
import math
from datetime import datetime, timezone
from typing import Any

from billing import _get_pool
from shared.db_pool import PgPool
from teardrop.cache import TTLCache

logger = logging.getLogger(__name__)

_AGENT_DIRECTORY_TTL_SECONDS = 300
_MIN_PUBLIC_CALLERS = 5
_REPUTATION_RECENCY_HALF_LIFE_DAYS = 14.0
_REPUTATION_FRESHNESS_HALF_LIFE_DAYS = 30.0
_REPUTATION_STALE_AFTER_DAYS = 2 * _REPUTATION_FRESHNESS_HALF_LIFE_DAYS
_REPUTATION_PRIOR_SUCCESSES = 4.0
_REPUTATION_PRIOR_SAMPLE_SIZE = 5.0
_REPUTATION_FRESHNESS_FLOOR = 0.75

__all__ = [
    "_get_pool",
    "_load_agent_directory",
    "_build_agent_cursor",
    "_decode_agent_cursor",
    "get_agent_directory",
]


def _load_pool() -> PgPool:
    """Return the bound application pool.

    ``teardrop.a2a_client`` takes its pool from callers, which source it from
    ``billing._get_pool()`` (see the ``db_pool`` configurable in
    ``agent/node_executor.py``). The directory loader has no caller to thread a
    pool through, so it resolves that same bound pool directly.
    """
    return _get_pool()


async def _load_agent_directory() -> dict[str, Any]:
    rows = await _load_pool().fetch(
        """
        WITH agent_rows AS (
            SELECT
                r.org_id,
                r.agent_url,
                MIN(r.created_at) AS registered_at,
                o.slug AS org_slug,
                o.name AS org_name,
                COUNT(t.id)::INT AS tool_count,
                ARRAY(
                    SELECT DISTINCT active_tool.name
                    FROM org_tools AS active_tool
                    WHERE active_tool.org_id = r.org_id
                        AND active_tool.is_active = TRUE
                    ORDER BY active_tool.name
                    LIMIT 20
                ) AS tool_names
            FROM a2a_agent_registry r
            JOIN orgs o ON o.id = r.org_id
            LEFT JOIN org_tools t
                ON t.org_id = r.org_id
               AND t.is_active = TRUE
            WHERE o.slug <> 'platform'
            GROUP BY r.org_id, r.agent_url, o.slug, o.name
        ),
        eligible_events AS (
            SELECT
                r.org_id AS target_org_id,
                e.org_id AS caller_org_id,
                e.task_status,
                e.created_at,
                EXP(
                    -LN(2.0) * GREATEST(
                        0.0,
                        EXTRACT(EPOCH FROM (NOW() - e.created_at)) / 86400.0
                    ) / $1
                ) AS recency_weight
            FROM a2a_agent_registry r
            JOIN a2a_delegation_events e
                ON rtrim(e.agent_url, '/') = r.agent_url
            WHERE e.org_id IS DISTINCT FROM r.org_id
              AND e.failure_origin <> 'local'
              AND e.task_status <> 'possibly_delivered'
        ),
        agent_stats AS (
            SELECT
                target_org_id,
                COALESCE(SUM(recency_weight) FILTER (WHERE task_status = 'completed'), 0.0)::NUMERIC
                    AS weighted_successes,
                COALESCE(SUM(recency_weight), 0.0)::NUMERIC AS weighted_sample_size,
                COUNT(DISTINCT caller_org_id) FILTER (WHERE caller_org_id <> '')::INT AS unique_caller_count,
                MAX(created_at) AS last_event_at
            FROM eligible_events
            GROUP BY target_org_id
        )
        SELECT
            a.org_id,
            a.agent_url,
            a.org_slug,
            a.org_name,
            a.tool_count,
            s.weighted_successes,
            s.weighted_sample_size,
            s.unique_caller_count,
            s.last_event_at
        FROM agent_rows a
        LEFT JOIN agent_stats s ON s.target_org_id = a.org_id
        ORDER BY a.org_slug ASC
        """,
        _REPUTATION_RECENCY_HALF_LIFE_DAYS,
    )

    generated_at = datetime.now(timezone.utc).isoformat()
    agents: list[dict[str, Any]] = []
    for row in rows:
        agent: dict[str, Any] = {
            "org_slug": str(row["org_slug"]),
            "org_name": str(row["org_name"]),
            "agent_url": str(row["agent_url"]),
            "tool_count": int(row["tool_count"] or 0),
            "tool_names": [str(tool_name) for tool_name in (row.get("tool_names") or []) if tool_name],
        }
        registered_at = row["registered_at"]
        if registered_at is not None:
            if registered_at.tzinfo is None:
                registered_at = registered_at.replace(tzinfo=timezone.utc)
            agent["registered_at"] = registered_at.isoformat()
        else:
            agent["registered_at"] = None
        caller_count = int(row["unique_caller_count"] or 0)
        weighted_sample_size = float(row["weighted_sample_size"] or 0.0)
        public_last_event_at: str | None = None
        is_stale: bool | None = None
        last_event_at = row["last_event_at"]
        if caller_count >= _MIN_PUBLIC_CALLERS and weighted_sample_size > 0 and last_event_at is not None:
            weighted_successes = float(row["weighted_successes"] or 0.0)
            success_rate = (weighted_successes + _REPUTATION_PRIOR_SUCCESSES) / (
                weighted_sample_size + _REPUTATION_PRIOR_SAMPLE_SIZE
            )
            confidence = weighted_sample_size / (weighted_sample_size + _REPUTATION_PRIOR_SAMPLE_SIZE)
            if last_event_at.tzinfo is None:
                last_event_at = last_event_at.replace(tzinfo=timezone.utc)
            age_days = max(0.0, (datetime.now(timezone.utc) - last_event_at).total_seconds() / 86400.0)
            freshness = math.exp(-math.log(2.0) * age_days / _REPUTATION_FRESHNESS_HALF_LIFE_DAYS)
            public_last_event_at = last_event_at.isoformat()
            is_stale = age_days >= _REPUTATION_STALE_AFTER_DAYS
            agent.update(
                {
                    "reputation_score": round(
                        success_rate * (_REPUTATION_FRESHNESS_FLOOR + (1 - _REPUTATION_FRESHNESS_FLOOR) * freshness),
                        6,
                    ),
                    "success_rate": round(success_rate, 6),
                    "sample_size": round(weighted_sample_size, 6),
                    "confidence": round(confidence, 6),
                    "unique_caller_count": caller_count,
                }
            )
        else:
            agent.update(
                {
                    "reputation_score": None,
                    "success_rate": None,
                    "sample_size": None,
                    "confidence": None,
                    "unique_caller_count": None,
                }
            )
        agent.update({"last_event_at": public_last_event_at, "is_stale": is_stale})
        agents.append(agent)
    return {"generated_at": generated_at, "agents": agents}


_AGENT_DIRECTORY_CACHE = TTLCache[dict[str, Any]](
    name="agent_directory",
    redis_key="teardrop:a2a:agent-directory",
    ttl_seconds_fn=lambda: _AGENT_DIRECTORY_TTL_SECONDS,
    loader=_load_agent_directory,
    serialize=json.dumps,
    deserialize=json.loads,
    stale_default={"generated_at": None, "agents": []},
)


async def get_agent_directory() -> dict[str, Any]:
    return await _AGENT_DIRECTORY_CACHE.get() or {"generated_at": None, "agents": []}


def _build_agent_cursor(agent: dict[str, Any], sort: str = "name", stale_filter: str = "all") -> str:
    sort_key: Any = agent["org_slug"]
    if sort == "reputation":
        sort_key = None
        raw_score = agent.get("reputation_score")
        if raw_score is not None and not isinstance(raw_score, bool):
            try:
                score = float(raw_score)
            except (TypeError, ValueError):
                score = None
            if score is not None and math.isfinite(score):
                sort_key = score
    raw = json.dumps(
        {"sort": sort, "key": sort_key, "org_slug": agent["org_slug"], "stale": stale_filter},
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_agent_cursor(cursor: str | None) -> tuple[str, Any, str, str] | None:
    if not cursor:
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
    except Exception:
        return None
    if not isinstance(data, dict):
        return None

    org_slug = data.get("org_slug")
    if not isinstance(org_slug, str) or not org_slug:
        return None

    sort = data.get("sort")
    if sort is None:
        return ("name", org_slug, org_slug, "all")
    if not isinstance(sort, str) or sort not in {"name", "reputation"}:
        return None
    if "key" not in data:
        return None

    sort_key = data["key"]
    if sort == "name":
        if not isinstance(sort_key, str) or not sort_key:
            return None
    elif sort_key is not None:
        if isinstance(sort_key, bool):
            return None
        try:
            sort_key = float(sort_key)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(sort_key):
            return None
    stale_filter = data.get("stale", "all")
    if not isinstance(stale_filter, str) or stale_filter not in {"all", "active", "stale"}:
        return None
    return (sort, sort_key, org_slug, stale_filter)
