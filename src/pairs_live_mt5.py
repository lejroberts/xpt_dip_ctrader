"""
pairs_live_mt5.py — DEMO auto-trader for the metal relative-value pairs strategy (IC Markets MT5).
SINGLE-SHOT: one pass = read live bars, compute z per tradeable pair, reconcile MT5 positions,
open/close two-leg spread trades, log. Schedule it every 5 min from Hermes (Task Scheduler/cron).

SAFETY (read SAFETY block below):
  * DEMO-ONLY: refuses to run unless the connected account is a demo account. Going live is YOUR
    deliberate code change, not a flag.
  * DRY-RUN by default: place --live to actually send orders (still demo). Without it, it only logs.
  * KILL-SWITCH: if a file named STOP exists in journal/, it closes all strategy positions and halts.
  * DAILY-LOSS STOP: halts new entries if realized+floating strategy PnL today <= -MAX_DAILY_LOSS.
  * Credentials come from ENV VARS you set (MT5_LOGIN/MT5_PASSWORD/MT5_SERVER). Never hard-code them.

Requires (on your machine): MetaTrader5 terminal installed + logged into the demo, and
  pip install MetaTrader5 pandas numpy
Config (env, all optional except creds):
  MT5_LOGIN, MT5_PASSWORD, MT5_SERVER              # IC Markets demo credentials
  PAIRS_PER_LEG_NOTIONAL (default 5000)            # $ per leg
  PAIRS_MAX_DAILY_LOSS  (default 300)              # $ ; halt new entries beyond this loss
  PAIRS_SYMBOL_SUFFIX   (default "")               # e.g. "+" or ".a" if your broker suffixes symbols
"""
from __future__ import annotations
import os, sys, time, datetime as dt, math, csv
import numpy as np

HERE=os.path.dirname(os.path.abspath(__file__))
JOURNAL=os.path.join(HERE,"journal"); os.makedirs(JOURNAL,exist_ok=True)
LIVE = "--live" in sys.argv            # without this, DRY-RUN (log only)
MAGIC = 770077                          # tags our orders so we never touch manual trades

# ---- strategy config (must match backtest / pairs_pipeline.CONFIG) ----
CONFIG=dict(L=60, Z_IN=2.0, Z_OUT=0.3, Z_STOP=4.0, MAXHOLD=48)   # 5-min bars
TRADEABLE=[("gold","silver"),("platinum","gold")]
BASE_SYMBOL={"gold":"XAUUSD","silver":"XAGUSD","platinum":"XPTUSD","palladium":"XPDUSD"}
PER_LEG=float(os.environ.get("PAIRS_PER_LEG_NOTIONAL","5000"))
MAX_DAILY_LOSS=float(os.environ.get("PAIRS_MAX_DAILY_LOSS","300"))
SUFFIX=os.environ.get("PAIRS_SYMBOL_SUFFIX","")

def sym(metal): return BASE_SYMBOL[metal]+SUFFIX

def log(msg):
    line=f"{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}  {msg}"
    print(line)
    with open(os.path.join(JOURNAL,"auto_trader.log"),"a") as f: f.write(line+"\n")

# ---------------------------------------------------------------- MT5 layer
def connect():
    import MetaTrader5 as mt5
    login=os.environ.get("MT5_LOGIN"); pw=os.environ.get("MT5_PASSWORD"); srv=os.environ.get("MT5_SERVER")
    ok = mt5.initialize(login=int(login),password=pw,server=srv) if login else mt5.initialize()
    if not ok: raise SystemExit(f"MT5 initialize failed: {mt5.last_error()}")
    ai=mt5.account_info()
    if ai is None: raise SystemExit("No account_info; is MT5 logged in?")
    # ---- HARD DEMO GUARD ----
    if ai.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO:
        mt5.shutdown(); raise SystemExit(f"REFUSING: account {ai.login} is not a DEMO account (trade_mode={ai.trade_mode}).")
    log(f"connected: demo {ai.login} {ai.server} balance={ai.balance:.2f} equity={ai.equity:.2f}")
    return mt5

def bars(mt5, s, n):
    r=mt5.copy_rates_from_pos(s, mt5.TIMEFRAME_M5, 0, n)
    if r is None or len(r)<n: raise RuntimeError(f"insufficient bars for {s}: {mt5.last_error()}")
    return r

def zscore(mt5, A, B):
    L=CONFIG["L"]; need=L+5
    ra=bars(mt5,sym(A),need); rb=bars(mt5,sym(B),need)
    # align on common bar times
    ta={int(x['time']):x['close'] for x in ra}; tb={int(x['time']):x['close'] for x in rb}
    common=sorted(set(ta)&set(tb))
    if len(common)<L+1: raise RuntimeError("not enough common bars")
    a=np.array([ta[t] for t in common]); b=np.array([tb[t] for t in common])
    s=np.log(a)-np.log(b)
    w=s[-(L+1):-1]                      # past L bars, EXCLUDING current -> walk-forward
    mu=w.mean(); sd=w.std(ddof=1)
    z=(s[-1]-mu)/sd if sd>0 else 0.0
    return float(z), float(a[-1]), float(b[-1]), common[-1]

def positions_for(mt5, tag):
    return [p for p in (mt5.positions_get() or []) if p.magic==MAGIC and p.comment==tag]

def current_state(mt5, A, B):
    """Derive pos from MT5 (source of truth). long_spread = long A & short B."""
    ta, tb = f"{A}/{B}:A", f"{A}/{B}:B"
    pa=positions_for(mt5,ta); pb=positions_for(mt5,tb)
    if not pa and not pb: return 0, None, pa+pb
    sideA = pa[0].type if pa else None       # 0=buy,1=sell
    # long_spread: A buy(0). short_spread: A sell(1)
    pos = 1 if sideA==0 else -1
    opened = min([p.time for p in pa+pb]) if pa+pb else None
    return pos, opened, pa+pb

def lots(mt5, s, price):
    info=mt5.symbol_info(s)
    if info is None or not info.visible: mt5.symbol_select(s,True); info=mt5.symbol_info(s)
    cs=info.trade_contract_size
    raw=PER_LEG/(price*cs)
    step=info.volume_step or 0.01
    v=math.floor(raw/step)*step
    v=max(info.volume_min, min(info.volume_max, round(v,2)))
    return v

def market(mt5, s, is_buy, volume, tag):
    info=mt5.symbol_info_tick(s)
    price=info.ask if is_buy else info.bid
    req=dict(action=mt5.TRADE_ACTION_DEAL, symbol=s, volume=volume,
             type=(mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL),
             price=price, deviation=20, magic=MAGIC, comment=tag,
             type_time=mt5.ORDER_TIME_GTC, type_filling=mt5.ORDER_FILLING_IOC)
    if not LIVE:
        log(f"DRY-RUN would {'BUY' if is_buy else 'SELL'} {volume} {s} @~{price} [{tag}]"); return "dry"
    r=mt5.order_send(req)
    if r.retcode!=mt5.TRADE_RETCODE_DONE:
        log(f"ORDER FAILED {s} {'BUY' if is_buy else 'SELL'} {volume}: retcode={r.retcode} {r.comment}"); return None
    log(f"FILLED {'BUY' if is_buy else 'SELL'} {volume} {s} @ {r.price} [{tag}]"); return r

def open_spread(mt5, A, B, direction, pa_px, pb_px):
    """direction=+1 long_spread(buy A/sell B); -1 short_spread(sell A/buy B). Both legs or roll back."""
    va=lots(mt5,sym(A),pa_px); vb=lots(mt5,sym(B),pb_px)
    log(f"OPEN {A}/{B} {'long_spread' if direction>0 else 'short_spread'}  legs: {sym(A)} {va} / {sym(B)} {vb}")
    r1=market(mt5,sym(A), direction>0, va, f"{A}/{B}:A")
    if r1 is None: log("ABORT: leg A failed, no leg B sent"); return
    r2=market(mt5,sym(B), direction<0, vb, f"{A}/{B}:B")
    if r2 is None and LIVE:
        log("LEG B FAILED -> closing leg A to stay flat"); close_tag(mt5,A,B)  # unwind

def close_positions(mt5, plist):
    for p in plist:
        s=p.symbol; tick=mt5.symbol_info_tick(s)
        is_buy = p.type==1   # to close a sell, buy; to close a buy, sell
        price = tick.ask if is_buy else tick.bid
        req=dict(action=mt5.TRADE_ACTION_DEAL,symbol=s,volume=p.volume,
                 type=(mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL),position=p.ticket,
                 price=price,deviation=20,magic=MAGIC,comment=p.comment,
                 type_time=mt5.ORDER_TIME_GTC,type_filling=mt5.ORDER_FILLING_IOC)
        if not LIVE: log(f"DRY-RUN would CLOSE {p.volume} {s} ticket {p.ticket}"); continue
        r=mt5.order_send(req)
        log(f"CLOSE {s} ticket {p.ticket}: retcode={r.retcode}")

def close_tag(mt5, A, B):
    _,_,pl=current_state(mt5,A,B); close_positions(mt5,pl)

def strategy_pnl_today(mt5):
    # realized (history deals today) + floating, for our magic
    now=dt.datetime.now(); start=dt.datetime(now.year,now.month,now.day)
    deals=mt5.history_deals_get(start,now) or []
    realized=sum(d.profit for d in deals if d.magic==MAGIC)
    floating=sum(p.profit for p in (mt5.positions_get() or []) if p.magic==MAGIC)
    return realized+floating

# ---------------------------------------------------------------- main pass
def main():
    mt5=connect()
    try:
        # kill switch
        if os.path.exists(os.path.join(JOURNAL,"STOP")):
            log("KILL-SWITCH (journal/STOP present): closing all strategy positions and halting.")
            for A,B in TRADEABLE: close_tag(mt5,A,B)
            return
        pnl=strategy_pnl_today(mt5); halt_entries = pnl <= -MAX_DAILY_LOSS
        if halt_entries: log(f"DAILY-LOSS STOP: today PnL {pnl:.2f} <= -{MAX_DAILY_LOSS}. No new entries (exits still run).")
        for A,B in TRADEABLE:
            try:
                z,pa,pb,bt=zscore(mt5,A,B)
            except Exception as e:
                log(f"{A}/{B} data error: {e}"); continue
            pos,opened,pl=current_state(mt5,A,B)
            held = (time.time()-opened)/300.0 if opened else 0     # bars (5min)
            state={0:'flat',1:'long_spread',-1:'short_spread'}[pos]
            log(f"{A}/{B} z={z:+.2f} state={state} held={held:.0f}b")
            if pos==0:
                if not halt_entries:
                    if z>=CONFIG["Z_IN"]:  open_spread(mt5,A,B,-1,pa,pb)   # short_spread
                    elif z<=-CONFIG["Z_IN"]: open_spread(mt5,A,B,+1,pa,pb) # long_spread
            else:
                revert = (pos==-1 and z<=CONFIG["Z_OUT"]) or (pos==1 and z>=-CONFIG["Z_OUT"])
                if revert or abs(z)>=CONFIG["Z_STOP"] or held>=CONFIG["MAXHOLD"]:
                    why="revert" if revert else ("stop" if abs(z)>=CONFIG["Z_STOP"] else "timeout")
                    log(f"EXIT {A}/{B} ({why})"); close_positions(mt5,pl)
    finally:
        mt5.shutdown()

if __name__=="__main__":
    log(f"=== run start (mode={'LIVE-DEMO' if LIVE else 'DRY-RUN'}) ===")
    main()
