"""
refresh_token.py — force a cTrader access-token refresh on demand and verify the token flow.
Standalone and independent of the running bot: reads CT_CLIENT_ID / CT_CLIENT_SECRET /
CT_REFRESH_TOKEN from config.env, exchanges the refresh token for a fresh access+refresh pair,
writes them back to config.env, and prints a masked confirmation. Useful for Hermes to sanity-check
credentials or renew manually. DEMO endpoint only.
  python refresh_token.py
"""
import os, sys, time
HERE=os.path.dirname(os.path.abspath(__file__)); CONF=os.path.join(HERE,"config.env")

def load_env():
    if not os.path.exists(CONF): sys.exit("no config.env found")
    for ln in open(CONF):
        ln=ln.strip()
        if ln and not ln.startswith("#") and "=" in ln:
            k,v=ln.split("=",1)
            if " #" in v: v=v.split(" #",1)[0]
            os.environ.setdefault(k.strip(), v.strip())
def save_tokens(access, refresh):
    lines=open(CONF).read().splitlines(); upd={"CT_ACCESS_TOKEN":access,"CT_REFRESH_TOKEN":refresh}
    seen=set(); out=[]
    for ln in lines:
        k=ln.split("=",1)[0].strip() if ("=" in ln and not ln.strip().startswith("#")) else None
        if k in upd: out.append(f"{k}={upd[k]}"); seen.add(k)
        else: out.append(ln)
    for k,v in upd.items():
        if k not in seen: out.append(f"{k}={v}")
    open(CONF,"w").write("\n".join(out)+"\n")
def mask(t): return (t[:4]+"..."+t[-4:]) if t and len(t)>8 else "***"

load_env()
CID=os.environ.get("CT_CLIENT_ID"); SEC=os.environ.get("CT_CLIENT_SECRET"); RT=os.environ.get("CT_REFRESH_TOKEN")
if not (CID and SEC and RT):
    sys.exit("Need CT_CLIENT_ID, CT_CLIENT_SECRET and CT_REFRESH_TOKEN in config.env "
             "(run ctrader_auth.py first to obtain the refresh token).")

from ctrader_open_api import Client, Protobuf, TcpProtocol, EndPoints
from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAApplicationAuthReq, ProtoOARefreshTokenReq

client=Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
result={"ok":False}
def stop():
    from twisted.internet import reactor
    if reactor.running: reactor.stop()
def on_connected(c):
    r=ProtoOAApplicationAuthReq(); r.clientId=CID; r.clientSecret=SEC
    c.send(r).addErrback(lambda f:(print("app auth error:",f), stop()))
def on_msg(c, message):
    p=Protobuf.extract(message); t=type(p).__name__
    if t=="ProtoOAApplicationAuthRes":
        print("app authorized -> requesting token refresh ...")
        r=ProtoOARefreshTokenReq(); r.refreshToken=RT
        c.send(r).addErrback(lambda f:(print("refresh error:",f), stop()))
    elif t=="ProtoOARefreshTokenRes":
        save_tokens(p.accessToken, p.refreshToken); result["ok"]=True
        print(f"REFRESH OK. new access={mask(p.accessToken)}  refresh={mask(p.refreshToken)} -> written to config.env")
        stop()
    elif t=="ProtoOAErrorRes":
        print(f"API ErrorRes: {getattr(p,'errorCode','?')} {getattr(p,'description','')}"); stop()
client.setConnectedCallback(on_connected); client.setMessageReceivedCallback(on_msg)
client.setDisconnectedCallback(lambda c,r: None)
from twisted.internet import reactor
reactor.callLater(30, lambda: (print("timeout — no response in 30s") if not result["ok"] else None, stop()))
client.startService(); reactor.run()
sys.exit(0 if result["ok"] else 1)
