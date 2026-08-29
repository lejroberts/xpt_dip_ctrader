"""pairs_validate.py — THE GATE for the 5-min relative-value strategy.
Per-pair full/train/test, pooled bootstrap CI, cost stress. No result is reportable otherwise.
  python3 pairs_validate.py"""
import pairs_core as PC, pairs_pipeline as PP
print(f"=== PAIRS GATE (5m, L={PP.CONFIG['L']} Z_IN={PP.CONFIG['Z_IN']}) ===")
print(f"{'pair':<20}{'n':>5}{'win%':>6}{'net_bps':>9}{'gross':>7}{'cost':>6}{'shrp':>6} | {'trW%':>5}{'teW%':>6}{'te_bps':>8}")
allnet=[]
for A,B in PP.PAIRS:
    df,tr,m=PP.run(A,B)
    if m["n"]<20:
        print(f"{A+'/'+B:<20}{m['n']:>5}  (too few trades)"); continue
    a,v,t=PC.split(df,tr); mtr,mte=PC.summarize(a),PC.summarize(t)
    allnet+=[x["net"] for x in tr]
    print(f"{A+'/'+B:<20}{m['n']:>5}{m['win']*100:>5.0f}%{m['net_bps']:>+9.2f}{m['gross_bps']:>+7.1f}{m['cost_bps']:>6.1f}{m['sharpe']:>+6.1f} | "
          f"{mtr['win']*100:>4.0f}%{mte['win']*100:>5.0f}%{mte['net_bps']:>+8.2f}")
mean,lo,hi=PC.bootstrap(allnet)
print(f"\nPOOLED net {mean:+.2f} bps/trade  95% CI [{lo:+.2f},{hi:+.2f}] -> {'EXCLUDES 0' if lo>0 else 'straddles 0'}  (N={len(allnet)})")
for mult in (1.5,2.0):
    ns=[]
    for A,B in PP.PAIRS:
        _,tr,_=PP.run(A,B,cost_mult=mult); ns+=[x["net"] for x in tr]
    mm,ll,hh=PC.bootstrap(ns)
    print(f"  cost x{mult}: pooled {mm:+.2f} bps CI [{ll:+.2f},{hh:+.2f}]  {'ok' if ll>0 else 'fails'}")
print("\nGate: a pair is tradeable if win>55%, net_bps>0 full AND test, and pooled survives 2x cost.")
