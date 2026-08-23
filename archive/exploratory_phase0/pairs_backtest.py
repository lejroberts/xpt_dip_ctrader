"""pairs_backtest.py — multi-year 4h relative-value backtest across ALL metal pairs.
Validates the pairs effect on YEARS of data (vs 60d of 5m). Train/test + bootstrap + cost stress.
4h params (reasoned): L=40 bars (~6.7 trading days), Z_IN=2, Z_OUT=0.3, Z_STOP=4, MAXHOLD=30."""
import itertools, numpy as np, pairs_core as PC
TF="4h"; CFG=dict(L=40,Z_IN=2.0,Z_OUT=0.3,Z_STOP=4.0,MAXHOLD=30)
metals=["platinum","gold","silver","palladium","copper"]
pairs=list(itertools.combinations(metals,2))

# report span
d0=PC.load_close("gold","4h"); print(f"4h span: {d0.index.min().date()} -> {d0.index.max().date()}  ({len(d0)} bars)\n")
print(f"{'pair':<20}{'n':>5}{'win%':>6}{'net_bps':>9}{'gross':>7}{'cost':>6}{'shrp':>6} | {'trW%':>5}{'teW%':>6}{'te_bps':>8}")
allnet=[]; rows=[]
for A,B in pairs:
    df,tr=PC.run_pair(A,B,TF,CFG); m=PC.summarize(tr)
    if m["n"]<20: continue
    a,v,t=PC.split(df,tr); mtr,mte=PC.summarize(a),PC.summarize(t)
    allnet+=[x["net"] for x in tr]; rows.append((A,B,m,mtr,mte))
    print(f"{A+'/'+B:<20}{m['n']:>5}{m['win']*100:>5.0f}%{m['net_bps']:>+9.2f}{m['gross_bps']:>+7.1f}{m['cost_bps']:>6.1f}{m['sharpe']:>+6.1f} | "
          f"{mtr['win']*100:>4.0f}%{mte['win']*100:>5.0f}%{mte['net_bps']:>+8.2f}")
mean,lo,hi=PC.bootstrap(allnet)
print(f"\nPOOLED all pairs: net {mean:+.2f} bps/trade  95% CI [{lo:+.2f},{hi:+.2f}] -> {'EXCLUDES 0' if lo>0 else 'straddles 0'}  (N={len(allnet)})")
# cost stress on pooled
for mult in (1.5,2.0):
    ns=[]
    for A,B in pairs:
        _,tr=PC.run_pair(A,B,TF,CFG,cost_mult=mult); ns+=[x["net"] for x in tr]
    mm,ll,hh=PC.bootstrap(ns)
    print(f"  cost x{mult}: pooled {mm:+.2f} bps CI [{ll:+.2f},{hh:+.2f}]  {'ok' if ll>0 else 'fails'}")
