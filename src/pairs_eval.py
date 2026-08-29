"""pairs_eval.py — FORWARD-TEST scorecard. Scores only trades ENTERED on/after the frozen
forward-start date (journal/forward_start.txt) = genuinely out-of-sample as new data accrues.
Compare to backtest expectation (~+5.8 bps/trade, 61-66% win). Run after refreshing data.
  python3 pairs_eval.py"""
import os, pandas as pd
import pairs_core as PC, pairs_pipeline as PP
HERE=os.path.dirname(os.path.abspath(__file__))
fs=os.path.join(HERE,"journal","forward_start.txt")
if not os.path.exists(fs):
    print("No forward_start yet — run pairs_detect.py first."); raise SystemExit
start=pd.Timestamp(open(fs).read().strip())
if start.tzinfo is None: start=start.tz_localize("UTC")
print(f"=== FORWARD TEST (trades entered after {start}) ===")
allnet=[]
for A,B in PP.TRADEABLE:
    _,tr=PC.run_pair(A,B,PP.TF,PP.CONFIG)
    fwd=[t for t in tr if pd.Timestamp(t["entry_time"])>=start]
    m=PC.summarize(fwd); allnet+=[t["net"] for t in fwd]
    if m["n"]==0: print(f"{A+'/'+B:<16} no forward trades yet"); continue
    print(f"{A+'/'+B:<16} n={m['n']:>3} win={m['win']*100:>4.0f}% net={m['net_bps']:+.2f}bps  (backtest was +{7.7 if (A,B)==('gold','silver') else 3.6:.1f})")
if allnet:
    mean,lo,hi=PC.bootstrap(allnet)
    print(f"\nPOOLED forward: {mean:+.2f} bps/trade  95% CI [{lo:+.2f},{hi:+.2f}]  N={len(allnet)}")
    print("(Backtest pooled was +5.8 bps. Watch whether forward stays positive as N grows.)")
else:
    print("\nNo forward trades yet — pull newer data past the forward-start date, then re-run.")
