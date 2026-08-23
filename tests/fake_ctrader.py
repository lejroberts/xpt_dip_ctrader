"""
A stand-in for CtSession, strict where the real broker is forgiving.

It refuses, loudly, the three things this codebase claims cannot happen:
  * an entry with no stop attached to the same request
  * a sell-to-open
  * a stop modification that loosens the stop

It also models the two cTrader facts that most easily go wrong in an adapter:
  * volume is in hundredths of an ounce, not lots
  * the broker does NOT report a position's floating P&L, so the adapter
    computes it — and marks a long at the bid, where it would actually close
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "src"))

from risk import OpenPosition, SymbolMeta        # noqa: E402
from xpt_dip import WARMUP                       # noqa: E402


class FakeCtError(RuntimeError):
    pass


class FakeCtSession:
    """Same surface as ct_session.CtSession, driven by a list of bars."""

    VOLUME_SCALE = 100.0        # volume units per ounce

    def __init__(self, bars, *, equity=100_000.0, spread=1.60,
                 is_live=False, sl_distance_points=0, account_id=41000002,
                 pairs_account_id=41000001, log=lambda m: None):
        self.bars = bars
        self.cursor = len(bars)
        self.symbol = "XPTUSD"
        self.dry_run = False
        self.log = log
        self._balance = equity
        self._spread = spread
        self._sl_points = sl_distance_points
        self.is_live = is_live
        self.account_id = account_id
        self.pairs_account_id = pairs_account_id
        self.positions = []
        self.closed = []
        self.sent = []              # every order request that got through
        self._next_id = 7_700_001
        self.token_refreshes = 0

    # -- harness ---------------------------------------------------------

    def advance(self, n=1):
        self.cursor = min(len(self.bars), self.cursor + n)

    @property
    def price(self):
        return self.bars[self.cursor - 1].c

    def mark_to_market(self):
        """Recompute floating P&L and fire any stop the bar's low touched."""
        bar = self.bars[self.cursor - 1]
        bid = self.price - self._spread / 2.0
        for p in list(self.positions):
            units = p.volume / self.VOLUME_SCALE
            p_new = OpenPosition(p.ticket, p.symbol, p.side, p.volume,
                                 p.open_price, p.open_time, p.stop,
                                 (bid - p.open_price) * units)
            self.positions[self.positions.index(p)] = p_new
            if p_new.stop and bar.l <= p_new.stop:
                profit = (p_new.stop - p_new.open_price) * units
                self.positions.remove(p_new)
                self._balance += profit
                self.closed.append({"ticket": p_new.ticket, "price": p_new.stop,
                                    "ts": bar.ts, "profit": profit,
                                    "reason": "stop"})

    # -- the adapter contract -------------------------------------------

    def connect(self):
        if self.is_live:
            raise FakeCtError(
                f"REFUSING TO RUN: the broker reports account {self.account_id} "
                "as LIVE. This bot trades demo only.")
        if self.account_id == self.pairs_account_id:
            raise FakeCtError(
                "REFUSING TO RUN: CT_ACCOUNT_ID is the same account as "
                "CT_PAIRS_ACCOUNT_ID.")
        return self

    def close(self):
        pass

    def maybe_refresh_token(self):
        self.token_refreshes += 1

    def equity(self):
        return self._balance + sum(p.profit for p in self.positions)

    def daily_pnl(self):
        return (sum(c["profit"] for c in self.closed)
                + sum(p.profit for p in self.positions))

    def symbol_meta(self):
        return SymbolMeta(
            name=self.symbol,
            contract_size=1.0 / self.VOLUME_SCALE,   # 0.01 oz per volume unit
            volume_step=100.0,                       # 1 oz
            volume_min=100.0,
            volume_max=1e9,
            digits=2,
            point=0.01,
            stops_level_points=self._sl_points,
        )

    def tick(self):
        mid = self.price
        half = self._spread / 2.0
        bid, ask = mid - half, mid + half
        return bid, ask, (ask - bid) / mid * 10_000.0

    def closed_h1_bars(self, count=200, minimum=None):
        floor = WARMUP + 5 if minimum is None else minimum
        window = self.bars[max(0, self.cursor - count):self.cursor]
        if len(window) <= floor:
            raise FakeCtError(
                f"insufficient H1 history: got {len(window)}, need > {floor}")
        return list(window)

    def our_positions(self):
        return list(self.positions)

    def foreign_positions(self):
        return []

    def buy_with_stop(self, volume, stop, tag="XPTDIP"):
        bid, ask, _ = self.tick()
        distance = ask - stop

        if not stop or distance <= 0:
            raise AssertionError(
                "fake_ctrader: an entry reached the broker without a usable "
                "stop. That must be impossible in this codebase.")
        relative = int(round(distance * 100_000))
        if relative <= 0:
            raise AssertionError("fake_ctrader: relativeStopLoss rounded to zero")

        units = int(round(volume))
        if units % 100 != 0:
            raise AssertionError(
                f"fake_ctrader: {units} units is not a whole number of ounces; "
                "the step was not respected")
        self.sent.append({"side": "BUY", "volume": units, "price": ask,
                          "relativeStopLoss": relative, "sl": stop, "label": tag})

        self._next_id += 1
        p = OpenPosition(self._next_id, self.symbol, "BUY", float(units),
                         ask, self.bars[self.cursor - 1].ts, stop, 0.0)
        self.positions.append(p)
        return p

    def sell_with_stop(self, *a, **kw):          # never called; here to catch it
        raise AssertionError("fake_ctrader: a sell-to-open was attempted. Long only.")

    def modify_stop(self, position, new_stop):
        if new_stop <= position.stop:
            return False
        self.sent.append({"side": "AMEND", "ticket": position.ticket,
                          "sl": new_stop, "was": position.stop})
        i = self.positions.index(position)
        self.positions[i] = OpenPosition(
            position.ticket, position.symbol, position.side, position.volume,
            position.open_price, position.open_time, new_stop, position.profit)
        return True

    def close_position(self, position, why):
        bid, _, _ = self.tick()
        units = position.volume / self.VOLUME_SCALE
        profit = (bid - position.open_price) * units
        if position in self.positions:
            self.positions.remove(position)
        self._balance += profit
        self.closed.append({"ticket": position.ticket, "price": bid,
                            "ts": self.bars[self.cursor - 1].ts,
                            "profit": profit, "reason": why})
        self.sent.append({"side": "CLOSE", "ticket": position.ticket,
                          "volume": position.volume, "why": why})
        return True

    def closing_deal(self, position_id):
        for c in self.closed:
            if c["ticket"] == position_id:
                return c["price"], c["ts"], c["profit"], c["reason"]
        return None, 0, None, "closed"
