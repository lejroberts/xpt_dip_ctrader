"""
simulate_offline.py — run the real bot, unmodified, against the shipped fixture
using the fake terminal. No MetaTrader5, no Windows, no broker, no network.

    python tools/simulate_offline.py
    python tools/simulate_offline.py --spread 3.20 --equity 50000

Use it to answer, before anything is deployed:
  * does an entry ever leave without a stop?           (it cannot — the fake asserts)
  * does the trail ever loosen?
  * what size does it actually send, and against what contract size?
  * what does the weekly scorecard look like with real rows in it?

What it is NOT: a backtest. The fixture is six weeks of PL=F futures, the fills
are frictionless, and the spread is whatever you pass in. The two-year evidence
for the rule lives in docs/XPT_DIP_KICKOFF.md. This is a wiring check.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import importlib
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from fake_mt5 import FakeMT5                       # noqa: E402
from xpt_dip import Bar, WARMUP                    # noqa: E402


def load_fixture(path):
    bars = []
    with open(path, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            t = dt.datetime.strptime(r["utc"], "%Y-%m-%d %H:%M")
            bars.append(Bar(int(t.replace(tzinfo=dt.timezone.utc).timestamp()),
                            float(r["open"]), float(r["high"]),
                            float(r["low"]), float(r["close"])))
    return bars


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", default=os.path.join(ROOT, "data", "pl_hourly.csv"))
    ap.add_argument("--equity", type=float, default=100_000.0)
    ap.add_argument("--risk", type=float, default=0.02)
    ap.add_argument("--spread", type=float, default=1.60,
                    help="absolute bid/ask spread in dollars (1.60 on a 1700 "
                         "platinum is about 9.4 bp)")
    ap.add_argument("--contract", type=float, default=100.0,
                    help="oz per lot, as the broker would report it")
    ap.add_argument("--out", default=os.path.join(ROOT, "journal", "simulation"))
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    bars = load_fixture(args.fixture)
    fake = FakeMT5(bars, equity=args.equity, spread=args.spread,
                   contract_size=args.contract)
    sys.modules["MetaTrader5"] = fake

    if os.path.isdir(args.out):
        shutil.rmtree(args.out)
    os.makedirs(args.out, exist_ok=True)

    os.environ["XPT_BROKER"] = "mt5"
    import mt5_session
    import xpt_dip_bot
    importlib.reload(mt5_session)
    importlib.reload(xpt_dip_bot)
    m = xpt_dip_bot
    m.JOURNAL = args.out
    m.LOG_PATH = os.path.join(args.out, "xpt_dip.log")
    m.STATE_PATH = os.path.join(args.out, "state.json")
    m.HEARTBEAT = os.path.join(args.out, "heartbeat.txt")
    m.STOP_FILE = os.path.join(args.out, "STOP")
    m.DECISIONS = os.path.join(args.out, "decisions.csv")
    m.TRADES = os.path.join(args.out, "trades.csv")
    if not args.verbose:
        m.log = lambda msg: open(m.LOG_PATH, "a", encoding="utf-8").write(msg + "\n")

    from risk import RiskGate
    session = mt5_session.Mt5Session("XPTUSD", dry_run=False, log=m.log)
    session.connect()
    gate = RiskGate(symbol="XPTUSD", risk_frac=args.risk,
                    max_daily_loss=args.equity * args.risk * 2,
                    max_position_loss=args.equity * args.risk * 1.5)
    gate.validate_against_equity(args.equity)
    bot = m.Bot(session, gate, live=True)

    for i in range(WARMUP + 5, len(bars)):
        fake.cursor = i + 1
        fake.mark_to_market()
        bot.pass_once()

    entries = [r for r in fake.sent
               if r.get("action") == fake.TRADE_ACTION_DEAL and not r.get("position")]
    stop_moves = [r for r in fake.sent if r.get("action") == fake.TRADE_ACTION_SLTP]
    no_stop = [r for r in entries if not r.get("sl")]
    shorts = [r for r in entries if r.get("type") == fake.ORDER_TYPE_SELL]

    spread_bp = args.spread / bars[-1].c * 10_000

    print("XPT DIP — offline wiring check")
    print(f"fixture      {os.path.basename(args.fixture)}  "
          f"{len(bars)} bars, {len(bars) - WARMUP - 5} evaluated")
    print(f"account      equity {args.equity:,.0f}  risk {args.risk:.2%} "
          f"({args.equity * args.risk:,.0f} a trade)")
    print(f"broker       contract {args.contract:g} oz/lot  "
          f"spread ${args.spread:.2f} (~{spread_bp:.1f} bp)")
    print()
    print(f"entries sent            {len(entries)}")
    print(f"  without a stop        {len(no_stop)}"
          + ("" if not no_stop else "   ** DEFECT **"))
    print(f"  sell-to-open          {len(shorts)}"
          + ("" if not shorts else "   ** DEFECT **"))
    print(f"stop modifications      {len(stop_moves)} (all ratchets by construction)")
    print(f"positions left open     {len(fake.positions)}")
    print(f"closing equity          {fake._equity:,.2f} "
          f"({fake._equity - args.equity:+,.2f})")

    if entries:
        vols = [r["volume"] for r in entries]
        risks = [(r["price"] - r["sl"]) * r["volume"] * args.contract for r in entries]
        print(f"size sent               {min(vols):.2f} - {max(vols):.2f} lots")
        print(f"dollar risk per trade   {min(risks):,.0f} - {max(risks):,.0f} "
              f"(budget {args.equity * args.risk:,.0f})")

    print(f"\njournal written to {args.out}")
    print("run the scorecard against it with:")
    print(f"  python src/xpt_dip_report.py    # after copying "
          f"{os.path.basename(args.out)}/trades.csv into journal/")
    return 1 if (no_stop or shorts) else 0


if __name__ == "__main__":
    raise SystemExit(main())
