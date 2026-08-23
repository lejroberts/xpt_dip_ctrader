"""
A stand-in for the MetaTrader5 package, good enough to drive the whole bot loop
offline. Its purpose is to let the entry/exit/trailing logic be tested on Linux,
before it is ever pointed at a broker.

It is deliberately strict where the real terminal is forgiving:
  * order_send REJECTS a market buy whose request has no 'sl' key.
  * order_send REJECTS an unsupported filling mode.
  * order_send REJECTS a stop on the wrong side of the price.
Those are the three ways the real thing silently does the wrong thing, so the
fake refuses to let them pass unnoticed.
"""
from __future__ import annotations

import types


class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FakeMT5(types.SimpleNamespace):
    # ---- constants the bot references
    ACCOUNT_TRADE_MODE_DEMO = 0
    ACCOUNT_TRADE_MODE_CONTEST = 1
    ACCOUNT_TRADE_MODE_REAL = 2
    TIMEFRAME_H1 = 16385
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_TIME_GTC = 0
    ORDER_FILLING_FOK = 0
    ORDER_FILLING_IOC = 1
    ORDER_FILLING_RETURN = 2
    SYMBOL_FILLING_FOK = 1
    SYMBOL_FILLING_IOC = 2
    TRADE_RETCODE_DONE = 10009
    TRADE_RETCODE_INVALID_STOPS = 10016
    TRADE_RETCODE_INVALID_FILL = 10030
    DEAL_ENTRY_IN = 0
    DEAL_ENTRY_OUT = 1

    def __init__(self, bars, *, trade_mode=0, login=52310099,
                 contract_size=100.0, spread=1.60, stops_level=0,
                 filling_mask=2, equity=100_000.0):
        super().__init__()
        self.bars = bars                # list of xpt_dip.Bar, oldest first
        self.cursor = len(bars)         # how many bars are "visible" so far
        self._trade_mode = trade_mode
        self._login = login
        self._contract = contract_size
        self._spread = spread
        self._stops_level = stops_level
        self._filling = filling_mask
        self._equity = equity
        self.positions = []
        self.deals = []
        self.sent = []                  # every request that reached order_send
        self.rejected = []
        self._ticket = 5_000_000
        self.shutdown_called = 0

    # ---- clock ---------------------------------------------------------
    def advance(self, n=1):
        self.cursor = min(len(self.bars), self.cursor + n)

    @property
    def price(self):
        return self.bars[self.cursor - 1].c

    # ---- terminal ------------------------------------------------------
    def initialize(self, **kw):
        return True

    def shutdown(self):
        self.shutdown_called += 1

    def last_error(self):
        return (0, "ok")

    def account_info(self):
        floating = sum(p.profit for p in self.positions)
        return _Obj(login=self._login, server="ICMarketsSC-Demo",
                    trade_mode=self._trade_mode, balance=self._equity,
                    equity=self._equity + floating, currency="USD")

    def symbol_select(self, s, enable=True):
        return True

    def symbol_info(self, s):
        return _Obj(name=s, trade_contract_size=self._contract, volume_step=0.01,
                    volume_min=0.01, volume_max=50.0, digits=2, point=0.01,
                    trade_stops_level=self._stops_level, trade_freeze_level=0,
                    filling_mode=self._filling, visible=True)

    def symbol_info_tick(self, s):
        mid = self.price
        half = self._spread / 2.0
        return _Obj(bid=mid - half, ask=mid + half, time=self.bars[self.cursor - 1].ts)

    def copy_rates_from_pos(self, s, tf, start, count):
        window = self.bars[max(0, self.cursor - count):self.cursor]
        return [{"time": b.ts, "open": b.o, "high": b.h, "low": b.l,
                 "close": b.c, "tick_volume": 100, "spread": 16}
                for b in window]

    # ---- positions -----------------------------------------------------
    def positions_get(self, symbol=None):
        return [p for p in self.positions
                if symbol is None or p.symbol == symbol]

    def history_deals_get(self, *args, position=None, **kw):
        if position is not None:
            return [d for d in self.deals if d.position_id == position]
        return list(self.deals)

    # ---- trading -------------------------------------------------------
    def order_check(self, req):
        return _Obj(retcode=0, comment="ok", margin_free=self._equity)

    def order_send(self, req):
        self.sent.append(dict(req))
        action = req.get("action")

        if action == self.TRADE_ACTION_SLTP:
            for p in self.positions:
                if p.ticket == req["position"]:
                    p.sl = req["sl"]
                    return _Obj(retcode=self.TRADE_RETCODE_DONE, comment="ok",
                                price=p.price_open, volume=p.volume, order=p.ticket)
            return _Obj(retcode=10013, comment="no such position", price=0,
                        volume=0, order=0)

        if req.get("type_filling") not in (self.ORDER_FILLING_FOK,
                                           self.ORDER_FILLING_IOC,
                                           self.ORDER_FILLING_RETURN):
            self.rejected.append(("filling", dict(req)))
            return _Obj(retcode=self.TRADE_RETCODE_INVALID_FILL,
                        comment="unsupported filling mode", price=0, volume=0, order=0)

        closing = req.get("position") is not None
        if closing:
            pos = next((p for p in self.positions if p.ticket == req["position"]), None)
            if pos is None:
                return _Obj(retcode=10013, comment="gone", price=0, volume=0, order=0)
            px = req["price"]
            profit = (px - pos.price_open) * pos.volume * self._contract
            self.positions.remove(pos)
            self.deals.append(_Obj(position_id=pos.ticket, entry=self.DEAL_ENTRY_OUT,
                                   price=px, profit=profit, commission=0.0, swap=0.0,
                                   time=self.bars[self.cursor - 1].ts,
                                   magic=req.get("magic", 0),
                                   comment=req.get("comment", "")))
            self._equity += profit
            return _Obj(retcode=self.TRADE_RETCODE_DONE, comment="ok", price=px,
                        volume=pos.volume, order=pos.ticket)

        # ---- opening: the checks that matter ----
        sl = req.get("sl")
        if not sl:
            self.rejected.append(("no-stop", dict(req)))
            raise AssertionError(
                "fake_mt5: an entry reached order_send with no stop attached. "
                "That must be impossible in this codebase.")
        if req["type"] == self.ORDER_TYPE_BUY and sl >= req["price"]:
            self.rejected.append(("bad-stop", dict(req)))
            return _Obj(retcode=self.TRADE_RETCODE_INVALID_STOPS,
                        comment="invalid stops", price=0, volume=0, order=0)
        if req["type"] == self.ORDER_TYPE_SELL:
            raise AssertionError(
                "fake_mt5: a sell-to-open reached order_send. Long only.")

        self._ticket += 1
        p = _Obj(ticket=self._ticket, symbol=req["symbol"], type=req["type"],
                 volume=req["volume"], price_open=req["price"], sl=sl, tp=0.0,
                 time=self.bars[self.cursor - 1].ts, magic=req["magic"],
                 comment=req.get("comment", ""), profit=0.0, swap=0.0)
        self.positions.append(p)
        self.deals.append(_Obj(position_id=p.ticket, entry=self.DEAL_ENTRY_IN,
                               price=p.price_open, profit=0.0, commission=0.0,
                               swap=0.0, time=p.time, magic=p.magic,
                               comment=p.comment))
        return _Obj(retcode=self.TRADE_RETCODE_DONE, comment="ok",
                    price=p.price_open, volume=p.volume, order=p.ticket)

    # ---- test helper ---------------------------------------------------
    def mark_to_market(self):
        """Recompute floating P&L, and fire any stop the bar range touched."""
        bar = self.bars[self.cursor - 1]
        for p in list(self.positions):
            p.profit = (self.price - p.price_open) * p.volume * self._contract
            if p.sl and bar.l <= p.sl:
                profit = (p.sl - p.price_open) * p.volume * self._contract
                self.positions.remove(p)
                self.deals.append(_Obj(position_id=p.ticket,
                                       entry=self.DEAL_ENTRY_OUT, price=p.sl,
                                       profit=profit, commission=0.0, swap=0.0,
                                       time=bar.ts, magic=p.magic,
                                       comment="XPTDIP:sl"))
                self._equity += profit
