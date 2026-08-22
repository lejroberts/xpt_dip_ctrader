"""pairs_dashboard.py — self-contained metrics dashboard for the pairs strategy.
Reads data/*_5m.csv + journal/forward_start.txt, computes live z/position and the trade history,
writes journal/dashboard.html (auto-refresh, Chart.js). Run after pairs_detect / data refresh.
  python3 pairs_dashboard.py"""
import os, json, datetime as dt
import pandas as pd, pairs_core as PC, pairs_pipeline as PP
HERE=os.path.dirname(os.path.abspath(__file__)); J=os.path.join(HERE,"journal")
fs=os.path.join(J,"forward_start.txt")
start=pd.Timestamp(open(fs).read().strip()) if os.path.exists(fs) else None
if start is not None and start.tzinfo is None: start=start.tz_localize("UTC")

cards=[]; curves={}; combined=[]
for A,B in PP.TRADEABLE:
    st=PC.live_state(A,B,PP.TF,PP.CONFIG)
    df,tr=PC.run_pair(A,B,PP.TF,PP.CONFIG); m=PC.summarize(tr)
    fwd=[t for t in tr if start is not None and pd.Timestamp(t["entry_time"])>=start]
    mf=PC.summarize(fwd)
    cum=0; pts=[]
    for t in sorted(tr,key=lambda x:x["exit_time"]):
        cum+=t["net"]*1e4; pts.append({"x":str(pd.Timestamp(t["exit_time"])),"y":round(cum,1)})
        combined.append((pd.Timestamp(t["exit_time"]),t["net"]*1e4))
    curves[f"{A}/{B}"]=pts
    cards.append(dict(pair=f"{A}/{B}",z=st["z"],pos=st["position"],action=st["action"],
        last=str(st["last_bar"]),n=m["n"],win=round(m["win"]*100),net=round(m["net_bps"],2),
        sharpe=round(m["sharpe"],1),fn=mf["n"],fwin=round(mf["win"]*100) if mf["n"] else None,
        fnet=round(mf["net_bps"],2) if mf["n"] else None))
combined.sort(); cc=0; comb=[]
for x,y in combined: cc+=y; comb.append({"x":str(x),"y":round(cc,1)})
now=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

def card_html(c):
    col="#c0392b" if abs(c["z"])>=PP.CONFIG["Z_IN"] else ("#e67e22" if abs(c["z"])>=1 else "#27ae60")
    fwd=f"<div style='margin-top:6px;font-size:12px;color:#555'>fwd: {c['fn']} trades"+(f", {c['fwin']}% win, {c['fnet']:+} bps" if c['fn'] else " — none yet")+"</div>"
    return f"""<div class=card><div class=pair>{c['pair']}</div>
      <div class=z style='color:{col}'>z {c['z']:+.2f}</div>
      <div>position: <b>{c['pos']}</b></div>
      <div class=act>{c['action']}</div>
      <div class=stat>backtest: {c['n']} trades · {c['win']}% win · {c['net']:+} bps · Sharpe {c['sharpe']}</div>
      {fwd}<div class=ts>last bar {c['last']}</div></div>"""

html=f"""<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=300>
<title>Metal Pairs — Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
<style>body{{font-family:system-ui;margin:22px;background:#fafafa;color:#222}}
.card{{display:inline-block;vertical-align:top;background:#fff;border:1px solid #e3e3e3;border-radius:12px;padding:16px 18px;margin:8px;min-width:270px;box-shadow:0 1px 3px #0001}}
.pair{{font-size:17px;font-weight:600}}.z{{font-size:36px;font-weight:800;margin:2px 0}}
.act{{font-size:13px;margin:6px 0;color:#333}}.stat{{font-size:12px;color:#666;margin-top:8px}}
.ts{{font-size:11px;color:#999;margin-top:8px}}h2{{margin:0 0 2px}}</style>
<body><h2>Metal pairs — relative-value dashboard</h2>
<div style='color:#666;font-size:13px'>generated {now} · auto-refresh 5m · config L={PP.CONFIG['L']} Z_IN={PP.CONFIG['Z_IN']} Z_OUT={PP.CONFIG['Z_OUT']} stop {PP.CONFIG['Z_STOP']} · |z|&ge;{PP.CONFIG['Z_IN']}=actionable</div>
<div style='margin:10px 0'>{''.join(card_html(c) for c in cards)}</div>
<div class=card style='display:block;max-width:900px'><b>Cumulative net P&L (bps)</b> — backtest history; forward trades extend the right edge as data grows
<canvas id=ch height=90></canvas></div>
<script>
const curves={json.dumps(curves)}, comb={json.dumps(comb)};
const ds=[{{label:'combined',data:comb,borderColor:'#2c3e50',borderWidth:2,pointRadius:0,tension:.15}}];
const cols={{'gold/silver':'#c9a227','platinum/gold':'#7f8c8d'}};
for(const k in curves) ds.push({{label:k,data:curves[k],borderColor:cols[k]||'#3498db',borderWidth:1,pointRadius:0,tension:.15,borderDash:[4,3]}});
new Chart(document.getElementById('ch'),{{type:'line',data:{{datasets:ds}},
 options:{{parsing:{{xAxisKey:'x',yAxisKey:'y'}},scales:{{x:{{type:'time',time:{{unit:'week'}},ticks:{{maxTicksLimit:8}}}},y:{{title:{{display:true,text:'cum net bps'}}}}}},plugins:{{legend:{{labels:{{boxWidth:12}}}}}}}}}});
</script>
<p style='color:#999;font-size:12px'>Forward scorecard grows as you refresh data past the frozen start. Paper only until confirmed.</p>
</body>"""
open(os.path.join(J,"dashboard.html"),"w").write(html)
print("wrote journal/dashboard.html")
for c in cards: print(f"  {c['pair']:<16} z={c['z']:+.2f} {c['pos']:<12} bt {c['win']}%/{c['net']:+}bps")
