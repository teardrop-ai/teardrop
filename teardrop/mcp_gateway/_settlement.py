# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Post-call settlement mixin for MCPGatewayMiddleware: credit debit or x402 settlement,
payment receipts, MCP outcome telemetry, and settlement recovery enqueue.

Static methods that name MCPGatewayMiddleware import it at call time because it subclasses this mixin.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone

from starlette.requests import Request
from starlette.responses import Response

from teardrop.config import get_settings
from teardrop.mcp_gateway._abuse import _record_unbilled_failure
from teardrop.mcp_gateway._payments import _MCP_PAYMENT_RESPONSE_META_KEY, _MPP_RECEIPT_META_KEY
from teardrop.mcp_gateway._transport import _listing_source_tag

logger = logging.getLogger(__name__)


class _SettlementMixin:
    """Post-call settlement for MCPGatewayMiddleware: credit debit or x402 settle, receipts, telemetry, recovery."""

    @staticmethod
    async def _attach_mpp_receipt(response: Response, request: Request) -> Response:
        """Add the spec receipt as ``result._meta["org.paymentauth/receipt"]`` and ``Payment-Receipt``."""
        from billing.mpp import encode_receipt

        chunks: list[bytes] = []
        async for chunk in response.body_iterator:  # type: ignore[attr-defined]
            chunks.append(chunk.encode("utf-8") if isinstance(chunk, str) else chunk)
        body = b"".join(chunks)
        receipt = {
            "status": "success",
            "method": "evm",
            "reference": request.state.x402_billing.tx_hash,
            "challengeId": getattr(request.state, "mcp_mpp_challenge_id", ""),
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        try:
            parsed = json.loads(body)
            result = parsed["result"]
            meta = result.get("_meta")
            result["_meta"] = {**(meta if isinstance(meta, dict) else {}), _MPP_RECEIPT_META_KEY: receipt}
            body = json.dumps(parsed).encode("utf-8")
        except Exception:
            # The payment already confirmed; a missing _meta receipt must not fail the call.
            logger.debug("MPP receipt not attached to result", exc_info=True)
        headers = {key: value for key, value in response.headers.items() if key.lower() != "content-length"}
        headers["Payment-Receipt"] = encode_receipt(receipt)
        return Response(content=body, status_code=response.status_code, headers=headers)

    @staticmethod
    async def _attach_payment_receipt(response: Response, billing) -> Response:  # noqa: ANN001
        """Add the x402 MCP ``x402/payment-response`` receipt to a settled tools/call result."""
        from x402.schemas import SettleResponse

        chunks: list[bytes] = []
        async for chunk in response.body_iterator:  # type: ignore[attr-defined]
            chunks.append(chunk.encode("utf-8") if isinstance(chunk, str) else chunk)
        body = b"".join(chunks)
        try:
            receipt = SettleResponse(
                success=True,
                transaction=billing.tx_hash or "",
                network=getattr(billing.payment_requirements, "network", ""),
                payer=billing.payer or None,
                amount=str(billing.amount_usdc),
            ).model_dump(by_alias=True, exclude_none=True)
            data = json.loads(body)
            result = data["result"]
            meta = result.get("_meta")
            result["_meta"] = {**(meta if isinstance(meta, dict) else {}), _MCP_PAYMENT_RESPONSE_META_KEY: receipt}
            body = json.dumps(data).encode("utf-8")
        except Exception:
            # Settlement already succeeded; a missing receipt must not fail the call.
            logger.debug("x402 MCP payment receipt not attached", exc_info=True)
        headers = {key: value for key, value in response.headers.items() if key.lower() != "content-length"}
        return Response(content=body, status_code=response.status_code, headers=headers)

    @staticmethod
    def _call_event_id(request: Request) -> str:
        event_id = getattr(request.state, "mcp_call_event_id", None)
        if not isinstance(event_id, str) or not event_id:
            event_id = str(uuid.uuid4())
            request.state.mcp_call_event_id = event_id
        return event_id

    @staticmethod
    async def _record_mcp_outcome(
        request: Request,
        org_id: str | None,
        tool_name: str,
        tool_cost: int,
        billing_method: str,
        settlement_status: str,
        settlement_tx: str = "",
    ) -> str:
        from billing.charges import record_charge
        from teardrop.mcp_gateway.middleware import MCPGatewayMiddleware
        from teardrop.usage import record_mcp_call_event

        event_id = MCPGatewayMiddleware._call_event_id(request)
        billing = getattr(request.state, "x402_billing", None)
        # On-chain rails (x402 and mpp) both carry a verified payer identity;
        # the credit rail never does.
        payer = getattr(billing, "payer", "") if billing_method in ("x402", "mpp") else ""
        if not isinstance(payer, str):
            payer = ""
        principal_id = getattr(request.state, "mcp_principal_id", "")
        asyncio.create_task(
            record_mcp_call_event(
                event_id,
                org_id or "",
                payer,
                tool_name,
                billing_method,
                tool_cost,
                settlement_status,
                settlement_tx,
            )
        )
        return await record_charge(
            source="mcp",
            invocation_id=event_id,
            org_id=org_id or "",
            principal_id=principal_id if isinstance(principal_id, str) else "",
            payer_address=payer,
            capability=tool_name,
            billing_method=billing_method,
            amount_usdc=tool_cost,
            status=settlement_status,
            settled_amount_usdc=tool_cost if settlement_status == "settled" else 0,
            settlement_tx=settlement_tx,
        )

    @staticmethod
    async def _enqueue_mcp_recovery(
        request: Request,
        org_id,
        tool_cost: int,
        billing_method: str,
        billing,
        principal_id: str | None = None,
        charge_id: str = "",
        earnings_allocations: list[dict] | None = None,
    ) -> None:
        """Enqueue a failed MCP settlement for asynchronous retry.

        The MCP gateway has no usage_event row, so the call event id anchors
        usage_event_id and run_id (``pending_settlements`` has no FK).
        ``earnings_allocations`` pay the marketplace author once a credit retry succeeds.
        """
        from billing.settlement import enqueue_failed_settlement
        from teardrop.mcp_gateway.middleware import MCPGatewayMiddleware

        payment_payload = None
        if billing is not None and getattr(billing, "payment_payload", None):
            payment_payload = str(billing.payment_payload)
        try:
            call_id = MCPGatewayMiddleware._call_event_id(request)
            await enqueue_failed_settlement(
                call_id,
                org_id or "",
                call_id,
                billing_method,
                tool_cost,
                payment_payload=payment_payload,
                principal_id=principal_id,
                charge_id=charge_id,
                earnings_allocations=earnings_allocations,
            )
        except Exception:
            logger.exception("Failed to enqueue MCP settlement recovery org=%s method=%s", org_id, billing_method)

    @staticmethod
    async def _mcp_earnings_allocations(tool_name: str, tool_cost: int, org_id) -> list[dict]:
        """Author earnings allocation for a billed marketplace MCP call (empty when none apply)."""
        if "/" not in tool_name or tool_cost <= 0:
            return []
        try:
            from marketplace import get_marketplace_tool_by_name

            tool_org_slug, actual_name = tool_name.split("/", 1)
            tool_row = await get_marketplace_tool_by_name(actual_name, tool_org_slug)
        except Exception:
            logger.debug("Failed to resolve MCP author earnings", exc_info=True)
            return []
        author_org_id = tool_row.get("org_id") if tool_row is not None else None
        if not author_org_id or str(author_org_id) == str(org_id or ""):
            return []
        return [
            {
                "author_org_id": str(author_org_id),
                "caller_org_id": org_id or "",
                "tool_name": actual_name,
                "total_cost_usdc": int(tool_cost),
            }
        ]

    async def _settle_billing(
        self,
        request: Request,
        pending: tuple,
        response: Response,
        *,
        execution_failed: bool = False,
    ) -> Response:
        """Post-response: debit credits or settle x402.

        Returns the (potentially body-replayed) response.  When
        ``execution_failed`` is True we skip both the credit debit and the
        on-chain settlement — subscribers must not be charged for failed
        tool executions.
        """
        org_id, tool_cost, tool_name, req_id = pending

        is_x402 = getattr(request.state, "x402_billing", None) is not None
        is_mpp = is_x402 and getattr(request.state.x402_billing, "billing_method", "x402") == "mpp"

        if is_mpp:
            # The transfer was final before execution, so the ledger records it as settled even when
            # the tool failed (there is nothing to withhold); the receipt goes out either way.
            mpp_billing = request.state.x402_billing
            await self._record_mcp_outcome(request, org_id, tool_name, tool_cost, "mpp", "settled", mpp_billing.tx_hash)
            response = await self._attach_mpp_receipt(response, request)
            if execution_failed:
                logger.info("mcp mpp execution failed after payment org=%s tool=%s", org_id, tool_name)
                return response
        elif execution_failed:
            logger.info("mcp settle skipped (execution failed) org=%s tool=%s", org_id, tool_name)
            await self._release_x402_reservation(request)
            await _record_unbilled_failure(request)
            return response
        elif is_x402:
            # Phase 3: on-chain settlement.
            from billing import settle_payment

            billing = request.state.x402_billing
            try:
                settled = await settle_payment(billing, actual_cost_usdc=tool_cost)
            except Exception:
                logger.warning("x402 MCP settlement failed", exc_info=True)
                settled = None

            if settled is None or not settled.settled:
                if settled is not None:
                    logger.warning("x402 MCP settlement rejected org=%s tool=%s error=%s", org_id, tool_name, settled.error)
                await self._record_mcp_outcome(request, org_id, tool_name, tool_cost, "x402", "failed")
                # Facilitator /verify does not prove funds, so an unsettled payment must not release the result.
                # The tool already ran unbilled (typical cause: unfunded wallet) — count it against the budget.
                await _record_unbilled_failure(request)
                return self._x402_settlement_failed(request, req_id)

            await self._record_mcp_outcome(
                request,
                org_id,
                tool_name,
                tool_cost,
                "x402",
                "settled",
                settled.tx_hash,
            )
            if settled.tx_hash:
                logger.info("x402 MCP settlement succeeded org=%s tool=%s tx_hash=%s", org_id, tool_name, settled.tx_hash)
            if not org_id:
                from teardrop.funnel_counters import SURFACE_X402_SETTLED_SRC_PREFIX, record_source_hit

                # Seeding and internal payers use untagged URLs, so they never reach a source partition.
                record_source_hit(SURFACE_X402_SETTLED_SRC_PREFIX, _listing_source_tag(request))
            if self._meta_payment(request) is not None:
                response = await self._attach_payment_receipt(response, settled)
            from billing import build_payment_response_headers

            response.headers.update(
                build_payment_response_headers(
                    tx_hash=settled.tx_hash,
                    network=getattr(settled.payment_requirements, "network", "") or get_settings().x402_network,
                    payer=settled.payer,
                    amount_usdc=settled.amount_usdc,
                )
            )
        else:
            # Phase 2: credit debit.
            from billing import debit_credit

            debited, _ = await debit_credit(
                org_id,
                tool_cost,
                reason=f"mcp:{tool_name}",
                principal_id=getattr(request.state, "mcp_principal_id", "") or None,
            )
            if not debited:
                logger.warning("MCP debit failed org=%s tool=%s", org_id, tool_name)
                charge_id = await self._record_mcp_outcome(request, org_id, tool_name, tool_cost, "credit", "failed")
                await self._enqueue_mcp_recovery(
                    request,
                    org_id,
                    tool_cost,
                    "credit",
                    None,
                    principal_id=getattr(request.state, "mcp_principal_id", "") or None,
                    charge_id=charge_id,
                    earnings_allocations=await self._mcp_earnings_allocations(tool_name, tool_cost, org_id),
                )
                return response
            await self._record_mcp_outcome(request, org_id, tool_name, tool_cost, "credit", "settled")

        # Record marketplace earnings (fire-and-forget).
        try:
            from marketplace import record_tool_call_earnings

            for allocation in await self._mcp_earnings_allocations(tool_name, tool_cost, org_id):
                asyncio.create_task(record_tool_call_earnings(**allocation))
        except Exception:
            logger.debug("Failed to record MCP author earnings", exc_info=True)

        try:
            from marketplace import record_marketplace_tool_usage_many

            asyncio.create_task(record_marketplace_tool_usage_many([tool_name]))
        except Exception:
            logger.debug("Failed to record MCP marketplace stats", exc_info=True)

        return response
