"""
recorder.py — writes bars and the observed bid/ask spread to disk. Trades nothing.

    python src/recorder.py              loop, samples the spread every 60s
    python src/recorder.py --once       one pass (Task Scheduler)
    python src/recorder.py --backfill   pull as much H1 history as the broker serves

This file imports neither `ct_session` nor `mt5_session` — the two modules that
contain every line of order-sending code in this repository — and never calls
order_send. It has no code path to placing an order: not behind a flag, not
behind a config switch. `tests/test_transport.py` checks that in a clean
subprocess rather than trusting this paragraph. It is the one process that can
safely run before anything else has been reviewed.

Works against either broker. On cTrader it holds the same Open API socket the
pairs bot uses, on the second account.

Why it matters more than it looks. The strategy's entire net margin is about 10
basis points against an assumed 11 bp round-trip cost, and that 11 bp is IC
Markets' PUBLISHED AVERAGE, not a measurement of this account at the hours this
bot actually trades. If the real spread is 15 bp, there is no strategy. Nothing
else in this repository can answer that question. This file can, in 48 hours.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Read-only paths only. Neither ct_session nor mt5_session may be imported here.
from ct_transport import load_config                                # noqa: E402

DATA = os.path.join(ROOT, "data", "live")
JOURNAL = os.path.join(ROOT, "journal")
os.makedirs(DATA, exist_ok=True)
os.makedirs(JOURNAL, exist_ok=True)
LOG_PATH = os.path.join(JOURNAL, "recorder.log")

# Recorded but NOT traded. Cheap to keep, and it leaves a cross-metal question
# open for a year from now. Adding an instrument to the bot is a separate,
# evidence-backed decision — see the kickoff, "things you will be tempted to do".
EXTRA = ["XAUUSD", "XAGUSD", "XPDUSD"]


def log(msg: str) -> None:
    line = f"{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}  {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")



class CtReaderRPC:
    """Read-only cTrader connection via RPC client (for recorder)"""
    
    def __init__(self, symbol: str, log=print):
        self.symbol = symbol
        self.log = log
        self.rpc = None
        self.account_id = None
        self.symbol_id = None
    
    def connect(self):
        """Connect via shared RPC broker service"""
        import os
        import sys
        
        # Add RPC client to path
        rpc_path = '/opt/ctrader-connection/src'
        if rpc_path not in sys.path:
            sys.path.insert(0, rpc_path)
        
        from ctrader_rpc_client import CTraderRPCClient
        import ctrader_api as API
        from ctrader_open_api.messages import OpenApiMessages_pb2 as MSG
        
        # Load config
        load_config()
        
        client_id = os.environ.get('CT_CLIENT_ID')
        client_secret = os.environ.get('CT_CLIENT_SECRET')
        access_token = os.environ.get('CT_ACCESS_TOKEN')
        raw_account = os.environ.get('CT_ACCOUNT_ID', '').strip()
        
        if not all([client_id, client_secret, access_token, raw_account]):
            raise Exception("Missing cTrader credentials")
        
        self.account_id = int(raw_account)
        
        # Create RPC client
        self.rpc = CTraderRPCClient()
        if not self.rpc.connect():
            raise Exception("Failed to connect to broker")
        
        try:
            # App auth
            self.rpc.app_auth(client_id, client_secret, timeout=30)
            self.log("✓ app authorized")
            
            # Account auth
            self.rpc.account_auth(self.account_id, access_token, timeout=30)
            self.log(f"✓ account {self.account_id} authorized")
            
            # Get trader info
            trader_bytes = self.rpc.trader(self.account_id, timeout=30)
            trader_res = MSG.ProtoOATraderRes()
            trader_res.ParseFromString(trader_bytes)
            balance = float(trader_res.trader.balance) / 100
            self.log(f"✓ balance: ${balance:,.2f}")
            
            # Get symbols
            symbols_bytes = self.rpc.symbols_list(self.account_id, timeout=30)
            symbols_res = MSG.ProtoOASymbolsListRes()
            symbols_res.ParseFromString(symbols_bytes)
            
            # Find our symbol
            for sym in symbols_res.symbol:
                if sym.symbolName == self.symbol:
                    self.symbol_id = sym.symbolId
                    self.log(f"✓ symbol {self.symbol} id={self.symbol_id}")
                    break
            
            if self.symbol_id is None:
                raise Exception(f"Symbol {self.symbol} not found")
            
            return self
            
        except Exception as e:
            if self.rpc:
                self.rpc.close()
            raise Exception(f"Recorder connect failed: {e}")
    
    def close(self):
        if self.rpc:
            self.rpc.close()
    
    def get_trendbars(self, period, count=300, lookback_days=10):
        """Fetch historical bars"""
        import time
        from ctrader_open_api.messages import OpenApiMessages_pb2 as MSG
        
        now_ms = int(time.time() * 1000)
        from_ms = now_ms - (lookback_days * 24 * 3600 * 1000)
        
        try:
            bars_bytes = self.rpc.trendbars(
                self.account_id,
                self.symbol_id,
                from_ms,
                now_ms,
                period,
                timeout=30
            )
            bars_res = MSG.ProtoOAGetTrendbarsRes()
            bars_res.ParseFromString(bars_bytes)
            return bars_res
        except Exception as e:
            raise Exception(f"Failed to fetch bars: {e}")
    
    def get_spots(self, symbol_id=None):
        """Fetch current quote"""
        if symbol_id is None:
            symbol_id = self.symbol_id
        
        from ctrader_open_api.messages import OpenApiMessages_pb2 as MSG
        
        try:
            spots_bytes = self.rpc.subscribe_spots(
                self.account_id,
                [symbol_id],
                timeout=10
            )
            spots_res = MSG.ProtoOASubscribeSpotsRes()
            spots_res.ParseFromString(spots_bytes)
            return spots_res
        except Exception as e:
            raise Exception(f"Failed to fetch spots: {e}")


    
    def closed_h1_bars(self, count: int = 200, minimum=None):
        """Fetch closed H1 bars"""
        import time
        from xpt_dip import Bar, WARMUP
        from ctrader_open_api.messages import OpenApiMessages_pb2 as MSG
        from ctrader_open_api.messages import OpenApiModelMessages_pb2 as MODEL
        
        floor = WARMUP + 5 if minimum is None else minimum
        PRICE_SCALE = 100_000.0
        
        # Request more calendar time than bars (weekends shut down)
        hours_back = int(count * 1.8) + 72
        now_ms = int(time.time() * 1000)
        from_ms = now_ms - hours_back * 3600 * 1000
        
        try:
            res = self.rpc.trendbars(
                self.account_id,
                self.symbol_id,
                from_ms,
                now_ms,
                MODEL.ProtoOATrendbarPeriod.H1,
                timeout=60
            )
            bars_res = MSG.ProtoOAGetTrendbarsRes()
            bars_res.ParseFromString(res)
            
            now = time.time()
            bars = []
            
            for tb in bars_res.trendbar:
                ts = int(tb.utcTimestampInMinutes) * 60
                # Drop the forming bar (current hour)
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
                raise Exception(f"Only {len(bars)} bars, need > {floor}")
            
            return bars[-count:] if len(bars) > count else bars
            
        except Exception as e:
            raise Exception(f"closed_h1_bars failed: {e}")

def open_reader(symbol: str):
    """A read-only connection to whichever broker is configured.

    For cTrader, uses shared RPC broker service.
    Deliberately does NOT go through broker.open_broker(): that factory imports
    the trading adapters, and this process must not have them in its import
    graph at all.
    """
    which = os.environ.get("XPT_BROKER", "ctrader").strip().lower()
    if which == "ctrader":
        return CtReaderRPC(symbol, log=log).connect()
    if which == "mt5":
        from mt5_reader import Mt5Reader
        return Mt5Reader(symbol, log=log).connect()
    raise SystemExit(f"XPT_BROKER={which!r}; expected 'ctrader' or 'mt5'")


# ---------------------------------------------------------------- bars

def bars_path(symbol: str) -> str:
    return os.path.join(DATA, f"{symbol}_H1.csv")


def existing_bar_times(path: str) -> set:
    if not os.path.exists(path):
        return set()
    with open(path, newline="", encoding="utf-8") as fh:
        return {int(r["ts"]) for r in csv.DictReader(fh) if r.get("ts")}


def write_bars(symbol: str, bars) -> int:
    """Append only bars we do not already have. Dedupe on timestamp.

    `bars` are xpt_dip.Bar objects from whichever reader is in use, so this
    function never learns which broker they came from. Note that MT5 timestamps
    are broker server time and cTrader's are UTC — the column is labelled
    `broker_time` for that reason. The rule uses bar ORDER only, so the
    difference does not affect a decision, but it does affect anyone reading
    the file later. Do not silently "fix" one to match the other.
    """
    path = bars_path(symbol)
    have = existing_bar_times(path)
    new = not os.path.exists(path)
    added = 0
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["ts", "broker_time", "open", "high", "low", "close"])
        for b in bars:
            if b.ts in have:
                continue
            w.writerow([b.ts, utcs(b.ts), f"{b.o:.4f}", f"{b.h:.4f}",
                        f"{b.l:.4f}", f"{b.c:.4f}"])
            have.add(b.ts)
            added += 1
    return added


def check_gaps(symbol: str) -> None:
    """A recorder that quietly stops is worse than no recorder. Say so loudly."""
    path = bars_path(symbol)
    if not os.path.exists(path):
        return
    with open(path, newline="", encoding="utf-8") as fh:
        ts = sorted(int(r["ts"]) for r in csv.DictReader(fh) if r.get("ts"))
    if len(ts) < 3:
        return
    gaps = []
    for a, b in zip(ts, ts[1:]):
        hours = (b - a) / 3600.0
        # Weekends are expected: the metals market closes Friday and reopens
        # Sunday evening, about 48-50 hours. Anything else is a gap worth naming.
        if hours > 1.5 and not (46 <= hours <= 52):
            gaps.append((a, b, hours))
    log(f"{symbol}: {len(ts)} bars, {utcs(ts[0])} -> {utcs(ts[-1])}, "
        f"{len(gaps)} unexplained gap(s)")
    for a, b, h in gaps[-5:]:
        log(f"  gap {h:.0f}h  {utcs(a)} -> {utcs(b)}")


def utcs(ts: int) -> str:
    return dt.datetime.utcfromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------- spread

def sample_spread(readers) -> None:
    """One row per symbol per call. This is the file GATE 1 is decided on."""
    path = os.path.join(DATA, "spread.csv")
    new = not os.path.exists(path)
    stamp = dt.datetime.now(dt.timezone.utc)
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["utc", "hour_utc", "dow", "symbol", "bid", "ask",
                        "spread_abs", "spread_bp"])
        for name, reader in readers.items():
            try:
                bid, ask, bp = reader.tick()
            except Exception:
                # A stale or missing quote is not a row. Recording the last
                # known price as though it were current is how a spread study
                # ends up describing a market that was closed.
                continue
            w.writerow([stamp.strftime("%Y-%m-%d %H:%M:%S"), stamp.hour,
                        stamp.strftime("%a"), name, f"{bid:.4f}", f"{ask:.4f}",
                        f"{ask - bid:.4f}", f"{bp:.2f}"])


def spread_summary() -> None:
    path = os.path.join(DATA, "spread.csv")
    if not os.path.exists(path):
        log("no spread samples yet")
        return
    by_symbol = {}
    for r in csv.DictReader(open(path, newline="", encoding="utf-8")):
        by_symbol.setdefault(r["symbol"], []).append(float(r["spread_bp"]))
    for sym, vals in sorted(by_symbol.items()):
        vals.sort()
        n = len(vals)
        mean = sum(vals) / n
        med = vals[n // 2]
        p90 = vals[int(n * 0.90)]
        flag = ""
        if sym.startswith("XPT"):
            flag = ("   <-- ASSUMED 11.0 bp in the backtest"
                    + ("  ** WORSE — see GATE 1 **" if mean > 13 else ""))
        log(f"{sym}: n={n}  mean {mean:.1f} bp  median {med:.1f}  p90 {p90:.1f}{flag}")


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description="XPTUSD bar and spread recorder")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--backfill", action="store_true",
                    help="pull as much H1 history as the broker will serve")
    ap.add_argument("--summary", action="store_true",
                    help="print the spread summary and exit (no connection)")
    ap.add_argument("--interval", type=int, default=60)
    ap.add_argument("--only-traded", action="store_true",
                    help="skip the other metals (one connection instead of four)")
    args = ap.parse_args()

    if args.summary:
        spread_summary()
        return 0

    load_config()
    symbol = os.environ.get("XPT_SYMBOL", "XPTUSD")
    names = [symbol] + ([] if args.only_traded
                        else [s for s in EXTRA if s != symbol])

    # One reader per symbol. On cTrader that is one socket each; if that is more
    # than the box should hold, --only-traded records just the instrument the
    # strategy actually trades, which is the one that decides GATE 1 anyway.
    readers = {}
    for name in names:
        try:
            readers[name] = open_reader(name)
        except Exception as e:
            log(f"{name}: could not open a reader ({e})")
            if name == symbol:
                return 1
    if not readers:
        return 1

    try:
        depth = 5000 if args.backfill else 400
        for name, reader in readers.items():
            try:
                bars = reader.closed_h1_bars(depth, minimum=1)
            except Exception as e:
                log(f"{name}: no H1 history ({e})")
                continue
            log(f"{name}: +{write_bars(name, bars)} H1 bars")
            if args.backfill:
                check_gaps(name)

        while True:
            sample_spread(readers)
            if args.once:
                break
            time.sleep(max(10, args.interval))
            if dt.datetime.now(dt.timezone.utc).minute < 2:
                for name, reader in readers.items():
                    try:
                        write_bars(name, reader.closed_h1_bars(48, minimum=1))
                    except Exception as e:
                        log(f"{name}: hourly top-up failed ({e})")
    except KeyboardInterrupt:
        pass
    finally:
        for reader in readers.values():
            try:
                reader.close()
            except Exception:
                pass

    spread_summary()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
