"""
Compatibility layer: import from shared ctrader-connection library.

This file maintains backward compatibility with pairs_ctrader.py which imports:
  import ctrader_api as API
  from ct_transport import ...

Instead of modifying all bot code, we just re-export from the shared library.
"""

import sys
import os

# Add ctrader-connection to path so we can import from it
sys.path.insert(0, '/opt/ctrader-connection')

# Re-export everything from the shared library
from src.ct_transport import (
    CtPipe,
    load_config,
    save_tokens,
    resolve_host,
    CtError,
)

from src.ctrader_api import (
    extract,
    name_of,
    build_client,
    keep_reactor_alive,
    ApiError,
    app_auth_req,
    account_auth_req,
    trader_req,
    refresh_token_req,
)

from src.ctrader_api import send, close, is_connected

__all__ = [
    "CtPipe",
    "load_config",
    "save_tokens",
    "resolve_host",
    "CtError",
    "extract",
    "name_of",
    "build_client",
    "keep_reactor_alive",
    "ApiError",
    "app_auth_req",
    "account_auth_req",
    "trader_req",
    "refresh_token_req",
    "send",
    "close",
    "is_connected",
]
