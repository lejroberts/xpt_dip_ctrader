"""forward_report.py — REALIZED forward-test scorecard from the bot's own trade journal.
The live bots append every closed trade to journal/forward_trades.csv (real fills, real cost).
This scores them vs the backtest benchmark. Distinct from pairs_eval.py (idealized on Yahoo bars).
  python3 forward_report.py"""
import os, csv, numpy as np
HERE=os.path.dirname(os.path.abspath(__file__)); f=os.path.join(HERE,"journal","forward_trades.csv")
if not os.path.exists(f):
    print("No journal/forward_trades.csv yet — the live bot writes it as trades close."); raise SystemExit
rows=list(csv.DictReader(open(f)))
if not rows: print("Journal empty."); raise SystemExit
def num(x):
    try: return float(x)
    except: return None
by={}
for r in rows:
    by.setdefault(r["pair"],[]).append(r)
print(f"=== REALIZED FORWARD TRADES (from live fills) — {len(rows)} closed ===")
print(f"{'pair':<16}{'n':>4}{'win%':>6}{'gross_bps':>11}{'tot_bps':>9}{'realised$':>11}{'cost_bps':>10}")
alln=[]
for pair,rs in by.items():
    nets=[num(r.get('gross_bps') if r.get('gross_bps') is not None else r.get('net_bps'))
          for r in rs if num(r.get('gross_bps') if r.get('gross_bps') is not None else r.get('net_bps')) is not None]
    if not nets: continue
    a=np.array(nets); alln+=nets
    usd=[num(r.get('realised_usd')) for r in rs if num(r.get('realised_usd')) is not None]
    cb=[num(r.get('cost_bps')) for r in rs if num(r.get('cost_bps')) is not None]
    print(f"{pair:<16}{len(a):>4}{(a>0).mean()*100:>5.0f}%{a.mean():>+11.2f}{a.sum():>+9.1f}"
          f"{(sum(usd) if usd else float('nan')):>+11.2f}{(np.mean(cb) if cb else float('nan')):>10.2f}")
if alln:
    a=np.array(alln)
    allc=[num(r.get('cost_bps')) for r in rows if num(r.get('cost_bps')) is not None]
    net = a.mean() - (np.mean(allc) if allc else 0.0)
    print(f"\nPOOLED realized: n={len(a)} win={(a>0).mean()*100:.0f}% "
          f"gross={a.mean():+.2f} bps/trade" + (f"  cost={np.mean(allc):.2f}  NET={net:+.2f} bps/trade" if allc else ""))
    print("Benchmark to beat (backtest): ~60-66% win, +5.8 bps/trade pooled NET of cost.")
    print("Compare the NET line, not gross. gross_bps excludes spread and commission;")
    print("cost_bps is measured from the broker's own realised money, not assumed.")
