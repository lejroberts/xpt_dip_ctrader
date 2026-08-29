"""
xpt_dip_report.py — the weekly scorecard. Reads only what actually happened.

    python src/xpt_dip_report.py
    python src/xpt_dip_report.py --days 7

It reports the live record against the backtest hypothesis, and it does not
flatter it. The rule to follow when reading the output: the backtest numbers are
a hypothesis, the live numbers are evidence, and the two are printed side by side
precisely so nobody quotes the hypothesis as a result.

The single most important line is STOPS ATTACHED AT ENTRY. It must read 100%.
Anything else is a defect that stops the bot, not a statistic.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import statistics
from typing import List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOURNAL = os.path.join(ROOT, "journal")
SPREAD = os.path.join(ROOT, "data", "live", "spread.csv")

# The hypothesis, frozen. 11,450 hourly PL=F bars, Aug 2024 - Aug 2026.
BACKTEST = {
    "trades": 133,
    "gross_bp": 21.4,
    "net_bp": 10.4,
    "assumed_cost_bp": 11.0,
    "win_rate": 0.38,
    "median_hold_h": 5,
    "max_dd_bp": -1075,
    "months_positive": "15 of 24",
    "net_t": 0.70,
    "signal_rate": 0.046,
    "control_net_bp": -10.9,      # same exit, no entry filter, t = -3.23
}


def rows(path: str) -> List[dict]:
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def num(r: dict, k: str, default=None):
    v = (r.get(k) or "").strip().rstrip("%")
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def rule(title: str) -> None:
    print(f"\n{title}\n" + "-" * len(title))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=0,
                    help="only trades entered in the last N days (0 = all)")
    ap.add_argument("--journal", default=JOURNAL,
                    help="directory holding trades.csv and decisions.csv "
                         "(use journal/simulation to score an offline run)")
    args = ap.parse_args()

    global TRADES, DECISIONS
    TRADES = os.path.join(args.journal, "trades.csv")
    DECISIONS = os.path.join(args.journal, "decisions.csv")

    trades = rows(TRADES)
    if args.days:
        cut = dt.datetime.utcnow() - dt.timedelta(days=args.days)
        trades = [t for t in trades
                  if (t.get("entry_utc") or "") >= cut.strftime("%Y-%m-%d %H:%M")]

    window = f"last {args.days} days" if args.days else "all time"
    print(f"XPT DIP — live scorecard ({window})")
    print(f"generated {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC")

    # ---------------------------------------------------- measured spread
    rule("MEASURED COST")
    spreads = [num(r, "spread_bp") for r in rows(SPREAD)
               if (r.get("symbol") or "").startswith("XPT")]
    spreads = [s for s in spreads if s is not None]
    measured_cost = BACKTEST["assumed_cost_bp"]
    if spreads:
        spreads.sort()
        mean_sp = sum(spreads) / len(spreads)
        measured_cost = mean_sp          # one crossing in, one out == one spread
        print(f"observed XPT spread   n={len(spreads):,}  mean {mean_sp:.1f} bp  "
              f"median {spreads[len(spreads) // 2]:.1f}  "
              f"p90 {spreads[int(len(spreads) * .9)]:.1f}")
        print(f"backtest assumed      {BACKTEST['assumed_cost_bp']:.1f} bp "
              "(IC Markets published average, never measured)")
        delta = mean_sp - BACKTEST["assumed_cost_bp"]
        verdict = ("cheaper than assumed" if delta < -0.5 else
                   "as assumed" if delta <= 1.0 else
                   "MORE EXPENSIVE than assumed")
        print(f"difference            {delta:+.1f} bp — {verdict}")
        if mean_sp > 13:
            print("\n  ** GATE 1: the measured spread is materially worse than the "
                  "\n     assumption the strategy's 10 bp net margin rests on. "
                  "\n     Stop and tell Leon. This is a useful result, not a failure. **")
    else:
        print("no spread samples recorded yet — run recorder.py. Until it has run, "
              "every 'net' number below is an assumption, not a measurement.")

    # ---------------------------------------------------- safety
    rule("SAFETY (these are pass/fail, not statistics)")
    attached = sum(1 for t in trades if (t.get("stop_attached_at_entry") or "") == "yes")
    n = len(trades)
    if n:
        pct = attached / n * 100
        print(f"stops attached at entry   {attached}/{n}  ({pct:.0f}%)"
              + ("" if pct == 100 else "   ** DEFECT — HALT THE BOT **"))
    else:
        print("stops attached at entry   no closed trades yet")
    shorts = [t for t in trades if num(t, "gross_bp") is not None
              and (t.get("entry_reason") or "").startswith("short")]
    print(f"sell-to-open trades       {len(shorts)}"
          + ("" if not shorts else "   ** DEFECT — HALT THE BOT **"))

    # ---------------------------------------------------- the record
    rule("THE LIVE RECORD")
    if not n:
        decisions = rows(DECISIONS)
        buys = [d for d in decisions if d.get("action") == "BUY"]
        refused = [d for d in decisions if d.get("action") == "REFUSED"]
        print(f"no closed trades yet. {len(decisions):,} bars evaluated, "
              f"{len(buys)} signals, {len(refused)} refused.")
        if decisions:
            rate = len(buys) / len(decisions)
            print(f"signal rate {rate:.1%} against a backtest "
                  f"{BACKTEST['signal_rate']:.1%} "
                  + ("(in line)" if 0.01 <= rate <= 0.10 else
                     "(** out of line — the filter may not be filtering **)"))
        return 0

    gross = [num(t, "gross_bp") for t in trades]
    gross = [g for g in gross if g is not None]
    profits = [num(t, "profit") for t in trades]
    profits = [p for p in profits if p is not None]
    holds = [num(t, "hold_hours") for t in trades]
    holds = [h for h in holds if h is not None]

    if gross:
        mean_gross = sum(gross) / len(gross)
        mean_net = mean_gross - measured_cost
        wins = sum(1 for g in gross if g > 0)
        print(f"trades              {n}")
        print(f"gross per trade     {mean_gross:+.1f} bp      "
              f"(backtest {BACKTEST['gross_bp']:+.1f})")
        print(f"net per trade       {mean_net:+.1f} bp      "
              f"(backtest {BACKTEST['net_bp']:+.1f}, at {measured_cost:.1f} bp cost)")
        print(f"win rate            {wins / len(gross):.0%}           "
              f"(backtest {BACKTEST['win_rate']:.0%})")
        print(f"total net           {mean_net * len(gross):+.0f} bp")
        if profits:
            print(f"account P&L         {sum(profits):+.2f}")
        if holds:
            print(f"median hold         {statistics.median(holds):.1f} h      "
                  f"(backtest {BACKTEST['median_hold_h']} h)")

        # Equity curve in bp, and the drawdown from its peak.
        eq, peak, dd = 0.0, 0.0, 0.0
        for g in gross:
            eq += g - measured_cost
            peak = max(peak, eq)
            dd = min(dd, eq - peak)
        print(f"max drawdown        {dd:+.0f} bp      "
              f"(backtest {BACKTEST['max_dd_bp']})")

        # A t-statistic on this many trades is decoration. Print it, label it.
        if len(gross) > 2:
            net = [g - measured_cost for g in gross]
            sd = statistics.stdev(net)
            t = (sum(net) / len(net)) / (sd / len(net) ** 0.5) if sd else 0.0
            print(f"t-statistic         {t:+.2f}          "
                  f"(backtest {BACKTEST['net_t']:+.2f} — neither is significance)")

    rule("EXITS")
    reasons = {}
    for t in trades:
        reasons[t.get("exit_reason") or "?"] = reasons.get(t.get("exit_reason") or "?", 0) + 1
    for k, v in sorted(reasons.items(), key=lambda kv: -kv[1]):
        print(f"  {k:<14} {v}")

    rule("HOW TO READ THIS")
    print("Expected and normal, do not change anything:")
    print("  a losing month (9 of 24 backtest months lost money)")
    print("  a week with no trades (the rule fires on ~5% of hours)")
    print("  four losers in a row (the win rate is 38%)")
    print("Genuinely broken, halt and escalate:")
    print("  stops attached below 100%, any short, any added-to position,")
    print("  more than ~3 signals a day for several days, spread above ~15 bp")
    print(f"\nThe control matters more than the result: the same trailing exit with")
    print(f"no entry filter returns {BACKTEST['control_net_bp']:+.1f} bp a trade "
          "(t = -3.23) over 1,497 trades.")
    print("If this bot's live net drifts toward that number, the filter is the")
    print("thing that stopped working, not the market.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
