"""pairs_detect.py — LIVE signal generator for the tradeable metal pairs.
Run after refreshing data (see PAIRS_REFRESH.md). For each TRADEABLE pair it computes the
current z-score + what the strategy says to do NOW, appends a timestamped row to
journal/pairs_live.csv (the real-time forward record), and writes a standalone HTML dashboard.
  python3 pairs_detect.py"""
import os, csv, datetime as dt, pandas as pd
import pairs_core as PC, pairs_pipeline as PP
HERE=os.path.dirname(os.path.abspath(__file__)); J=os.path.join(HERE,"journal")
os.makedirs(J,exist_ok=True)
now=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
rows=[]
for A,B in PP.TRADEABLE:
    st=PC.live_state(A,B,PP.TF,PP.CONFIG); st["run_utc"]=now; rows.append(st)
    print(f"{st['pair']:<16} z={st['z']:+.2f}  pos={st['position']:<12} -> {st['action']}  (last bar {st['last_bar']})")
# append to forward journal
live=os.path.join(J,"pairs_live.csv"); new=not os.path.exists(live)
with open(live,"a",newline="") as f:
    w=csv.DictWriter(f,fieldnames=["run_utc","pair","last_bar","z","position","bars_in_pos","action","priceA","priceB","spread"])
    if new: w.writeheader()
    for r in rows: w.writerow({k:r.get(k) for k in w.fieldnames})
# freeze forward-test start once
fs=os.path.join(J,"forward_start.txt")
if not os.path.exists(fs):
    open(fs,"w").write(max(str(r["last_bar"]) for r in rows))
    print("forward-test start frozen at", open(fs).read().strip())
# standalone HTML dashboard
def badge(z):
    return "#c0392b" if abs(z)>=PP.CONFIG["Z_IN"] else ("#e67e22" if abs(z)>=1 else "#27ae60")
cards="".join(f"""<div style='border:1px solid #ddd;border-radius:10px;padding:16px;margin:8px;display:inline-block;min-width:230px;font-family:system-ui'>
<div style='font-size:18px;font-weight:600'>{r['pair']}</div>
<div style='font-size:34px;color:{badge(r['z'])};font-weight:700'>z {r['z']:+.2f}</div>
<div>position: <b>{r['position']}</b></div><div style='margin-top:6px;font-size:13px'>{r['action']}</div>
<div style='color:#888;font-size:11px;margin-top:8px'>last bar {r['last_bar']}</div></div>""" for r in rows)
html=f"""<!doctype html><meta charset=utf-8><title>Metal Pairs — Live</title>
<body style='font-family:system-ui;margin:24px'><h2>Metal pairs — live signals</h2>
<p style='color:#666'>Generated {now} · |z|&ge;{PP.CONFIG['Z_IN']} = actionable (red). Config L={PP.CONFIG['L']}, Z_IN={PP.CONFIG['Z_IN']}, Z_OUT={PP.CONFIG['Z_OUT']}, stop {PP.CONFIG['Z_STOP']}, max-hold {PP.CONFIG['MAXHOLD']} bars.</p>
{cards}<p style='color:#999;font-size:12px;margin-top:20px'>Forward-test scorecard: run <code>python3 pairs_eval.py</code>. Refresh data: see PAIRS_REFRESH.md.</p></body>"""
open(os.path.join(J,"pairs_dashboard.html"),"w").write(html)
print("\nwrote journal/pairs_live.csv (+1 row/pair) and journal/pairs_dashboard.html")
