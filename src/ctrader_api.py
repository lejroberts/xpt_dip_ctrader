"""
Compatibility layer: import from shared ctrader-connection library.

This file maintains backward compatibility with pairs_ctrader.py which imports:
  import ctrader_api as API

Instead of modifying all bot code, we just re-export from the shared library.
"""

import sys

# Add ctrader-connection to path so we can import from it
sys.path.insert(0, '/opt/ctrader-connection')

# Re-export everything from the shared library
from src.ctrader_api import (
    build_client,
    extract,
    name_of,
    app_auth_req,
    account_list_req,
    account_auth_req,
    refresh_token_req,
    symbols_list_req,
    symbol_by_id_req,
    trendbars_req,
    subscribe_spots_req,
    decode_spot_event,
    reconcile_req,
    unrealized_pnl_req,
    expected_margin_req,
    decode_expected_margin,
    trader_req,
    market_order_req,
    close_position_req,
    decode_trendbars,
    money,
    position_view,
    volume_for_notional,
    min_notional_for_tolerance,
)

__all__ = [
    "build_client",
    "extract",
    "name_of",
    "app_auth_req",
    "account_list_req",
    "account_auth_req",
    "refresh_token_req",
    "symbols_list_req",
    "symbol_by_id_req",
    "trendbars_req",
    "subscribe_spots_req",
    "decode_spot_event",
    "reconcile_req",
    "unrealized_pnl_req",
    "expected_margin_req",
    "decode_expected_margin",
    "trader_req",
    "market_order_req",
    "close_position_req",
    "decode_trendbars",
    "money",
    "position_view",
    "volume_for_notional",
    "min_notional_for_tolerance",
]
