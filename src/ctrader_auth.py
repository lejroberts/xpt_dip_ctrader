"""
ctrader_auth.py — one-time helper to obtain the cTrader Open API credentials the bot needs.
Runs ENTIRELY on your machine; no token is ever shown to anyone else. It:
  1) opens the Spotware authorize page (scope=trading),
  2) catches the redirect on a local loopback server and grabs the auth code,
  3) exchanges it for access_token + refresh_token,
  4) lists your accounts and identifies the DEMO one (ctidTraderAccountId),
  5) writes CT_ACCESS_TOKEN / CT_REFRESH_TOKEN / CT_ACCOUNT_ID into config.env.

Prereqs:
  * pip install ctrader-open-api twisted protobuf
  * In connect.spotware.com/apps add a Redirect URI EXACTLY matching CT_REDIRECT_URI below
    (default http://localhost:5000/).
  * config.env has CT_CLIENT_ID and CT_CLIENT_SECRET filled in.
Run:  python ctrader_auth.py
"""
import os, sys, webbrowser, urllib.parse, http.server, threading
HERE=os.path.dirname(os.path.abspath(__file__)); CONF=os.path.join(HERE,"config.env")

def load_env():
    if os.path.exists(CONF):
        for ln in open(CONF):
            ln=ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k,v=ln.split("=",1); os.environ.setdefault(k, v)
def set_env(updates):
    lines=[]; seen=set()
    if os.path.exists(CONF): lines=open(CONF).read().splitlines()
    out=[]
    for ln in lines:
        k=ln.split("=",1)[0].strip() if "=" in ln and not ln.strip().startswith("#") else None
        if k in updates: out.append(f"{k}={updates[k]}"); seen.add(k)
        else: out.append(ln)
    for k,v in updates.items():
        if k not in seen: out.append(f"{k}={v}")
    open(CONF,"w").write("\n".join(out)+"\n")
    print(f"wrote {', '.join(updates)} to config.env")

load_env()
CID=os.environ.get("CT_CLIENT_ID"); SEC=os.environ.get("CT_CLIENT_SECRET")
REDIRECT=os.environ.get("CT_REDIRECT_URI","http://localhost:5000/")
if not CID or not SEC:
    sys.exit("Fill CT_CLIENT_ID and CT_CLIENT_SECRET in config.env first.")

from ctrader_open_api import Auth, Client, Protobuf, TcpProtocol, EndPoints
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAApplicationAuthReq, ProtoOAGetAccountListByAccessTokenReq)

auth=Auth(CID, SEC, REDIRECT)
auth_uri=auth.getAuthUri(scope="trading")

# --- tiny loopback server to catch ?code=... ---
port=urllib.parse.urlparse(REDIRECT).port or 80
code_box={}
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        q=urllib.parse.urlparse(self.path).query; p=urllib.parse.parse_qs(q)
        if "code" in p:
            code_box["code"]=p["code"][0]
            self.send_response(200); self.end_headers()
            self.wfile.write(b"cTrader auth OK. You can close this tab and return to the terminal.")
        else:
            self.send_response(400); self.end_headers()
    def log_message(self,*a): pass
srv=http.server.HTTPServer(("127.0.0.1",port), H)
threading.Thread(target=srv.handle_request,daemon=True).start()  # serve exactly one request

print("\nOpen this URL and authorize your DEMO account (also opening it in your browser now):\n")
print(auth_uri,"\n")
try: webbrowser.open(auth_uri)
except Exception: pass
print(f"waiting for redirect on {REDIRECT} ...")
import time
for _ in range(300):
    if "code" in code_box: break
    time.sleep(1)
if "code" not in code_box: sys.exit("No auth code received (code expires in 60s). Re-run and be quick.")

tok=auth.getToken(code_box["code"])
access=tok.get("accessToken") or tok.get("access_token"); refresh=tok.get("refreshToken") or tok.get("refresh_token")
if not access: sys.exit(f"Token exchange failed: {tok}")
set_env({"CT_ACCESS_TOKEN":access, "CT_REFRESH_TOKEN":refresh or "", "CT_REDIRECT_URI":REDIRECT})
print("got access token (hidden). Now listing accounts to find the DEMO ctidTraderAccountId...")

# --- list accounts via a short reactor session ---
from twisted.internet import reactor
client=Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
def on_connected(c):
    r=ProtoOAApplicationAuthReq(); r.clientId=CID; r.clientSecret=SEC
    c.send(r).addErrback(lambda f: (print("app auth error",f), reactor.stop()))
def on_msg(c, message):
    p=Protobuf.extract(message); t=type(p).__name__
    if t=="ProtoOAApplicationAuthRes":
        r=ProtoOAGetAccountListByAccessTokenReq(); r.accessToken=access
        c.send(r).addErrback(lambda f:(print("acctlist error",f),reactor.stop()))
    elif t=="ProtoOAGetAccountListByAccessTokenRes":
        demo_id=None
        print("\nAccounts on this token:")
        for a in p.ctidTraderAccount:
            kind="LIVE" if getattr(a,"isLive",False) else "DEMO"
            print(f"  ctidTraderAccountId={a.ctidTraderAccountId}  {kind}")
            if kind=="DEMO" and demo_id is None: demo_id=a.ctidTraderAccountId
        if demo_id:
            set_env({"CT_ACCOUNT_ID":str(demo_id),"CT_HOST":"demo"})
            print(f"\nDONE. Using DEMO ctidTraderAccountId={demo_id}. config.env is ready for pairs_ctrader.py.")
        else:
            print("\nNo DEMO account found on this token. Authorize the demo account and re-run.")
        reactor.stop()
client.setConnectedCallback(on_connected); client.setMessageReceivedCallback(on_msg)
client.setDisconnectedCallback(lambda c,r: None)
client.startService(); reactor.run()
