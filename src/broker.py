"""
broker.py — the adapter contract, and the one place that decides which adapter.

The bot talks to a broker through exactly these methods. Two adapters implement
them: `ct_session.CtSession` (cTrader Open API — a plain TCP socket, runs
anywhere) and `mt5_session.Mt5Session` (MetaTrader 5, natively on Windows or
over the Wine bridge). Neither the rule, the risk gate, the bot loop nor any of
the offline tests can tell which is in use.

    connect() / close()
    equity()                 -> float, account currency
    daily_pnl()              -> float, realised + floating today, OUR label only
    symbol_meta()            -> risk.SymbolMeta, read from the broker every time
    tick()                   -> (bid, ask, spread_bp), and raises if stale
    closed_h1_bars(n, min)   -> [xpt_dip.Bar], oldest first, forming bar dropped
    our_positions()          -> [risk.OpenPosition]
    foreign_positions()      -> [str] for reporting; never touched
    buy_with_stop(vol, stop) -> the stop travels in the SAME request
    modify_stop(pos, stop)   -> ratchet only
    close_position(pos, why)
    maybe_refresh_token()    -> no-op where the broker has no token to refresh

`volume` is whatever the broker denominates orders in — lots on MT5, hundredths
of an ounce on cTrader — and `SymbolMeta.contract_size` is the asset amount per
one of those units. Sizing arithmetic is therefore identical across both, and
RiskGate's NOTIONAL_ABSURD refusal catches a wrong scale before it reaches a
broker rather than after.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


class BrokerError(RuntimeError):
    """Base for every adapter's error type, so callers can catch one thing."""


def broker_name() -> str:
    return os.environ.get("XPT_BROKER", "ctrader").strip().lower()


def open_broker(symbol: str, dry_run: bool = True, log=print):
    """Return a connected adapter. Raises BrokerError-compatible exceptions."""
    name = broker_name()

    if name == "ctrader":
        from ct_session import CtSession
        session = CtSession(symbol, dry_run=dry_run, log=log)
        session.connect()
        return session

    if name == "mt5":
        from mt5_session import Mt5Session
        session = Mt5Session(symbol, dry_run=dry_run, log=log)
        session.connect()
        if not hasattr(session, "maybe_refresh_token"):
            session.maybe_refresh_token = lambda: None
        return session

    raise ValueError(
        f"XPT_BROKER={name!r}; expected 'ctrader' or 'mt5'")


def broker_errors():
    """The exception types worth catching in the loop, for whichever adapter is
    configured. Imported lazily so a missing optional dependency for the broker
    you are NOT using never breaks the one you are."""
    errors = []
    name = broker_name()
    if name == "ctrader":
        try:
            from ct_transport import CtError
            errors.append(CtError)
        except ImportError:
            pass
    if name == "mt5":
        try:
            from mt5_transport import Mt5Error
            errors.append(Mt5Error)
        except ImportError:
            pass
    return tuple(errors) or (RuntimeError,)


def load_config(path=None) -> None:
    """Both adapters read the same config.env; either loader will do."""
    from ct_transport import load_config as _load
    _load(path)


def bar_index_at_or_before(bars, ts):
    """Index of the last bar that opened at or before `ts`. Used to recover the
    entry bar of a position found on the broker after a restart — the broker is
    the source of truth for position state, never our own state file."""
    idx = None
    for i, b in enumerate(bars):
        if b.ts <= ts:
            idx = i
        else:
            break
    return idx
