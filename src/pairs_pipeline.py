"""pairs_pipeline.py — FROZEN 5-min relative-value config (the tradeable strategy of record).
Change config only via a pairs_validate.py comparison + EXPERIMENT_LOG entry."""
import os, json, pairs_core as PC
HERE=os.path.dirname(os.path.abspath(__file__))
TF="5m"
CONFIG=dict(L=60, Z_IN=2.0, Z_OUT=0.3, Z_STOP=4.0, MAXHOLD=192)   # S2: increased from 48 (2026-08-08)
PAIRS=[("gold","silver"), ("platinum","gold"), ("platinum","silver"),
       ("platinum","palladium"), ("gold","palladium"), ("silver","palladium")]
# TRADEABLE = pairs that clear the gate net of measured costs (2026-08-08):
# gold/silver (primary, cost 3.7bps) + gold/palladium (secondary, <10bps from S1 probe)
# silver/palladium (tertiary, similar edge to gold/palladium). Platinum removed: measured 43.5 bps
# cost vs 9.58 bps gross edge = -33.95 bps/trade, confirmed untradeable.
TRADEABLE=[("gold","silver"), ("gold","palladium"), ("silver","palladium")]

def run(A,B,cost_mult=1.0):
    df,tr=PC.run_pair(A,B,TF,CONFIG,cost_mult)
    m=PC.summarize(tr); a,v,t=PC.split(df,tr)
    out=dict(pair=f"{A}/{B}",tf=TF,config=CONFIG,n=m["n"],metrics=m,
             train=PC.summarize(a),test=PC.summarize(t),
             trades=[{**x,"entry_time":str(x["entry_time"]),"exit_time":str(x["exit_time"])} for x in tr])
    os.makedirs(os.path.join(HERE,"results"),exist_ok=True)
    json.dump(out,open(os.path.join(HERE,"results",f"pairs_{A}_{B}.json"),"w"),indent=1,default=str)
    return df,tr,m
