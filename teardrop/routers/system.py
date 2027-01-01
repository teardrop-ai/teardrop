# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""System routes: root redirect, health probe, and JWKS."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse, RedirectResponse

from shared.db_pool import PgPool
from teardrop._meta import APP_VERSION
from teardrop.cache import get_redis
from teardrop.config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

router = APIRouter()


# ─── Health & Ops ─────────────────────────────────────────────────────────


@router.get("/", include_in_schema=False)
async def root() -> RedirectResponse:
    return RedirectResponse(url="/docs")


@router.get("/health", tags=["System"])
async def health_check(request: Request) -> JSONResponse:
    """Liveness probe – returns service status, version, and DB connectivity."""
    if settings.health_check_db:
        pool: PgPool | None = getattr(request.app.state, "pool", None)
        if pool is not None:
            try:
                await pool.execute("SELECT 1")
                postgres = "ok"
            except Exception:
                return JSONResponse(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    content={
                        "status": "degraded",
                        "service": "teardrop",
                        "version": APP_VERSION,
                        "environment": settings.app_env,
                        "postgres": "error",
                    },
                )
        else:
            postgres = "starting"
    else:
        postgres = "skipped"

    # Redis status.
    redis = get_redis()
    if redis is not None:
        try:
            await redis.ping()
            redis_status = "ok"
        except Exception:
            redis_status = "error"
    else:
        redis_status = "disabled"

    overall = "ok" if postgres in ("ok", "skipped") and redis_status != "error" else "degraded"
    return JSONResponse(
        content={
            "status": overall,
            "service": "teardrop",
            "version": APP_VERSION,
            "environment": settings.app_env,
            "postgres": postgres,
            "redis": redis_status,
        }
        # ─── JWKS & x402 Discovery ────────────────────────────────────────────────
    )


@router.get("/.well-known/jwks.json", tags=["System"])
async def jwks() -> JSONResponse:
    """Expose the RS256 public key in JWKS format for external JWT verification."""
    import base64

    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    pub = load_pem_public_key(settings.jwt_public_key.encode())
    nums = pub.public_numbers()  # type: ignore[union-attr]

    def _b64url(n: int) -> str:
        length = (n.bit_length() + 7) // 8
        return base64.urlsafe_b64encode(n.to_bytes(length, "big")).rstrip(b"=").decode()

    return JSONResponse(
        content={
            "keys": [
                {
                    "kty": "RSA",
                    "use": "sig",
                    "alg": "RS256",
                    "kid": "teardrop-rs256",
                    "n": _b64url(nums.n),
                    "e": _b64url(nums.e),
                }
            ],
        }
        # ─── A2A Agent Card ───────────────────────────────────────────────────────
    )
