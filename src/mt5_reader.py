"""
mt5_reader.py — read-only MetaTrader 5: bars and quotes, no order API.

The MT5 counterpart to ct_reader.py, and it exists for the same reason: so
recorder.py can hold a live broker connection without `mt5_session` — which
contains every line of MT5 order code — appearing anywhere in its import graph.

Deliberately thin. `mt5_session.Mt5Session` is the full adapter; this is the
subset a process that must never trade is allowed to have.
"""
from __future__ import annotations

import os
import sys
from typing import List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mt5_transport import Mt5Error, materialise, open_terminal    # noqa: E402
from xpt_dip import Bar, WARMUP                                   # noqa: E402


class Mt5Reader:
    def __init__(self, symbol: str, log=print):
        self.symbol = symbol
        self.log = log
        self.mt5 = None

    def connect(self) -> "Mt5Reader":
        mt5 = open_terminal(self.log)
        if not mt5.initialize(**_init_kwargs()):
            raise Mt5Error(f"mt5.initialize failed: {mt5.last_error()}")
        info = mt5.account_info()
        if info is None:
            mt5.shutdown()
            raise Mt5Error("no account_info — is the terminal logged in?")
        if info.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO:
            mt5.shutdown()
            raise Mt5Error(f"REFUSING: account {info.login} is not a demo account.")
        if not mt5.symbol_select(self.symbol, True):
            mt5.shutdown()
            raise Mt5Error(f"symbol {self.symbol} could not be selected")
        self.mt5 = mt5
        self.log(f"connected read-only: demo {info.login} {info.server}")
        return self

    def close(self) -> None:
        if self.mt5 is not None:
            self.mt5.shutdown()
            self.mt5 = None

    def tick(self) -> Tuple[float, float, float]:
        t = self.mt5.symbol_info_tick(self.symbol)
        if t is None or not t.bid or not t.ask:
            raise Mt5Error(f"no tick for {self.symbol}")
        mid = (t.bid + t.ask) / 2.0
        return float(t.bid), float(t.ask), (t.ask - t.bid) / mid * 10_000.0

    def closed_h1_bars(self, count: int = 200,
                       minimum: Optional[int] = None) -> List[Bar]:
        mt5 = self.mt5
        floor = 1 if minimum is None else minimum
        rates = materialise(
            mt5.copy_rates_from_pos(self.symbol, mt5.TIMEFRAME_H1, 0, count + 1))
        if rates is None or len(rates) <= floor:
            raise Mt5Error(
                f"insufficient H1 history for {self.symbol}: "
                f"got {0 if rates is None else len(rates)}")
        return [Bar(int(r["time"]), float(r["open"]), float(r["high"]),
                    float(r["low"]), float(r["close"]))
                for r in rates[:-1]]


def _init_kwargs() -> dict:
    kwargs = {}
    terminal = os.environ.get("MT5_TERMINAL_PATH") or None
    if terminal:
        kwargs["path"] = terminal
    login = os.environ.get("MT5_LOGIN")
    password = os.environ.get("MT5_PASSWORD")
    server = os.environ.get("MT5_SERVER")
    if login and password and server:
        kwargs.update(login=int(login), password=password, server=server)
    return kwargs
