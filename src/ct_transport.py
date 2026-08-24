"""
Compatibility layer: import from shared ctrader-connection library.

This file maintains backward compatibility with bot code that imports:
  from ct_transport import CtPipe, load_config, ...

Instead of modifying all bot code, we just re-export from the shared library.
"""

import sys

# Add ctrader-connection to path so we can import from it
sys.path.insert(0, '/opt/ctrader-connection')

# Re-export everything from the shared library
from src.ct_transport import (
    CtPipe,
    load_config,
    save_tokens,
    resolve_host,
    CtError,
    now_ms,
)

__all__ = [
    "CtPipe",
    "load_config",
    "save_tokens",
    "resolve_host",
    "CtError",
    "now_ms",
]
