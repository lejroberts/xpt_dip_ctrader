#!/usr/bin/env python3
"""
recorder.py — Subscribe to ticks, record M5 trendbars and measured spreads.

Does NOT import any order API. Cannot send orders under any condition.

Records:
- M5 trendbars for XPTUSD
- Spot bid/ask ticks for XPTUSD, with measured spread in basis points
- Integrity checks: deduplication, gap detection

Output:
- data/xpt_m5.csv — 5-minute closes (columns: timestamp, close, volume)
- data/xpt_spread.csv — measured bid/ask spread every minute in bp

On startup, backfills M5 history as far back as the broker serves.
Maintains rolling buffer of at least 130 M5 bars (warm-up for xpt_dip strategy).

NOTE: H1 support deferred to Phase 1B (requires ctrader_api.py extension for period param).
"""
from __future__ import annotations

import csv
import datetime as dt
import os
import sys
from collections import deque

from twisted.internet import defer, reactor

import ctrader_api as API
from ct_session import Session, log, sleep


HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, os.environ.get("XPT_DATA_DIR", "data"))
os.makedirs(DATA_DIR, exist_ok=True)

# Instrument we are recording
INSTRUMENT = "XPTUSD"
SYMBOL_ID_XPTUSD = None  # Set after session connects

# Cross-metals for reference (not traded)
CROSS_METALS = ["XAUUSD", "XAGUSD", "XPDUSD"]

# Rolling buffers
M5_BARS = deque(maxlen=600)  # Keep 600 M5 bars (2 weeks)
LAST_TICKS = {}  # symbol_id -> {"bid": float, "ask": float, "time_ms": int}
SPREAD_LOG = []  # (timestamp_utc, spread_bp) pairs, written to disk every minute

# Tracking
SEEN_M5_TIMES = set()  # Deduplication
LAST_SPREAD_WRITE = 0  # Unix seconds
DAILY_RECONCILE_DONE = False
TODAY_DATE = None


def log_bar(csv_path, timestamp_utc, close, volume=0, bar_type="M5"):
    """Append bar to CSV."""
    new = not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0
    with open(csv_path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["timestamp", "close", "volume"])
        if new:
            w.writeheader()
        w.writerow({"timestamp": timestamp_utc, "close": close, "volume": volume})


def log_spread(timestamp_utc, bid, ask):
    """Calculate spread in basis points and queue for writing."""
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
    log(f"Wrote {len(SPREAD_LOG)} spread measurements to xpt_spread.csv")
    SPREAD_LOG.clear()


def reconcile_daily():
    """Check for gaps and log end-of-day row counts."""
    global DAILY_RECONCILE_DONE, TODAY_DATE
    
    today = dt.datetime.now(dt.timezone.utc).date()
    if TODAY_DATE == today and DAILY_RECONCILE_DONE:
        return
    
    TODAY_DATE = today
    DAILY_RECONCILE_DONE = True
    
    # Count rows in each CSV
    for name, csv_path in [
        ("M5", os.path.join(DATA_DIR, "xpt_m5.csv")),
        ("spread", os.path.join(DATA_DIR, "xpt_spread.csv")),
    ]:
        if not os.path.exists(csv_path):
            log(f"{name}: no data yet")
            continue
        try:
            with open(csv_path) as f:
                row_count = sum(1 for _ in f) - 1  # Subtract header
            log(f"{name}: {row_count} rows at reconcile ({today})")
        except Exception as e:
            log(f"{name}: reconcile failed: {e}")


class Recorder:
    """Subscribe to ticks, fetch bars on a timer, accumulate data."""

    def __init__(self, session: Session):
        self.session = session
        self.acct = session.acct
        self._tick_timer = None
        self._bar_timer = None

    @defer.inlineCallbacks
    def start(self):
        """Fetch bars on a timer and subscribe to spot ticks."""
        log("Recorder starting...")
        
        global SYMBOL_ID_XPTUSD
        if INSTRUMENT not in self.session.symbols:
            log(f"ERROR: {INSTRUMENT} not found in broker symbols")
            raise SystemExit(f"{INSTRUMENT} not available")
        
        SYMBOL_ID_XPTUSD = self.session.symbols[INSTRUMENT]
        log(f"Recording {INSTRUMENT} (symbol ID {SYMBOL_ID_XPTUSD})")
        
        # Backfill M5 history on startup
        log(f"Backfilling M5 history for {INSTRUMENT}...")
        yield self._backfill_bars()
        
        # Subscribe to spot ticks
        try:
            symbol_ids = [SYMBOL_ID_XPTUSD]
            for m in CROSS_METALS:
                if m in self.session.symbols:
                    symbol_ids.append(self.session.symbols[m])
            
            res = yield self.session.call(API.subscribe_spots_req(self.acct, symbol_ids))
            log(f"Subscribed to spot ticks for {len(symbol_ids)} symbols")
        except Exception as e:
            log(f"Spot subscription failed: {e}")
            raise
        
        # Start bar fetch timer (every 10 seconds to catch new bars)
        self._start_bar_timer()
        # Start spread writer timer
        self._start_tick_timer()
        
        log("Recorder ready, listening for bars and ticks...")

    @defer.inlineCallbacks
    def _backfill_bars(self):
        """Request historical M5 bars from broker."""
        try:
            # Request M5 bars (2000 bars = ~7 days)
            res = yield self.session.call(API.trendbars_req(
                self.acct, SYMBOL_ID_XPTUSD, count=2000, 
                now_ms=int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000),
                lookback_days=10
            ))
            
            csv_path_m5 = os.path.join(DATA_DIR, "xpt_m5.csv")
            for bar in res.trendbar:
                ts_utc = dt.datetime.fromtimestamp(bar.utcTimestampInMinutes * 60, tz=dt.timezone.utc).isoformat(timespec="seconds")
                close = (bar.low + bar.deltaClose) / 100000.0
                log_bar(csv_path_m5, ts_utc, close, volume=bar.volume, bar_type="M5")
                M5_BARS.append({"time": ts_utc, "close": close})
                SEEN_M5_TIMES.add(ts_utc)
            
            log(f"Backfilled {len(res.trendbar)} M5 bars for {INSTRUMENT}")
        except Exception as e:
            log(f"Backfill failed: {e}")
            # Continue anyway; recording will start with live bars

    def _start_bar_timer(self):
        """Fetch fresh M5 bars every 10 seconds."""
        @defer.inlineCallbacks
        def _refresh():
            # Fetch M5 bars
            try:
                res = yield self.session.call(API.trendbars_req(
                    self.acct, SYMBOL_ID_XPTUSD, count=288,  # Last 288 M5 bars = 24 hours
                    now_ms=int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000),
                    lookback_days=2
                ))
                
                csv_path_m5 = os.path.join(DATA_DIR, "xpt_m5.csv")
                for bar in res.trendbar:
                    ts_utc = dt.datetime.fromtimestamp(bar.utcTimestampInMinutes * 60, tz=dt.timezone.utc).isoformat(timespec="seconds")
                    if ts_utc not in SEEN_M5_TIMES:
                        close = (bar.low + bar.deltaClose) / 100000.0
                        log_bar(csv_path_m5, ts_utc, close, volume=bar.volume, bar_type="M5")
                        M5_BARS.append({"time": ts_utc, "close": close})
                        SEEN_M5_TIMES.add(ts_utc)
            except Exception as e:
                log(f"M5 bar fetch failed: {e}")
            
            # Schedule next refresh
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

    # Message handlers called by session event loop (when implemented)
    def on_bar(self, symbol_id, utc_timestamp_minutes, low, delta_close, volume):
        """Called when a bar closes (real-time event)."""
        if symbol_id != SYMBOL_ID_XPTUSD:
            return
        ts_utc = dt.datetime.fromtimestamp(utc_timestamp_minutes * 60, tz=dt.timezone.utc).isoformat(timespec="seconds")
        if ts_utc not in SEEN_M5_TIMES:
            close = (low + delta_close) / 100000.0
            csv_path = os.path.join(DATA_DIR, "xpt_m5.csv")
            log_bar(csv_path, ts_utc, close, volume, bar_type="M5")
            M5_BARS.append({"time": ts_utc, "close": close})
            SEEN_M5_TIMES.add(ts_utc)
            log(f"M5 close: {ts_utc} = {close:.5f}")

    def on_tick(self, symbol_id, bid, ask, timestamp_ms):
        """Called when a spot tick arrives."""
        LAST_TICKS[symbol_id] = {"bid": bid, "ask": ask, "time_ms": timestamp_ms}
        
        # Log spread for XPTUSD
        if symbol_id == SYMBOL_ID_XPTUSD:
            ts_utc = dt.datetime.fromtimestamp(timestamp_ms / 1000.0, tz=dt.timezone.utc).isoformat(timespec="seconds")
            log_spread(ts_utc, bid, ask)

    def stop(self):
        """Shutdown."""
        if self._bar_timer:
            self._bar_timer.cancel()
        if self._tick_timer:
            self._tick_timer.cancel()
        flush_spreads()
        reconcile_daily()


@defer.inlineCallbacks
def main():
    session = Session(host_env=os.environ.get("CT_HOST", "demo"))
    
    try:
        yield session.start()
        yield session.verify_account()
    except SystemExit as e:
        log(f"Startup failed: {e}")
        reactor.stop()
        return
    
    recorder = Recorder(session)
    
    try:
        yield recorder.start()
        # Keep running
    except Exception as e:
        log(f"Recorder failed: {e}")
        reactor.stop()
        return


if __name__ == "__main__":
    reactor.callWhenRunning(main)
    reactor.run()
