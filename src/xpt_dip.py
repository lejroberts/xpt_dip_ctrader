"""
xpt_dip.py — buy a one-day dip inside a multi-day uptrend, platinum, long only.

Derived from 11,450 hourly PL=F bars (Aug 2024 – Aug 2026). Net of an 11 bp
round-trip spread it returns +10.4 bp per trade over 133 trades; the identical
trailing exit with no entry filter returns -10.9 bp (t = -3.23) over 1,497.

The evidence is suggestive, not conclusive: net t is 0.70. Run it on the demo
account with the daily loss cap on. See the write-up for everything wrong with it.

Two things this module deliberately does NOT do:
  - it never shorts
  - it never returns a signal without a stop attached

Drop next to pairs_ctrader.py; it has no broker dependency and is unit-testable
against a list of bars.
"""
from dataclasses import dataclass
from typing import List, Optional, Sequence

# ---------------------------------------------------------------- parameters
TREND_HOURS   = 72     # simple average of closes defining "the trend"
TREND_SLOPE_H = 24     # the average must be above where it was this long ago
DIP_HOURS     = 24     # lookback for "has it pulled back"
DIP_DEPTH     = 0.40   # close must sit in the bottom 40% of that range
ATR_HOURS     = 24
STOP_ATR_MULT = 1.45   # initial stop and trail distance
MAX_HOLD_H    = 72     # give up after three days
WARMUP        = TREND_HOURS + DIP_HOURS + 10


@dataclass(frozen=True)
class Bar:
    ts: int            # epoch seconds, bar open
    o: float
    h: float
    l: float
    c: float


@dataclass(frozen=True)
class Signal:
    action: str        # "BUY" or "FLAT"
    price: float       # the close the decision was made on
    stop: float        # always populated on BUY — send it WITH the order
    atr: float
    reason: str


def _sma(bars: Sequence[Bar], end: int, n: int) -> Optional[float]:
    if end + 1 < n:
        return None
    return sum(b.c for b in bars[end - n + 1:end + 1]) / n


def atr(bars: Sequence[Bar], end: int, n: int = ATR_HOURS) -> Optional[float]:
    if end < n:
        return None
    tot = 0.0
    for i in range(end - n + 1, end + 1):
        pc = bars[i - 1].c
        tot += max(bars[i].h - bars[i].l, abs(bars[i].h - pc), abs(bars[i].l - pc))
    return tot / n


def range_position(bars: Sequence[Bar], end: int, n: int = DIP_HOURS) -> Optional[float]:
    """Where the close sits between the low and high of the last n bars. 0 = the low."""
    if end + 1 < n:
        return None
    w = bars[end - n + 1:end + 1]
    lo = min(b.l for b in w)
    hi = max(b.h for b in w)
    if hi <= lo:
        return 0.5
    return (bars[end].c - lo) / (hi - lo)


def evaluate(bars: Sequence[Bar], end: Optional[int] = None) -> Signal:
    """Decide on the close of bars[end]. Pure function — no clock, no broker."""
    if end is None:
        end = len(bars) - 1
    if end < WARMUP:
        return Signal("FLAT", bars[end].c, 0.0, 0.0, "warming up")

    c = bars[end].c
    ma_now = _sma(bars, end, TREND_HOURS)
    ma_then = _sma(bars, end - TREND_SLOPE_H, TREND_HOURS)
    a = atr(bars, end)
    if ma_now is None or ma_then is None or not a:
        return Signal("FLAT", c, 0.0, 0.0, "insufficient history")

    # 1. the trend gate — price above a rising multi-day average
    if c <= ma_now:
        return Signal("FLAT", c, 0.0, a, f"below the {TREND_HOURS}h average")
    if ma_now <= ma_then:
        return Signal("FLAT", c, 0.0, a, f"{TREND_HOURS}h average not rising")

    # 2. the dip trigger — down over a day, and low in that day's range
    day_ago = bars[end - DIP_HOURS].c
    if c >= day_ago:
        return Signal("FLAT", c, 0.0, a, "no pullback: 24h return is positive")
    pos = range_position(bars, end)
    if pos is None or pos >= DIP_DEPTH:
        return Signal("FLAT", c, 0.0, a,
                      f"pullback too shallow: {pos:.0%} of the 24h range")

    stop = c - STOP_ATR_MULT * a
    return Signal("BUY", c, stop, a,
                  f"dip to {pos:.0%} of the 24h range, {TREND_HOURS}h trend up")


def trail(stop: float, bars: Sequence[Bar], entry_idx: int, now_idx: int) -> float:
    """Ratchet only. The stop moves toward price and never away from it."""
    a = atr(bars, now_idx) or 0.0
    if not a:
        return stop
    peak = max(b.h for b in bars[entry_idx:now_idx + 1])
    return max(stop, peak - STOP_ATR_MULT * a)


def should_exit(bars: Sequence[Bar], entry_idx: int, now_idx: int, stop: float):
    """Returns (exit?, why). Check on every closed bar."""
    if bars[now_idx].l <= stop:
        return True, "stop"
    if now_idx - entry_idx >= MAX_HOLD_H:
        return True, "max hold"
    return False, ""


def size_lots(equity: float, risk_frac: float, entry: float, stop: float,
              contract_oz: float, lot_step: float, min_lot: float) -> float:
    """Size from the stop, never from a fixed clip. contract_oz and the step come
    from the broker's own symbol metadata — never from a hardcoded table."""
    per_lot_risk = (entry - stop) * contract_oz
    if per_lot_risk <= 0:
        return 0.0
    raw = (equity * risk_frac) / per_lot_risk
    lots = (raw // lot_step) * lot_step
    return lots if lots >= min_lot else 0.0


if __name__ == "__main__":
    import csv, sys, datetime as dt
    path = sys.argv[1] if len(sys.argv) > 1 else "pl_hourly.csv"
    bars = []
    for r in csv.DictReader(open(path)):
        t = dt.datetime.strptime(r["utc"], "%Y-%m-%d %H:%M")
        bars.append(Bar(int(t.timestamp()), float(r["open"]), float(r["high"]),
                        float(r["low"]), float(r["close"])))
    fires = 0
    for i in range(WARMUP, len(bars)):
        s = evaluate(bars, i)
        if s.action == "BUY":
            fires += 1
            ts = dt.datetime.utcfromtimestamp(bars[i].ts)
            print(f"{ts:%Y-%m-%d %H:%M}  BUY {s.price:8.2f}  stop {s.stop:8.2f} "
                  f"({s.price - s.stop:5.2f} wide)  {s.reason}")
    print(f"\n{fires} signals over {len(bars) - WARMUP} bars "
          f"({fires / (len(bars) - WARMUP) * 100:.1f}% of hours)")
