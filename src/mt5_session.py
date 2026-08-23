"""
mt5_session.py — the broker adapter. Everything that knows what MetaTrader 5 is
lives in this file and nowhere else.

Responsibilities, in order of importance:
  1. Refuse to run on anything that is not a DEMO account.
  2. Read symbol metadata from the broker, every time. Never from a table.
  3. Turn MT5 structures into the plain dataclasses in risk.py.
  4. Send orders with the stop attached to the same request.

Credentials come from environment variables loaded out of config.env, which is
git-ignored. This file never prints, logs, or stores a password.

How the terminal is reached — natively on Windows, or over the Wine bridge on
Linux — is decided in mt5_transport.py and is invisible here. This file works
the same either way.
"""
from __future__ import annotations

import datetime as dt
import os
import sys
from typing import List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mt5_transport import (                        # noqa: E402,F401
    Mt5Error, load_config, materialise, open_terminal,
)
from risk import OpenPosition, SymbolMeta          # noqa: E402
from xpt_dip import Bar, WARMUP                    # noqa: E402

MAGIC = 990177        # tags our orders. Distinct from the pairs bot's 770077.
COMMENT = "XPTDIP"    # our label. Never reuse PAIRSZ.


# ---------------------------------------------------------------- session

class Mt5Session:
    """Context manager around a connected, demo-verified MT5 terminal."""

    def __init__(self, symbol: str, dry_run: bool = True, log=print):
        self.symbol = symbol
        self.dry_run = dry_run
        self.log = log
        self.mt5 = None
        self.account = None
        self.remote = False        # True when reached over the Wine bridge

    # -- lifecycle ------------------------------------------------------

    def __enter__(self) -> "Mt5Session":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def connect(self) -> "Mt5Session":
        mt5 = open_terminal(self.log)
        self.remote = getattr(mt5, "_xpt_remote", False)

        login = os.environ.get("MT5_LOGIN")
        password = os.environ.get("MT5_PASSWORD")
        server = os.environ.get("MT5_SERVER")
        terminal = os.environ.get("MT5_TERMINAL_PATH") or None

        kwargs = {}
        if terminal:
            kwargs["path"] = terminal
        if login and password and server:
            kwargs.update(login=int(login), password=password, server=server)

        if not mt5.initialize(**kwargs):
            raise Mt5Error(f"mt5.initialize failed: {mt5.last_error()}")

        info = mt5.account_info()
        if info is None:
            mt5.shutdown()
            raise Mt5Error("no account_info — is the terminal logged in?")

        # ------------------------- HARD DEMO GUARD -------------------------
        # Not a config flag. Not overridable. Going live is a deliberate code
        # change reviewed by a human, not a value in a file.
        if info.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO:
            mode = {0: "DEMO", 1: "CONTEST", 2: "REAL"}.get(info.trade_mode, "?")
            mt5.shutdown()
            raise Mt5Error(
                f"REFUSING TO RUN: account {info.login} on {info.server} is a "
                f"{mode} account (trade_mode={info.trade_mode}). This bot only "
                "trades demo."
            )

        expected = os.environ.get("MT5_EXPECTED_LOGIN")
        if expected and str(info.login) != str(expected).strip():
            mt5.shutdown()
            raise Mt5Error(
                f"REFUSING TO RUN: connected to account {info.login} but "
                f"MT5_EXPECTED_LOGIN is {expected}. Wrong terminal or wrong profile."
            )

        self.mt5 = mt5
        self.account = info
        self.log(
            f"connected  demo {info.login}  {info.server}  "
            f"balance={info.balance:.2f} equity={info.equity:.2f} "
            f"currency={info.currency}  mode={'DRY-RUN' if self.dry_run else 'LIVE-DEMO'}"
        )

        if not mt5.symbol_select(self.symbol, True):
            mt5.shutdown()
            raise Mt5Error(
                f"symbol {self.symbol} could not be selected. Check the exact "
                "name in Market Watch — some IC Markets servers suffix it "
                '(set XPT_SYMBOL in config.env, e.g. "XPTUSD.a").'
            )
        return self

    def close(self) -> None:
        if self.mt5 is not None:
            self.mt5.shutdown()
            self.mt5 = None

    # -- account --------------------------------------------------------

    def equity(self) -> float:
        info = self.mt5.account_info()
        if info is None:
            raise Mt5Error("account_info returned None mid-session")
        return float(info.equity)

    def daily_pnl(self) -> float:
        """Realised + floating, today, for our magic only. Other strategies on the
        same account are none of this bot's business."""
        mt5 = self.mt5
        now = dt.datetime.now()
        start = dt.datetime(now.year, now.month, now.day)
        deals = materialise(
            mt5.history_deals_get(start, now + dt.timedelta(minutes=1))) or []
        realised = sum(d.profit + d.commission + d.swap
                       for d in deals if d.magic == MAGIC)
        floating = sum(p.profit + p.swap
                       for p in (materialise(mt5.positions_get()) or [])
                       if p.magic == MAGIC)
        return float(realised + floating)

    # -- symbol ---------------------------------------------------------

    def symbol_meta(self) -> SymbolMeta:
        info = self.mt5.symbol_info(self.symbol)
        if info is None:
            raise Mt5Error(f"symbol_info({self.symbol}) returned None")
        return SymbolMeta(
            name=info.name,
            contract_size=float(info.trade_contract_size),
            volume_step=float(info.volume_step),
            volume_min=float(info.volume_min),
            volume_max=float(info.volume_max),
            digits=int(info.digits),
            point=float(info.point),
            stops_level_points=int(getattr(info, "trade_stops_level", 0) or 0),
            freeze_level_points=int(getattr(info, "trade_freeze_level", 0) or 0),
        )

    def tick(self) -> Tuple[float, float, float]:
        """(bid, ask, spread in basis points of mid)."""
        t = self.mt5.symbol_info_tick(self.symbol)
        if t is None or not t.bid or not t.ask:
            raise Mt5Error(f"no tick for {self.symbol}: {self.mt5.last_error()}")
        mid = (t.bid + t.ask) / 2.0
        return float(t.bid), float(t.ask), (t.ask - t.bid) / mid * 10_000.0

    def _filling_mode(self):
        """IOC is not universally supported. Ask the symbol what it accepts.

        Sending an unsupported filling mode is retcode 10030 and looks like a
        mysterious rejection, so resolve it once rather than guessing.
        """
        mt5 = self.mt5
        info = self.mt5.symbol_info(self.symbol)
        mask = int(getattr(info, "filling_mode", 0) or 0)
        if mask & getattr(mt5, "SYMBOL_FILLING_FOK", 1):
            return mt5.ORDER_FILLING_FOK
        if mask & getattr(mt5, "SYMBOL_FILLING_IOC", 2):
            return mt5.ORDER_FILLING_IOC
        return mt5.ORDER_FILLING_RETURN

    # -- bars -----------------------------------------------------------

    def closed_h1_bars(self, count: int = 200, minimum: Optional[int] = None) -> List[Bar]:
        """The last `count` CLOSED hourly bars, oldest first.

        MT5 returns the forming bar at the end of the array. It is dropped here.
        Every decision in this system is made on a closed bar; nothing downstream
        needs to know that rule because the forming bar never reaches it.

        `count` is what we ask for; `minimum` is what we refuse to run without.
        A freshly added symbol, or a terminal that has not finished syncing
        history, legitimately returns fewer than `count` — that is a reason to
        wait, not to raise. Fewer than the rule's warm-up is a real failure.

        Bar timestamps are broker server time, not UTC. That is fine: the rule
        uses bar ordering only, never a wall-clock hour. Do not "correct" them.
        """
        mt5 = self.mt5
        floor = WARMUP + 5 if minimum is None else minimum
        rates = materialise(
            mt5.copy_rates_from_pos(self.symbol, mt5.TIMEFRAME_H1, 0, count + 1))
        if rates is None or len(rates) <= floor:
            raise Mt5Error(
                f"insufficient H1 history for {self.symbol}: "
                f"got {0 if rates is None else len(rates)}, need more than "
                f"{floor} ({mt5.last_error()})"
            )
        return [Bar(int(r["time"]), float(r["open"]), float(r["high"]),
                    float(r["low"]), float(r["close"]))
                for r in rates[:-1]]

    # -- positions ------------------------------------------------------

    def our_positions(self) -> List[OpenPosition]:
        out = []
        for p in (materialise(self.mt5.positions_get(symbol=self.symbol)) or []):
            if p.magic != MAGIC:
                continue
            out.append(OpenPosition(
                ticket=int(p.ticket),
                symbol=p.symbol,
                side="BUY" if p.type == self.mt5.ORDER_TYPE_BUY else "SELL",
                volume=float(p.volume),
                open_price=float(p.price_open),
                open_time=int(p.time),
                stop=float(p.sl),
                profit=float(p.profit) + float(p.swap),
            ))
        return out

    def foreign_positions(self) -> List[str]:
        """Positions on our symbol that are NOT ours. Reported, never touched."""
        return [f"#{p.ticket} magic={p.magic} vol={p.volume}"
                for p in (materialise(self.mt5.positions_get(symbol=self.symbol)) or [])
                if p.magic != MAGIC]

    # -- orders ---------------------------------------------------------

    def buy_with_stop(self, volume: float, stop: float, tag: str = COMMENT):
        """Market buy with the stop-loss in the SAME request.

        There is no code path in this repository that sends an entry and then
        attaches a stop afterwards. In Leon's own trade history the stop went on
        a median of 75 minutes late; once, 10.1 hours late; once, never.
        """
        mt5 = self.mt5
        bid, ask, spread_bp = self.tick()
        meta = self.symbol_meta()
        stop = round(stop, meta.digits)

        if not stop or stop >= ask:
            raise Mt5Error(f"refusing to send: stop {stop} not below ask {ask}")

        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": self.symbol,
            "volume": float(volume),
            "type": mt5.ORDER_TYPE_BUY,
            "price": ask,
            "sl": stop,                       # <-- attached here, not later
            "deviation": int(os.environ.get("XPT_DEVIATION", "30")),
            "magic": MAGIC,
            "comment": tag,
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._filling_mode(),
        }

        if self.dry_run:
            self.log(f"DRY-RUN  would BUY {volume} {self.symbol} @~{ask:.2f} "
                     f"sl={stop:.2f} spread={spread_bp:.1f}bp")
            return None

        check = mt5.order_check(request)
        if check is not None and check.retcode != 0 and check.retcode != mt5.TRADE_RETCODE_DONE:
            self.log(f"order_check retcode={check.retcode} {check.comment} "
                     f"margin_free_after={getattr(check, 'margin_free', 'n/a')}")

        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            code = "None" if result is None else result.retcode
            note = "" if result is None else result.comment
            raise Mt5Error(f"BUY rejected retcode={code} {note}")

        self.log(f"FILLED BUY {result.volume} {self.symbol} @ {result.price:.2f} "
                 f"sl={stop:.2f} ticket={result.order} spread={spread_bp:.1f}bp")
        return result

    def modify_stop(self, position: OpenPosition, new_stop: float) -> bool:
        """Ratchet the stop. Caller is responsible for having applied
        RiskGate.ratchet first; this asserts it again anyway."""
        mt5 = self.mt5
        meta = self.symbol_meta()
        new_stop = round(new_stop, meta.digits)
        if position.side == "BUY" and new_stop <= position.stop:
            return False
        if position.side == "SELL" and position.stop and new_stop >= position.stop:
            return False

        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "symbol": self.symbol,
            "position": position.ticket,
            "sl": new_stop,
            "tp": 0.0,
        }
        if self.dry_run:
            self.log(f"DRY-RUN  would raise stop {position.stop:.2f} -> {new_stop:.2f}")
            return True
        r = mt5.order_send(request)
        if r is None or r.retcode != mt5.TRADE_RETCODE_DONE:
            self.log(f"STOP MODIFY REJECTED retcode="
                     f"{'None' if r is None else r.retcode} "
                     f"{'' if r is None else r.comment}")
            return False
        self.log(f"stop raised {position.stop:.2f} -> {new_stop:.2f} "
                 f"(ticket {position.ticket})")
        return True

    def close_position(self, position: OpenPosition, why: str):
        mt5 = self.mt5
        bid, ask, spread_bp = self.tick()
        is_buy_to_close = position.side == "SELL"
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": self.symbol,
            "volume": position.volume,
            "type": mt5.ORDER_TYPE_BUY if is_buy_to_close else mt5.ORDER_TYPE_SELL,
            "position": position.ticket,
            "price": ask if is_buy_to_close else bid,
            "deviation": int(os.environ.get("XPT_DEVIATION", "30")),
            "magic": MAGIC,
            "comment": f"{COMMENT}:{why}"[:31],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._filling_mode(),
        }
        if self.dry_run:
            self.log(f"DRY-RUN  would CLOSE {position.volume} {self.symbol} "
                     f"ticket {position.ticket} ({why})")
            return None
        r = mt5.order_send(request)
        if r is None or r.retcode != mt5.TRADE_RETCODE_DONE:
            self.log(f"CLOSE REJECTED ticket={position.ticket} retcode="
                     f"{'None' if r is None else r.retcode} "
                     f"{'' if r is None else r.comment}")
            return None
        self.log(f"CLOSED {position.volume} {self.symbol} @ {r.price:.2f} "
                 f"({why}) spread={spread_bp:.1f}bp")
        return r


def _mt5_closing_deal(self, position_id: int):
    """(exit_price, exit_ts, profit, reason) for a position that has gone.
    Part of the broker contract in broker.py — ct_session has the same method."""
    deals = materialise(self.mt5.history_deals_get(position=position_id)) or []
    closers = [d for d in deals if d.entry == self.mt5.DEAL_ENTRY_OUT]
    if not closers:
        return None, 0, None, "closed"
    d = closers[-1]
    profit = float(d.profit) + float(d.commission) + float(d.swap)
    reason = (d.comment or "").split(":")[-1] or "stop"
    return float(d.price), int(d.time), profit, reason


def _mt5_verify_volume_scale(self):
    """Same independent check as ct_session: ask the broker what margin it wants
    for a probe volume and compare it with what we think that volume is worth.
    Nothing inside our own arithmetic can catch a wrong contract size, because
    sizing divides by it and every sanity check multiplies by it."""
    meta = self.symbol_meta()
    bid, ask, _ = self.tick()
    probe = max(meta.volume_min, meta.volume_step)
    broker_margin = self.mt5.order_calc_margin(
        self.mt5.ORDER_TYPE_BUY, self.symbol, probe, ask)
    our_notional = ask * meta.contract_size * probe
    info = self.mt5.account_info()
    leverage = float(getattr(info, "leverage", 0) or 0)
    if not broker_margin or leverage <= 0:
        return (f"probe {probe} lots: broker margin {broker_margin}, our "
                f"notional {our_notional:,.2f} — could not verify, check by hand")
    ours = our_notional / leverage
    ratio = ours / broker_margin
    summary = (f"probe {probe} lots ({probe * meta.contract_size:g} oz): we think "
               f"{our_notional:,.2f} notional -> {ours:,.2f} margin at "
               f"1:{leverage:.0f}; broker wants {broker_margin:,.2f} "
               f"(ratio {ratio:.2f})")
    if not (0.1 <= ratio <= 10.0):
        raise Mt5Error(
            "REFUSING TO RUN: the contract size does not agree with the broker. "
            f"{summary}.")
    return summary


Mt5Session.verify_volume_scale = _mt5_verify_volume_scale
Mt5Session.closing_deal = _mt5_closing_deal
# MT5 authenticates with a password each session; there is no token to refresh.
Mt5Session.maybe_refresh_token = lambda self: None


def bar_index_at_or_before(bars: Sequence[Bar], ts: int) -> Optional[int]:
    """Index of the last bar that opened at or before `ts`. Used to recover the
    entry bar of a position we found on the broker after a restart."""
    idx = None
    for i, b in enumerate(bars):
        if b.ts <= ts:
            idx = i
        else:
            break
    return idx
