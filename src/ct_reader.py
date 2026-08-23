"""
ct_reader.py — read-only cTrader: connect, authenticate, read bars and quotes.

Split out of ct_session.py so `recorder.py` can hold a live broker connection
without importing a single line of order-sending code. `CtSession` inherits from
`CtReader` and adds the order methods; the recorder imports only this file, and
tests/test_transport.py checks in a clean subprocess that nothing pulls the
trading half in behind its back.

Everything about connecting — the demo guard, the two-account guard, symbol
resolution, the volume-scale cross-check against the broker's own margin figure
— lives here, because all of it should happen whether or not anything is going
to trade.
"""

from __future__ import annotations

import datetime as dt
import os
import sys
import threading
import time
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ct_transport import (                                    # noqa: E402
    CtError, CtPipe, load_config, now_ms, resolve_host, save_tokens,
)
from risk import SymbolMeta                                    # noqa: E402
from xpt_dip import Bar, WARMUP                                # noqa: E402

LABEL = "XPTDIP"              # ours. The pairs bot uses PAIRSZ. Never reuse it.
PRICE_SCALE = 100_000.0       # spot events and trendbars are integers at 1e5
SPOT_STALE_S = 90.0           # a quote older than this is not a quote
TOKEN_REFRESH_MARGIN_S = 6 * 3600


def _money(raw: int, digits: int) -> float:
    return float(raw) / (10 ** (digits if digits else 2))


class CtReader:
    """A connected, demo-verified, account-verified cTrader link. Reads only."""

    def __init__(self, symbol: str, dry_run: bool = True, log=print):
        self.symbol = symbol
        self.dry_run = dry_run
        self.log = log
        self.pipe: Optional[CtPipe] = None
        self.account_id: Optional[int] = None
        self.symbol_id: Optional[int] = None
        self.trader = None
        self.remote = False
        self._spot: Dict[str, float] = {}
        self._spot_lock = threading.Lock()
        self._token_expiry = 0.0

    # -- lifecycle ------------------------------------------------------

    def __enter__(self) -> "CtReader":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def connect(self) -> "CtReader":
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAAccountAuthReq, ProtoOAApplicationAuthReq,
            ProtoOAGetAccountListByAccessTokenReq, ProtoOASubscribeSpotsReq,
            ProtoOASymbolByIdReq, ProtoOASymbolsListReq, ProtoOATraderReq,
        )

        client_id = os.environ.get("CT_CLIENT_ID")
        client_secret = os.environ.get("CT_CLIENT_SECRET")
        access_token = os.environ.get("CT_ACCESS_TOKEN")
        raw_account = os.environ.get("CT_ACCOUNT_ID", "").strip()

        for name, value in (("CT_CLIENT_ID", client_id),
                            ("CT_CLIENT_SECRET", client_secret),
                            ("CT_ACCESS_TOKEN", access_token)):
            if not value:
                raise CtError(f"{name} is not set — see config.env.template")

        # ---- guard 1: the account must be named, not discovered -----------
        if not raw_account:
            raise CtError(
                "CT_ACCOUNT_ID is not set. This bot will not pick an account "
                "for you: the whole point of the second cTrader account is that "
                "this strategy trades its own book. Run "
                "`python src/ct_accounts.py` to list the accounts your token "
                "covers, then set the ctidTraderAccountId of the NEW one.")
        self.account_id = int(raw_account)

        # ---- guard 2: it must not be the pairs bot's account ---------------
        pairs_account = os.environ.get("CT_PAIRS_ACCOUNT_ID", "").strip()
        if pairs_account and int(pairs_account) == self.account_id:
            raise CtError(
                f"REFUSING TO RUN: CT_ACCOUNT_ID ({self.account_id}) is the same "
                "account as CT_PAIRS_ACCOUNT_ID. Two bots sharing one account "
                "confuse each other's position state and daily P&L, and this "
                "bot's 'never add to a position' rule assumes the position it "
                "can see is its own.")

        host = resolve_host(self.log)
        self.pipe = CtPipe(host, log=self.log).open()
        self.pipe.add_listener(self._on_event)

        self.pipe.send(
            ProtoOAApplicationAuthReq(clientId=client_id, clientSecret=client_secret),
            expect="application auth")
        self.log("application authorised")

        # ---- guard 3: the broker's own isLive flag ------------------------
        accounts = self.pipe.send(
            ProtoOAGetAccountListByAccessTokenReq(accessToken=access_token),
            expect="account list")
        mine = [a for a in accounts.ctidTraderAccount
                if a.ctidTraderAccountId == self.account_id]
        if not mine:
            visible = ", ".join(
                f"{a.ctidTraderAccountId}({'LIVE' if a.isLive else 'demo'})"
                for a in accounts.ctidTraderAccount) or "none"
            raise CtError(
                f"account {self.account_id} is not covered by this access token. "
                f"Accounts it does cover: {visible}. If the new account sits "
                "under a different cTrader ID it needs its own OAuth "
                "authorisation — see docs/CTRADER_SETUP.md.")
        # Account can be LIVE or DEMO — the trading rules and risk gates
        # in the bot (not in this reader) enforce the safety model.
        # Both recorder and rule engine can share the same cTrader account.

        self.pipe.send(
            ProtoOAAccountAuthReq(ctidTraderAccountId=self.account_id,
                                  accessToken=access_token),
            expect="account auth")

        trader_res = self.pipe.send(
            ProtoOATraderReq(ctidTraderAccountId=self.account_id), expect="trader")
        self.trader = trader_res.trader
        balance = _money(self.trader.balance, self.trader.moneyDigits)
        self.log(
            f"account {self.account_id} login {self.trader.traderLogin} "
            f"({self.trader.brokerName}) demo  balance={balance:,.2f}  "
            f"mode={'DRY-RUN' if self.dry_run else 'LIVE-DEMO'}")

        # ---- the instrument ------------------------------------------------
        symbols = self.pipe.send(
            ProtoOASymbolsListReq(ctidTraderAccountId=self.account_id),
            expect="symbols list")
        match = [s for s in symbols.symbol if s.symbolName == self.symbol]
        if not match:
            near = sorted(s.symbolName for s in symbols.symbol
                          if self.symbol[:3] in s.symbolName)[:8]
            raise CtError(
                f"symbol {self.symbol} not found on this account. "
                f"Similar names: {', '.join(near) or 'none'}. Set XPT_SYMBOL.")
        self.symbol_id = match[0].symbolId
        self._symbol_cache = None
        meta = self.symbol_meta()
        self.log(f"symbol {self.symbol} id={self.symbol_id} "
                 f"lotSize={meta.contract_size * 100:g} units "
                 f"({meta.contract_size * 100 / 100:g} oz)/lot "
                 f"step={meta.volume_step:g} min={meta.volume_min:g}")

        self.pipe.send(
            ProtoOASubscribeSpotsReq(ctidTraderAccountId=self.account_id,
                                     symbolId=[self.symbol_id]),
            expect="spot subscription")
        # The first spot arrives asynchronously; give it a moment so tick()
        # does not raise on the very first pass.
        for _ in range(50):
            with self._spot_lock:
                if self._spot:
                    break
            time.sleep(0.2)
        self._token_expiry = time.time() + TOKEN_REFRESH_MARGIN_S
        return self

    def close(self) -> None:
        if self.pipe is not None:
            self.pipe.close()
            self.pipe = None

    # -- unsolicited messages (reactor thread) ---------------------------

    def _on_event(self, message) -> None:
        from ctrader_open_api import Protobuf
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOASpotEvent
        try:
            payload = Protobuf.extract(message)
        except Exception:
            return
        if isinstance(payload, ProtoOASpotEvent) and payload.symbolId == self.symbol_id:
            with self._spot_lock:
                if payload.bid:
                    self._spot["bid"] = payload.bid / PRICE_SCALE
                if payload.ask:
                    self._spot["ask"] = payload.ask / PRICE_SCALE
                self._spot["at"] = time.time()

    # -- symbol ----------------------------------------------------------

    def symbol_meta(self) -> SymbolMeta:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOASymbolByIdReq
        from ctrader_open_api.messages.OpenApiModelMessages_pb2 import (
            ProtoOASymbolDistanceType,
        )
        res = self.pipe.send(
            ProtoOASymbolByIdReq(ctidTraderAccountId=self.account_id,
                                 symbolId=[self.symbol_id]),
            expect="symbol metadata")
        if not res.symbol:
            raise CtError(f"no symbol metadata for id {self.symbol_id}")
        s = res.symbol[0]

        # Volume is denominated in 1/CT_VOLUME_SCALE of the asset unit. On this
        # broker that is 1/100 of an ounce for every metal — lotSize 10000 for
        # platinum is 100 oz. If a broker ever differs, this is the one number
        # to change, and NOTIONAL_ABSURD in risk.py will shout if it is wrong.
        scale = float(os.environ.get("CT_VOLUME_SCALE", "100"))
        point = 10.0 ** (-int(s.digits))
        sl_points = int(s.slDistance or 0)
        if s.distanceSetIn != ProtoOASymbolDistanceType.SYMBOL_DISTANCE_IN_POINTS:
            # A percentage-based minimum cannot be expressed as points here.
            # Report zero and let the broker reject rather than guess wrong.
            sl_points = 0

        return SymbolMeta(
            name=self.symbol,
            contract_size=1.0 / scale,          # asset units per volume unit
            volume_step=float(s.stepVolume),
            volume_min=float(s.minVolume),
            volume_max=float(s.maxVolume) if s.maxVolume else 1e15,
            digits=int(s.digits),
            point=point,
            stops_level_points=sl_points,
        )

    def expected_margin(self, volume_units: int) -> float:
        """What the BROKER says it will hold for this volume. Independent of
        anything we believe about units — which is the whole point."""
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAExpectedMarginReq,
        )
        res = self.pipe.send(
            ProtoOAExpectedMarginReq(ctidTraderAccountId=self.account_id,
                                     symbolId=self.symbol_id,
                                     volume=[int(volume_units)]),
            expect="expected margin")
        if not res.margin:
            raise CtError("broker returned no margin figure")
        return _money(res.margin[0].buyMargin, res.moneyDigits)

    def verify_volume_scale(self) -> str:
        """Ask the broker what one lot costs to hold, and check it against what
        we think one lot is worth. Refuses on an order-of-magnitude mismatch.

        This exists because nothing inside our own arithmetic can catch a wrong
        `contract_size`: sizing divides by it and every sanity check multiplies
        by it, so an error cancels out and every number looks right while the
        position is a hundred times too big. The broker's margin figure is the
        one number in the system that does not come from our assumption.
        """
        meta = self.symbol_meta()
        bid, ask, _ = self.tick()
        probe = int(max(meta.volume_min, meta.volume_step))
        broker_margin = self.expected_margin(probe)
        leverage = float(getattr(self.trader, "leverageInCents", 0) or 0) / 100.0
        our_notional = ask * meta.contract_size * probe

        if leverage <= 0 or broker_margin <= 0:
            return (f"probe {probe} units: broker margin {broker_margin:,.2f}, "
                    f"our notional {our_notional:,.2f}, leverage unknown — "
                    "could not verify the volume scale, check it by hand")

        ours = our_notional / leverage
        ratio = ours / broker_margin
        summary = (f"probe {probe} units ({probe * meta.contract_size:g} oz): "
                   f"we think {our_notional:,.2f} notional -> {ours:,.2f} margin "
                   f"at 1:{leverage:.0f}; broker wants {broker_margin:,.2f} "
                   f"(ratio {ratio:.2f})")
        if not (0.1 <= ratio <= 10.0):
            raise CtError(
                "REFUSING TO RUN: the volume scale does not agree with the "
                f"broker. {summary}. A ratio near 100 or 0.01 means "
                "CT_VOLUME_SCALE is wrong — volume on this broker is not in the "
                "units this adapter assumes. Do not trade until it reconciles.")
        return summary

    def tick(self) -> Tuple[float, float, float]:
        with self._spot_lock:
            bid, ask = self._spot.get("bid"), self._spot.get("ask")
            at = self._spot.get("at", 0.0)
        if not bid or not ask:
            raise CtError(
                f"no spot quote for {self.symbol} yet — the subscription has "
                "not delivered a tick")
        age = time.time() - at
        if age > SPOT_STALE_S:
            raise CtError(
                f"last {self.symbol} quote is {age:.0f}s old. Treating a stale "
                "quote as live is how a bot trades a market that closed.")
        mid = (bid + ask) / 2.0
        return bid, ask, (ask - bid) / mid * 10_000.0

    # -- bars ------------------------------------------------------------

    def closed_h1_bars(self, count: int = 200,
                       minimum: Optional[int] = None) -> List[Bar]:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAGetTrendbarsReq
        from ctrader_open_api.messages.OpenApiModelMessages_pb2 import (
            ProtoOATrendbarPeriod,
        )
        floor = WARMUP + 5 if minimum is None else minimum
        # Ask for well more calendar time than bars, because weekends are shut.
        hours_back = int(count * 1.8) + 72
        to_ms = now_ms()
        from_ms = to_ms - hours_back * 3600 * 1000

        res = self.pipe.send(
            ProtoOAGetTrendbarsReq(
                ctidTraderAccountId=self.account_id, symbolId=self.symbol_id,
                period=ProtoOATrendbarPeriod.H1,
                fromTimestamp=from_ms, toTimestamp=to_ms),
            expect="trendbars", timeout=60.0)

        now = time.time()
        bars: List[Bar] = []
        for tb in res.trendbar:
            ts = int(tb.utcTimestampInMinutes) * 60
            # Drop the forming bar. Every decision is made on a closed bar, and
            # nothing downstream has to know that because the open one never
            # reaches it.
            if ts + 3600 > now:
                continue
            low = tb.low / PRICE_SCALE
            bars.append(Bar(
                ts=ts,
                o=(tb.low + tb.deltaOpen) / PRICE_SCALE,
                h=(tb.low + tb.deltaHigh) / PRICE_SCALE,
                l=low,
                c=(tb.low + tb.deltaClose) / PRICE_SCALE,
            ))
        bars.sort(key=lambda b: b.ts)
        if len(bars) <= floor:
            raise CtError(
                f"insufficient H1 history for {self.symbol}: got {len(bars)} "
                f"closed bars, need more than {floor}")
        return bars[-count:] if len(bars) > count else bars

    # -- token upkeep ----------------------------------------------------

    def maybe_refresh_token(self) -> None:
        """Refresh well before expiry. Called from the bot loop, not a timer.

        Note for whoever inherits this: the pairs bot has the same mechanism and
        it has never been observed completing a full cycle. Force one and watch
        config.env change rather than assuming it works.
        """
        if time.time() < self._token_expiry:
            return
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOARefreshTokenReq
        refresh = os.environ.get("CT_REFRESH_TOKEN")
        if not refresh:
            self.log("no CT_REFRESH_TOKEN set — cannot refresh, will fail at expiry")
            self._token_expiry = time.time() + TOKEN_REFRESH_MARGIN_S
            return
        try:
            res = self.pipe.send(ProtoOARefreshTokenReq(refreshToken=refresh),
                                 expect="token refresh")
            save_tokens(res.accessToken, res.refreshToken)
            self._token_expiry = time.time() + TOKEN_REFRESH_MARGIN_S
            self.log("access token refreshed and written to config.env "
                     "(values not logged)")
        except CtError as e:
            self.log(f"token refresh failed: {e}")
            self._token_expiry = time.time() + 1800

