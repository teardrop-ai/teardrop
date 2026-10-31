# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""HTTP helpers shared by public discovery documents: base URL, cache headers, weak ETags."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi import Request, status
from fastapi.responses import JSONResponse, Response

from teardrop._meta import APP_VERSION
from teardrop.public_url import public_base_url


def _public_base_url(request: Request, current_settings) -> str:
    return public_base_url(request, current_settings)


def _discovery_headers(*, cache_seconds: int, etag: str | None = None) -> dict[str, str]:
    headers = {
        "Cache-Control": f"public, max-age={cache_seconds}",
        "Vary": "Host, X-Forwarded-Host, X-Forwarded-Proto",
    }
    if etag:
        headers["ETag"] = etag
    return headers


def _build_weak_etag(content: Any) -> str:
    serialized = json.dumps(content, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]
    return f'W/"{APP_VERSION}-{digest}"'


def _etag_matches(request: Request, etag: str) -> bool:
    if_none_match = request.headers.get("if-none-match", "")
    if not if_none_match:
        return False
    candidates = {item.strip() for item in if_none_match.split(",")}
    return "*" in candidates or etag in candidates


def _json_discovery_response(request: Request, content: dict[str, Any], *, cache_seconds: int = 300) -> Response:
    etag = _build_weak_etag(content)
    headers = _discovery_headers(cache_seconds=cache_seconds, etag=etag)
    if _etag_matches(request, etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return JSONResponse(content=content, headers=headers)
