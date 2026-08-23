"""
pairs_core.py — reusable engine for metal RELATIVE-VALUE (pairs) mean-reversion.
Timeframe-agnostic (works on *_5m.csv or *_4h.csv). Walk-forward safe, cost-aware.

Strategy: spread s_t = log(A_t) - log(B_t); z from PAST rolling window (excl. current bar).
  |z|>=Z_IN -> fade (z>0 short-spread=short A/long B; z<0 long-spread). Entry/exit at bar close.
  Exit: z reverts past Z_OUT, OR |z|>=Z_STOP, OR held>=MAXHOLD. One position per pair at a time.
PnL(return) = directional change in spread - round-trip cost of BOTH legs.
  leg cost = mult*(full_spread$ + commission$)/price   (IC Markets Raw defaults).
"""
from __future__ import annotations
import numpy as np, pandas as pd, os
HERE=os.path.dirname(os.path.abspath(__file__))

# IC Markets Raw, per oz: (full spread $, round-turn commission $). Copper is a rough est.
COSTS={"platinum":(0.90,0.07),"gold":(0.10,0.07),"silver":(0.02,0.0014),
       "palladium":(1.50,0.07),"copper":(0.0010,0.00002)}

DEFAULTS=dict(L=60, Z_IN=2.0, Z_OUT=0.3, Z_STOP=4.0, MAXHOLD=48)

def load_close(sym, tf="5m"):
    df=pd.read_csv(os.path.join(HERE,"data",f"{sym}_{tf}.csv"))
    df["dt"]=pd.to_datetime(df["timestamp"],unit="s",utc=True)
    return df.set_index("dt").sort_index()[["close"]].rename(columns={"close":sym})

def aligned(A,B,tf="5m"):
    return load_close(A,tf).join(load_close(B,tf),how="inner").dropna()

def run_pair(A,B,tf="5m",params=None,cost_mult=1.0):
    p=dict(DEFAULTS); p.update(params or {})
    L,ZI,ZO,ZS,MH=p["L"],p["Z_IN"],p["Z_OUT"],p["Z_STOP"],p["MAXHOLD"]
    df=aligned(A,B,tf); a=df[A].values; b=df[B].values; idx=df.index
    s=np.log(a)-np.log(b); n=len(s)
    ca=lambda pr:cost_mult*(COSTS[A][0]+COSTS[A][1])/pr
    cb=lambda pr:cost_mult*(COSTS[B][0]+COSTS[B][1])/pr
    trades=[]; pos=0; ei=0; se=0.0; ze=0.0
    for i in range(L,n):
        w=s[i-L:i]; mu=w.mean(); sd=w.std(ddof=1)
        if not np.isfinite(sd) or sd<=0: continue
        z=(s[i]-mu)/sd
        if pos==0:
            if z>=ZI: pos=-1;ei=i;se=s[i];ze=z
            elif z<=-ZI: pos=1;ei=i;se=s[i];ze=z
        else:
            rv=(pos==-1 and z<=ZO) or (pos==1 and z>=-ZO)
            if rv or abs(z)>=ZS or (i-ei)>=MH:
                d=s[i]-se; gross=-d if pos==-1 else d
                cost=ca(a[ei])+cb(b[ei]); net=gross-cost
                trades.append(dict(pair=f"{A}/{B}",entry_time=idx[ei],exit_time=idx[i],
                    side=("short_spread" if pos==-1 else "long_spread"),z_entry=round(ze,2),
                    gross=gross,cost=cost,net=net,bars=i-ei,
                    reason=("revert" if rv else ("stop" if abs(z)>=ZS else "timeout"))))
                pos=0
    return df,trades

def summarize(trades):
    if not trades: return dict(n=0,win=0,net_bps=0,gross_bps=0,cost_bps=0,tot_bps=0,sharpe=0)
    net=np.array([t["net"] for t in trades])
    sd=net.std(ddof=1) if len(net)>1 else 0
    return dict(n=len(net),win=float((net>0).mean()),net_bps=net.mean()*1e4,
        gross_bps=np.mean([t["gross"] for t in trades])*1e4,
        cost_bps=np.mean([t["cost"] for t in trades])*1e4,tot_bps=net.sum()*1e4,
        sharpe=float((net.mean()/sd)*np.sqrt(len(net))) if sd>0 else 0.0)

def split(df,trades,f1=0.6,f2=0.8):
    n=len(df); t1=int(n*f1); t2=int(n*f2); loc=df.index.get_loc
    g=lambda lo,hi:[t for t in trades if lo<=loc(t["entry_time"])<hi]
    return g(0,t1),g(t1,t2),g(t2,n)

def bootstrap(nets,nb=5000,seed=7):
    rng=np.random.default_rng(seed); r=np.asarray(nets)
    if len(r)==0: return 0,0,0
    m=[rng.choice(r,len(r),replace=True).mean() for _ in range(nb)]
    return r.mean()*1e4,np.percentile(m,2.5)*1e4,np.percentile(m,97.5)*1e4


def live_state(A,B,tf="5m",params=None):
    """Run the state machine to the LAST bar; return the current live signal snapshot.
    action = what the strategy says to do AS OF the last closed bar."""
    p=dict(DEFAULTS); p.update(params or {})
    L,ZI,ZO,ZS,MH=p["L"],p["Z_IN"],p["Z_OUT"],p["Z_STOP"],p["MAXHOLD"]
    df=aligned(A,B,tf); a=df[A].values; b=df[B].values; idx=df.index
    s=np.log(a)-np.log(b); n=len(s)
    pos=0; ei=0; last_action="none"; z=float("nan")
    for i in range(L,n):
        w=s[i-L:i]; mu=w.mean(); sd=w.std(ddof=1)
        if not np.isfinite(sd) or sd<=0: continue
        z=(s[i]-mu)/sd; last_action="hold" if pos!=0 else "flat"
        if pos==0:
            if z>=ZI: pos=-1;ei=i;last_action="ENTER short_spread (short %s / long %s)"%(A,B)
            elif z<=-ZI: pos=1;ei=i;last_action="ENTER long_spread (long %s / short %s)"%(A,B)
        else:
            rv=(pos==-1 and z<=ZO) or (pos==1 and z>=-ZO)
            if rv or abs(z)>=ZS or (i-ei)>=MH:
                last_action="EXIT %s"%("short_spread" if pos==-1 else "long_spread"); pos=0
    return dict(pair=f"{A}/{B}",last_bar=idx[-1],A=A,priceA=float(a[-1]),B=B,priceB=float(b[-1]),
                spread=float(s[-1]),z=round(float(z),2),
                position={0:"flat",1:"long_spread",-1:"short_spread"}[pos],
                bars_in_pos=(n-1-ei) if pos!=0 else 0,action=last_action)
