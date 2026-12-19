# SPDX-License-Identifier: BUSL-1.1
# Copyright (c) 2026 Teardrop AI. All rights reserved.
"""Tool definitions package – auto-registers all tools with the registry."""

from __future__ import annotations

from tools.definitions.assess_counterparty_risk import TOOL as assess_counterparty_risk_tool
from tools.definitions.assess_market_resolution import TOOL as assess_market_resolution_tool
from tools.definitions.calculate import TOOL as calculate_tool
from tools.definitions.convert_currency import TOOL as convert_currency_tool
from tools.definitions.decode_transaction import TOOL as decode_transaction_tool
from tools.definitions.delegate_to_agent import TOOL as delegate_to_agent_tool
from tools.definitions.discover_agents import TOOL as discover_agents_tool
from tools.definitions.execute_usdc_payment import TOOL as execute_usdc_payment_tool
from tools.definitions.get_block import TOOL as get_block_tool
from tools.definitions.get_chain_metrics import TOOL as get_chain_metrics_tool
from tools.definitions.get_datetime import TOOL as get_datetime_tool
from tools.definitions.get_defi_positions import TOOL as get_defi_positions_tool
from tools.definitions.get_dex_quote import TOOL as get_dex_quote_tool
from tools.definitions.get_dex_volume import TOOL as get_dex_volume_tool
from tools.definitions.get_erc20_balance import TOOL as get_erc20_balance_tool
from tools.definitions.get_eth_balance import TOOL as get_eth_balance_tool
from tools.definitions.get_gas_price import TOOL as get_gas_price_tool
from tools.definitions.get_lending_rates import TOOL as get_lending_rates_tool
from tools.definitions.get_liquidation_risk import TOOL as get_liquidation_risk_tool
from tools.definitions.get_protocol_tvl import TOOL as get_protocol_tvl_tool
from tools.definitions.get_token_approvals import TOOL as get_token_approvals_tool
from tools.definitions.get_token_price import TOOL as get_token_price_tool
from tools.definitions.get_token_price_historical import TOOL as get_token_price_historical_tool
from tools.definitions.get_transaction import TOOL as get_transaction_tool
from tools.definitions.get_wallet_approvals import TOOL as get_wallet_approvals_tool
from tools.definitions.get_wallet_history import TOOL as get_wallet_history_tool
from tools.definitions.get_wallet_portfolio import TOOL as get_wallet_portfolio_tool
from tools.definitions.get_wallet_positions import TOOL as get_wallet_positions_tool
from tools.definitions.get_yield_rates import TOOL as get_yield_rates_tool
from tools.definitions.http_fetch import TOOL as http_fetch_tool
from tools.definitions.read_contract import TOOL as read_contract_tool
from tools.definitions.record_predictions import TOOL as record_predictions_tool
from tools.definitions.resolve_ens import TOOL as resolve_ens_tool
from tools.definitions.simulate_transaction import TOOL as simulate_transaction_tool
from tools.definitions.summarize_text import TOOL as count_text_stats_tool
from tools.definitions.token_safety_verdict import TOOL as token_safety_verdict_tool
from tools.definitions.validate_opportunity import TOOL as validate_opportunity_tool
from tools.definitions.web_search import TOOL as web_search_tool
from tools.registry import ToolRegistry

_ALL_TOOLS = [
    assess_counterparty_risk_tool,
    assess_market_resolution_tool,
    calculate_tool,
    convert_currency_tool,
    decode_transaction_tool,
    delegate_to_agent_tool,
    discover_agents_tool,
    execute_usdc_payment_tool,
    get_datetime_tool,
    get_block_tool,
    get_chain_metrics_tool,
    get_dex_quote_tool,
    get_dex_volume_tool,
    get_defi_positions_tool,
    get_gas_price_tool,
    get_lending_rates_tool,
    get_liquidation_risk_tool,
    get_token_approvals_tool,
    get_wallet_approvals_tool,
    get_token_price_tool,
    get_protocol_tvl_tool,
    get_token_price_historical_tool,
    get_yield_rates_tool,
    web_search_tool,
    count_text_stats_tool,
    http_fetch_tool,
    get_eth_balance_tool,
    get_erc20_balance_tool,
    get_transaction_tool,
    get_wallet_portfolio_tool,
    get_wallet_history_tool,
    get_wallet_positions_tool,
    read_contract_tool,
    record_predictions_tool,
    resolve_ens_tool,
    simulate_transaction_tool,
    token_safety_verdict_tool,
    validate_opportunity_tool,
]


def register_all(registry: ToolRegistry) -> None:
    """Register every tool definition with the given registry."""
    for tool in _ALL_TOOLS:
        registry.register(tool)
