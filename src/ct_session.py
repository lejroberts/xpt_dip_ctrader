"""
ct_session.py — the trading half of the cTrader adapter.

Everything about connecting lives in `ct_reader.CtReader`, which this extends:
the demo guard, the guard that this is not the pairs bot's account, symbol
resolution, bars, quotes, and the volume-scale cross-check. Read that file
first — the safety argument is mostly there.

What is added here is the ability to place, amend and close orders, and the
reads that only a trading process needs (equity, today's P&L, our positions).
The split is not tidiness: it is what lets recorder.py hold a live broker
connection with no code path to an order.

The one thing worth reading twice is buy_with_stop. cTrader takes the stop as a
RELATIVE distance in the same request as the entry, which is strictly better
than an absolute level: the stop lands the right distance from the actual fill
rather than from the price we guessed we would get, and there is no window in
which the position exists unprotected.
"""
from __future__ import annotations

import datetime as dt
import os
import sys
import time
from typing import List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ct_reader import CtReader, LABEL, _money                   # noqa: E402
from ct_transport import CtError, now_ms                        # noqa: E402
from risk import OpenPosition                                   # noqa: E402


class CtSession(CtReader):
    """Same surface as Mt5Session. See broker.py for the contract."""

    # -- account ---------------------------------------------------------

    def equity(self) -> float:
        """Balance plus floating P&L on every position in the account.

        cTrader does not report equity, and unlike MT5 it does not report a
        position's floating P&L either — so this is computed, and it is computed
        over ALL positions rather than only ours, because margin does not care
        whose label is on a trade.
        """
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOATraderReq
        trader = self.pipe.send(
            ProtoOATraderReq(ctidTraderAccountId=self.account_id),
            expect="trader").trader
        self.trader = trader
        balance = _money(trader.balance, trader.moneyDigits)
        floating = sum(p.profit for p in self._positions(all_labels=True))
        return balance + floating

    def daily_pnl(self) -> float:
        """Realised today plus floating, for OUR label only.

        Attribution goes through orders, not deals: a cTrader deal carries no
        label, but the order that produced it does. So we take today's orders
        with our label, collect their position ids, and sum the closing details
        of deals against those positions.
        """
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOADealListReq, ProtoOAOrderListReq,
        )
        start = dt.datetime.now(dt.timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0)
        from_ms, to_ms = int(start.timestamp() * 1000), now_ms()

        orders = self.pipe.send(
            ProtoOAOrderListReq(ctidTraderAccountId=self.account_id,
                                fromTimestamp=from_ms, toTimestamp=to_ms),
            expect="order list")
        ours = {o.positionId for o in orders.order
                if o.tradeData.label == LABEL and o.positionId}
        if not ours:
            return sum(p.profit for p in self.our_positions())

        deals = self.pipe.send(
            ProtoOADealListReq(ctidTraderAccountId=self.account_id,
                               fromTimestamp=from_ms, toTimestamp=to_ms,
                               maxRows=1000),
            expect="deal list")
        realised = 0.0
        for d in deals.deal:
            if d.positionId not in ours or not d.HasField("closePositionDetail"):
                continue
            cd = d.closePositionDetail
            digits = cd.moneyDigits or d.moneyDigits
            realised += (_money(cd.grossProfit, digits)
                         + _money(cd.swap, digits)
                         + _money(cd.commission, digits))
        return realised + sum(p.profit for p in self.our_positions())

    # -- positions -------------------------------------------------------

    def _positions(self, all_labels: bool = False) -> List[OpenPosition]:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAReconcileReq
        from ctrader_open_api.messages.OpenApiModelMessages_pb2 import (
            ProtoOAPositionStatus, ProtoOATradeSide,
        )
        res = self.pipe.send(
            ProtoOAReconcileReq(ctidTraderAccountId=self.account_id),
            expect="reconcile")

        try:
            bid, ask, _ = self.tick()
        except CtError:
            bid = ask = None

        scale = float(os.environ.get("CT_VOLUME_SCALE", "100"))
        out: List[OpenPosition] = []
        for p in res.position:
            if p.positionStatus != ProtoOAPositionStatus.POSITION_STATUS_OPEN:
                continue
            if p.tradeData.symbolId != self.symbol_id:
                continue
            if not all_labels and p.tradeData.label != LABEL:
                continue
            side = ("BUY" if p.tradeData.tradeSide == ProtoOATradeSide.BUY
                    else "SELL")
            units = float(p.tradeData.volume) / scale        # asset units (oz)

            # cTrader does not report floating P&L on a position, so compute it.
            # Marking a long at the BID is deliberate: that is where it would be
            # closed, and the backstop should measure the loss we would actually
            # take, not a mid-price flattery.
            if bid is None:
                profit = 0.0
            elif side == "BUY":
                profit = (bid - p.price) * units
            else:
                profit = (p.price - ask) * units
            profit += _money(p.swap, p.moneyDigits) + _money(p.commission, p.moneyDigits)

            out.append(OpenPosition(
                ticket=int(p.positionId),
                symbol=self.symbol,
                side=side,
                volume=float(p.tradeData.volume),   # broker units, for closing
                open_price=float(p.price),
                open_time=int(p.tradeData.openTimestamp) // 1000,
                stop=float(p.stopLoss) if p.stopLoss else 0.0,
                profit=profit,
            ))
        return out

    def our_positions(self) -> List[OpenPosition]:
        return self._positions()

    def foreign_positions(self) -> List[str]:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAReconcileReq
        from ctrader_open_api.messages.OpenApiModelMessages_pb2 import (
            ProtoOAPositionStatus,
        )
        res = self.pipe.send(
            ProtoOAReconcileReq(ctidTraderAccountId=self.account_id),
            expect="reconcile")
        return [f"#{p.positionId} label={p.tradeData.label or '(none)'} "
                f"vol={p.tradeData.volume}"
                for p in res.position
                if p.positionStatus == ProtoOAPositionStatus.POSITION_STATUS_OPEN
                and p.tradeData.symbolId == self.symbol_id
                and p.tradeData.label != LABEL]

    # -- orders ----------------------------------------------------------

    def buy_with_stop(self, volume: float, stop: float, tag: str = LABEL):
        """Market buy with the stop in the SAME request, as a RELATIVE distance.

        cTrader's `relativeStopLoss` is better than an absolute level here: the
        distance is what the rule produced, and sending it relative means the
        stop lands the right distance from the actual fill rather than from the
        price we guessed we would get. There is no window in which the position
        exists without a stop.
        """
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOANewOrderReq
        from ctrader_open_api.messages.OpenApiModelMessages_pb2 import (
            ProtoOAOrderType, ProtoOATradeSide,
        )
        bid, ask, spread_bp = self.tick()
        distance = ask - stop
        if distance <= 0:
            raise CtError(f"refusing to send: stop {stop} not below ask {ask}")

        relative = int(round(distance * PRICE_SCALE))
        if relative <= 0:
            raise CtError(
                f"stop distance {distance} rounds to zero at 1e-5 precision")

        volume_units = int(round(volume))
        request = ProtoOANewOrderReq(
            ctidTraderAccountId=self.account_id,
            symbolId=self.symbol_id,
            orderType=ProtoOAOrderType.MARKET,
            tradeSide=ProtoOATradeSide.BUY,
            volume=volume_units,
            relativeStopLoss=relative,          # <-- attached here, not later
            label=tag,
            comment="xpt-dip",
        )

        if self.dry_run:
            self.log(f"DRY-RUN  would BUY {volume_units} units "
                     f"({volume_units / 100:g} oz) {self.symbol} @~{ask:.2f} "
                     f"sl={stop:.2f} ({distance:.2f} away) spread={spread_bp:.1f}bp")
            return None

        self.pipe.send(request, expect="new order", timeout=45.0)

        # The order is accepted asynchronously; confirm it became a position
        # with a stop rather than trusting the acknowledgement.
        for _ in range(20):
            time.sleep(0.5)
            ours = self.our_positions()
            if ours:
                p = ours[0]
                if not p.stop:
                    self.log(f"ALERT: position {p.ticket} opened but reports no "
                             "stop. Closing it immediately.")
                    self.close_position(p, "no-stop-on-fill")
                    raise CtError("entry filled without a stop — position closed")
                self.log(f"FILLED BUY {p.volume:g} units ({p.volume / 100:g} oz) "
                         f"{self.symbol} @ {p.open_price:.2f} sl={p.stop:.2f} "
                         f"position={p.ticket} spread={spread_bp:.1f}bp")
                return p
        raise CtError("order sent but no position appeared within 10s — "
                      "reconcile before doing anything else")

    def modify_stop(self, position: OpenPosition, new_stop: float) -> bool:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAAmendPositionSLTPReq,
        )
        meta = self.symbol_meta()
        new_stop = round(new_stop, meta.digits)
        if position.side == "BUY" and new_stop <= position.stop:
            return False
        if position.side == "SELL" and position.stop and new_stop >= position.stop:
            return False
        if self.dry_run:
            self.log(f"DRY-RUN  would raise stop {position.stop:.2f} -> {new_stop:.2f}")
            return True
        try:
            self.pipe.send(
                ProtoOAAmendPositionSLTPReq(ctidTraderAccountId=self.account_id,
                                            positionId=position.ticket,
                                            stopLoss=new_stop),
                expect="amend stop")
        except CtError as e:
            self.log(f"STOP MODIFY REJECTED: {e}")
            return False
        self.log(f"stop raised {position.stop:.2f} -> {new_stop:.2f} "
                 f"(position {position.ticket})")
        return True

    def close_position(self, position: OpenPosition, why: str):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAClosePositionReq
        if self.dry_run:
            self.log(f"DRY-RUN  would CLOSE {position.volume:g} units "
                     f"{self.symbol} position {position.ticket} ({why})")
            return None
        try:
            self.pipe.send(
                ProtoOAClosePositionReq(ctidTraderAccountId=self.account_id,
                                        positionId=position.ticket,
                                        volume=int(round(position.volume))),
                expect="close position", timeout=45.0)
        except CtError as e:
            self.log(f"CLOSE REJECTED position={position.ticket}: {e}")
            return None
        self.log(f"CLOSED {position.volume:g} units {self.symbol} "
                 f"position {position.ticket} ({why})")
        return True

    # -- closed-trade lookup, for the journal ----------------------------

    def closing_deal(self, position_id: int):
        """(exit_price, exit_ts, profit, reason) for a position that has gone."""
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOADealListReq
        to_ms = now_ms()
        from_ms = to_ms - 7 * 24 * 3600 * 1000
        deals = self.pipe.send(
            ProtoOADealListReq(ctidTraderAccountId=self.account_id,
                               fromTimestamp=from_ms, toTimestamp=to_ms,
                               maxRows=1000),
            expect="deal list")
        for d in deals.deal:
            if d.positionId != position_id or not d.HasField("closePositionDetail"):
                continue
            cd = d.closePositionDetail
            digits = cd.moneyDigits or d.moneyDigits
            profit = (_money(cd.grossProfit, digits) + _money(cd.swap, digits)
                      + _money(cd.commission, digits))
            return float(d.executionPrice), int(d.executionTimestamp) // 1000, profit, "stop"
        return None, 0, None, "closed"
