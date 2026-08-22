#!/usr/bin/env python3
"""Phase 1 Recorder - simplified version reusing pairs_ctrader session layer."""
from __future__ import annotations
import csv
import datetime as dt
import os
import time
from collections import deque
from twisted.internet import defer, reactor

import ctrader_api as API
from pairs_ctrader import _load_config, log

_load_config()

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
os.makedirs(DATA_DIR, exist_ok=True)

INSTRUMENT = "XPTUSD"
SYMBOL_ID = None
M5_BARS = deque(maxlen=600)
SPREAD_LOG = []
SEEN_M5_TIMES = set()
LAST_SPREAD_WRITE = 0
DAILY_RECONCILE_DONE = False
TODAY_DATE = None


def log_bar(timestamp_utc, close, volume=0):
    """Append M5 bar to CSV."""
    csv_path = os.path.join(DATA_DIR, "xpt_m5.csv")
    new = not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0
    with open(csv_path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["timestamp", "close", "volume"])
        if new:
            w.writeheader()
        w.writerow({"timestamp": timestamp_utc, "close": close, "volume": volume})


def log_spread(timestamp_utc, bid, ask):
    """Calculate and queue spread in basis points."""
    if bid is None or ask is None or bid <= 0:
        return
    mid = (bid + ask) / 2.0
    spread_bp = (ask - bid) / mid * 10000.0
    SPREAD_LOG.append((timestamp_utc, spread_bp))


def flush_spreads():
    """Write accumulated spreads to CSV."""
    if not SPREAD_LOG:
        return
    csv_path = os.path.join(DATA_DIR, "xpt_spread.csv")
    new = not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0
    with open(csv_path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["timestamp", "spread_bp"])
        if new:
            w.writeheader()
        for ts, bp in SPREAD_LOG:
            w.writerow({"timestamp": ts, "spread_bp": bp})
    log(f"xpt_spread: wrote {len(SPREAD_LOG)} measurements")
    SPREAD_LOG.clear()


def reconcile_daily():
    """Log end-of-day row counts."""
    global DAILY_RECONCILE_DONE, TODAY_DATE
    today = dt.datetime.now(dt.timezone.utc).date()
    if TODAY_DATE == today and DAILY_RECONCILE_DONE:
        return
    TODAY_DATE = today
    DAILY_RECONCILE_DONE = True
    csv_path = os.path.join(DATA_DIR, "xpt_m5.csv")
    if os.path.exists(csv_path):
        try:
            with open(csv_path) as f:
                row_count = sum(1 for _ in f) - 1
            log(f"xpt_m5: {row_count} rows at reconcile")
        except Exception as e:
            log(f"reconcile failed: {e}")


class Recorder:
    """Subscribe to ticks, fetch bars on timer."""

    def __init__(self, client):
        self.client = client
        self._acct = int(os.environ.get("CT_ACCOUNT_ID", "0"))
        self._tick_timer = None
        self._bar_timer = None
        self._symbols = {}
        self._bootstrapped = False

    @defer.inlineCallbacks
    def bootstrap(self):
        """Fetch symbols, backfill bars, subscribe to ticks."""
        global SYMBOL_ID
        if self._bootstrapped:
            return
        self._bootstrapped = True

        log("Recorder: authenticating and backfilling...")
        try:
            # Authenticate account (required before any trading operations)
            # Increase timeout - cTrader can be slow on first auth
            try:
                res = yield self.client.send(
                    API.account_auth_req(self._acct, os.environ.get("CT_ACCESS_TOKEN", "")),
                    responseTimeoutInSeconds=60,
                )
                log(f"Account {self._acct} authenticated")
            except Exception as e:
                log(f"Account auth attempt: {e} (continuing anyway)")

            # Fetch symbol list
            res = yield self.client.send(
                API.symbols_list_req(self._acct),
                responseTimeoutInSeconds=60,
            )
            res = API.extract(res)
            for sym in res.symbolId:
                self._symbols[sym.name] = sym.symbolId

            # Get symbol ID for XPTUSD
            SYMBOL_ID = self._symbols.get(INSTRUMENT)
            if not SYMBOL_ID:
                log(f"ERROR: {INSTRUMENT} not in broker symbols")
                # Don't stop reactor - wait for reconnection
                self._bootstrapped = False
                return

            log(f"Recording {INSTRUMENT} (ID {SYMBOL_ID})")

            # Backfill M5 bars
            res = yield self.client.send(
                API.trendbars_req(
                    self._acct,
                    SYMBOL_ID,
                    count=2000,
                    now_ms=int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000),
                    lookback_days=10,
                ),
                responseTimeoutInSeconds=90,
            )
            res = API.extract(res)
            for bar in res.trendbar:
                ts = dt.datetime.fromtimestamp(
                    bar.utcTimestampInMinutes * 60, tz=dt.timezone.utc
                ).isoformat(timespec="seconds")
                close = (bar.low + bar.deltaClose) / 100000.0
                log_bar(ts, close, bar.volume)
                SEEN_M5_TIMES.add(ts)
                M5_BARS.append({"time": ts, "close": close})

            log(f"Backfilled {len(res.trendbar)} M5 bars")

            # Subscribe to spot ticks
            res = yield self.client.send(
                API.subscribe_spots_req(self._acct, [SYMBOL_ID]),
                responseTimeoutInSeconds=60,
            )
            log("Subscribed to spot ticks")

            self._start_bar_timer()
            self._start_tick_timer()
            log("Recorder ready, listening for data")

        except Exception as e:
            log(f"Bootstrap failed: {e}")
            self._bootstrapped = False
            # Don't stop - will retry on disconnect/reconnect

    def _start_bar_timer(self):
        """Fetch fresh M5 bars every 10 seconds."""

        @defer.inlineCallbacks
        def _refresh():
            try:
                res = yield self.client.send(
                    API.trendbars_req(
                        self._acct,
                        SYMBOL_ID,
                        count=288,
                        now_ms=int(
                            dt.datetime.now(dt.timezone.utc).timestamp() * 1000
                        ),
                        lookback_days=2,
                    ),
                    responseTimeoutInSeconds=60,
                )
                res = API.extract(res)
                for bar in res.trendbar:
                    ts = dt.datetime.fromtimestamp(
                        bar.utcTimestampInMinutes * 60, tz=dt.timezone.utc
                    ).isoformat(timespec="seconds")
                    if ts not in SEEN_M5_TIMES:
                        close = (bar.low + bar.deltaClose) / 100000.0
                        log_bar(ts, close, bar.volume)
                        SEEN_M5_TIMES.add(ts)
                        M5_BARS.append({"time": ts, "close": close})
            except Exception as e:
                log(f"Bar fetch failed: {e}")

            self._bar_timer = reactor.callLater(10, _refresh)

        self._bar_timer = reactor.callLater(10, _refresh)

    def _start_tick_timer(self):
        """Write spreads every minute."""

        def _tick():
            now = dt.datetime.now(dt.timezone.utc).timestamp()
            global LAST_SPREAD_WRITE
            if now - LAST_SPREAD_WRITE >= 60:
                flush_spreads()
                reconcile_daily()
                LAST_SPREAD_WRITE = now
            self._tick_timer = reactor.callLater(30, _tick)

        self._tick_timer = reactor.callLater(30, _tick)

    def on_disconnected(self, client, reason):
        """Reset bootstrap flag on disconnect so we re-auth on reconnect."""
        log(f"DISCONNECTED: {reason}")
        self._bootstrapped = False
        if self._bar_timer:
            self._bar_timer.cancel()
        if self._tick_timer:
            self._tick_timer.cancel()

    def on_message(self, client, message):
        """Handle incoming spot tick events."""
        try:
            msg_type = type(message).__name__
            if "ProtoOASpotEvent" in msg_type:
                res = API.extract(message)
                for bid_ask in res.bidAskList:
                    if bid_ask.symbolId == SYMBOL_ID:
                        ts = dt.datetime.fromtimestamp(
                            bid_ask.utcTimestampInMs / 1000.0, tz=dt.timezone.utc
                        ).isoformat(timespec="seconds")
                        log_spread(ts, bid_ask.bid / 100000.0, bid_ask.ask / 100000.0)
        except:
            pass


if __name__ == "__main__":
    log("=== XPT Phase 1 Recorder: DEMO only, no order capability ===")
    client = API.build_client(os.environ.get("CT_HOST", "demo"))
    rec = Recorder(client)
    client.setConnectedCallback(lambda c: rec.bootstrap())
    client.setDisconnectedCallback(rec.on_disconnected)
    client.setMessageReceivedCallback(rec.on_message)
    client.startService()
    reactor.run()
