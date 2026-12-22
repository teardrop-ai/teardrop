# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Session-grant registration and revocation routes."""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from web3 import Web3

from teardrop.config import get_settings
from teardrop.dependencies import require_auth
from teardrop.session_grants import (
    AuthorizationConflict,
    AuthorizationDestinationInvalid,
    AuthorizationExpiryInvalid,
    AuthorizationSignerMismatch,
    ExceedsPerTxCap,
    create_grant,
    get_grant,
    revoke_grant,
)
from teardrop.wallets import is_wallet_linked_to_org

logger = logging.getLogger(__name__)
router = APIRouter()

_GRANT_ERRORS = (
    ValueError,
    AuthorizationExpiryInvalid,
    AuthorizationSignerMismatch,
    AuthorizationDestinationInvalid,
    ExceedsPerTxCap,
)


def _checksum(value: str, field: str) -> str:
    try:
        return Web3.to_checksum_address(value.strip())
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"{field} must be a valid EVM address") from exc


class AuthorizationInput(BaseModel):
    nonce: str = Field(..., min_length=66, max_length=66)
    to_address: str
    value_usdc: int = Field(..., gt=0)
    valid_after: int = Field(..., ge=0)
    valid_before: int = Field(..., ge=0)
    signature: str = Field(..., min_length=132, max_length=132)

    @field_validator("to_address")
    @classmethod
    def _validate_to(cls, value: str) -> str:
        return _checksum(value, "to_address")


class CreateGrantRequest(BaseModel):
    owner_address: str
    chain_id: int
    destinations: list[str] = Field(..., min_length=1, max_length=64)
    per_tx_cap_usdc: int = Field(..., gt=0)
    rolling_24h_cap_usdc: int = Field(..., gt=0)
    expires_at: datetime
    authorizations: list[AuthorizationInput] = Field(default_factory=list)

    @field_validator("owner_address")
    @classmethod
    def _validate_owner(cls, value: str) -> str:
        return _checksum(value, "owner_address")

    @field_validator("destinations")
    @classmethod
    def _validate_destinations(cls, values: list[str]) -> list[str]:
        return [_checksum(value, "destination") for value in values]


class GrantResponse(BaseModel):
    id: str
    org_id: str
    owner_address: str
    chain_id: int
    chain_scope: str
    destinations: list[str]
    per_tx_cap_usdc: int
    rolling_24h_cap_usdc: int
    expires_at: str
    status: str
    authorization_count: int = 0


def _grant_response(grant, authorization_count: int = 0) -> JSONResponse:
    return JSONResponse(
        content={
            "id": grant.id,
            "org_id": grant.org_id,
            "owner_address": grant.owner_address,
            "chain_id": grant.chain_id,
            "chain_scope": get_settings().grant_chain_scope(grant.chain_id),
            "destinations": grant.destinations,
            "per_tx_cap_usdc": grant.per_tx_cap_usdc,
            "rolling_24h_cap_usdc": grant.rolling_24h_cap_usdc,
            "expires_at": grant.expires_at.isoformat(),
            "status": grant.status,
            "authorization_count": authorization_count,
        }
    )


@router.post(
    "/agent/signing/grants",
    tags=["Agent Signing"],
    response_model=GrantResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register_session_grant(
    body: CreateGrantRequest,
    payload: dict = Depends(require_auth),
) -> JSONResponse:
    """Register a session grant whose authorizations were signed by the caller's linked wallet."""
    org_id = payload.get("org_id")
    if not org_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No org_id in token")
    if not await is_wallet_linked_to_org(org_id, body.owner_address):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Owner wallet is not linked to this organization",
        )

    settings = get_settings()
    try:
        settings.grant_chain_scope(body.chain_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if len(body.authorizations) > settings.session_grant_max_authorizations:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"At most {settings.session_grant_max_authorizations} authorizations are allowed",
        )

    try:
        grant = await create_grant(
            org_id=org_id,
            owner_address=body.owner_address,
            chain_id=body.chain_id,
            destinations=body.destinations,
            per_tx_cap_usdc=body.per_tx_cap_usdc,
            rolling_24h_cap_usdc=body.rolling_24h_cap_usdc,
            expires_at=body.expires_at,
            authorizations=[auth.model_dump() for auth in body.authorizations],
        )
    except AuthorizationConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except _GRANT_ERRORS as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    response = _grant_response(grant, len(body.authorizations))
    response.status_code = status.HTTP_201_CREATED
    return response


@router.post(
    "/agent/signing/grants/{grant_id}/revoke",
    tags=["Agent Signing"],
    response_model=GrantResponse,
)
async def revoke_session_grant(
    grant_id: str,
    payload: dict = Depends(require_auth),
) -> JSONResponse:
    """Revoke an org-owned grant; pending authorizations become unusable."""
    org_id = payload.get("org_id")
    if not org_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No org_id in token")
    grant = await get_grant(grant_id, org_id)
    if grant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grant not found")
    await revoke_grant(grant_id, org_id)
    return _grant_response(grant.model_copy(update={"status": "revoked"}))
