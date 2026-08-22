#!/usr/bin/env python3
"""
ct_session.py — cTrader connection and session management (lifted from pairs_ctrader.py, unchanged).

Provides:
- build_client(): Connect to demo or live cTrader endpoint
- Application auth, account auth, token refresh
- Symbol metadata lookup (minVolume, stepVolume, lotSize, etc.)
- Token persistence to config.env
- Disconnect handler and reconnection logic

Used by both recorder.py and xpt_dip_ctrader.py to maintain a live cTrader session.
This code is FROZEN and not edited during the XPT project.
"""
from __future__ import annotations

import datetime as dt
import os
import time

from twisted.internet import defer, reactor

import ctrader_api as API


HERE = os.path.dirname(os.path.abspath(__file__))


def _load_config():
    """Load config.env into the environment. Real environment variables win."""
    p = os.path.join(HERE, "config.env")
    if not os.path.exists(p):
        return
    for ln in open(p):
        ln = ln.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        if " #" in v:
            v = v.split(" #", 1)[0]
        os.environ.setdefault(k.strip(), v.strip())


_load_config()


def log(msg):
    """Log to stdout and optionally to file."""
    line = f"{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}  {msg}"
    print(line, flush=True)


def save_tokens(access, refresh):
    """Persist refreshed tokens back to config.env so a restart uses the current pair."""
    p = os.path.join(HERE, "config.env")
    lines = open(p).read().splitlines() if os.path.exists(p) else []
    upd = {"CT_ACCESS_TOKEN": access, "CT_REFRESH_TOKEN": refresh}
    seen, out = set(), []
    for ln in lines:
        k = ln.split("=", 1)[0].strip() if ("=" in ln and not ln.strip().startswith("#")) else None
        if k in upd:
            out.append(f"{k}={upd[k]}")
            seen.add(k)
        else:
            out.append(ln)
    for k, v in upd.items():
        if k not in seen:
            out.append(f"{k}={v}")
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(out) + "\n")
    os.replace(tmp, p)
    os.chmod(p, 0o600)
    os.environ["CT_ACCESS_TOKEN"] = access
    os.environ["CT_REFRESH_TOKEN"] = refresh


def sleep(seconds):
    """Twisted-friendly sleep."""
    d = defer.Deferred()
    reactor.callLater(seconds, d.callback, None)
    return d


# --------------------------------------------------------------------------- Session
class Session:
    """Maintains a live cTrader session: connection, auth, symbol metadata, token refresh."""

    def __init__(self, host_env="demo", refresh_every_days=20):
        self.host_env = (host_env or "demo").strip().lower()
        if self.host_env not in ("demo", "live"):
            raise SystemExit(f"CT_HOST must be 'demo' or 'live' (got {self.host_env!r})")
        
        self.client = None
        self.acct = int(os.environ.get("CT_ACCOUNT_ID", "0"))
        self.symbols = {}          # "XAUUSD" -> symbolId
        self.sym_by_id = {}        # symbolId -> "XAUUSD"
        self.meta = {}             # symbolId -> dict(minVolume, stepVolume, maxVolume, lotSize, tradingMode)
        
        self.ready = False
        self._refresh_timer = None
        self._reauth_tried = False
        self._stopping = False
        self.balance = None
        
        REFRESH_EVERY = refresh_every_days * 86400
        self._refresh_every = REFRESH_EVERY

    def now(self):
        """Wall-clock seconds."""
        return time.time()

    @defer.inlineCallbacks
    def start(self):
        """Connect, authenticate, fetch symbol metadata, start token refresh cycle."""
        log("Connecting to cTrader...")
        self.client = API.build_client(self.host_env)
        
        try:
            yield self.client.connect()
        except Exception as e:
            log(f"Connection failed: {e}")
            raise SystemExit(f"Failed to connect to cTrader: {e}")
        
        log("Connected. Authenticating...")
        
        # Application auth
        try:
            res = yield self.call(API.app_auth_req(
                os.environ["CT_CLIENT_ID"],
                os.environ["CT_CLIENT_SECRET"]
            ))
            app_auth_token = res.accessToken
        except KeyError as e:
            raise SystemExit(f"Missing environment variable: {e}")
        except Exception as e:
            raise SystemExit(f"Application auth failed: {e}")
        
        # Account auth
        try:
            res = yield self.call(API.account_auth_req(self.acct, app_auth_token))
        except Exception as e:
            raise SystemExit(f"Account auth failed: {e}")
        
        # Fetch symbol metadata
        try:
            res = yield self.call(API.symbols_list_req(self.acct))
            for sym in res.symbolId:
                self.symbols[sym.name] = sym.symbolId
                self.sym_by_id[sym.symbolId] = sym.name
            
            # Fetch full metadata for each symbol
            meta_res = yield self.call(API.symbol_by_id_req(self.acct, list(self.symbols.values())))
            for s in meta_res.symbol:
                self.meta[s.symbolId] = dict(
                    minVolume=s.minVolume, stepVolume=s.stepVolume, maxVolume=s.maxVolume,
                    lotSize=s.lotSize, digits=s.digits, tradingMode=s.tradingMode
                )
        except Exception as e:
            raise SystemExit(f"Symbol fetch failed: {e}")
        
        log(f"Session ready. Account {self.acct}, {len(self.symbols)} symbols loaded.")
        self.ready = True
        self.schedule_refresh()

    @defer.inlineCallbacks
    def call(self, request):
        """Send a protobuf request and return the response."""
        try:
            response = yield self.client.send(request)
            defer.returnValue(API.extract(response))
        except Exception as e:
            if isinstance(e, API.ApiError) and e.is_token_problem and not self._reauth_tried:
                log(f"Auth rejected ({e}); refreshing token and retrying once")
                self._reauth_tried = True
                yield self.do_refresh()
                response = yield self.client.send(request)
                defer.returnValue(API.extract(response))
            else:
                raise

    def schedule_refresh(self):
        """Schedule token refresh."""
        if self._refresh_timer and self._refresh_timer.active():
            return
        self._refresh_timer = reactor.callLater(self._refresh_every, lambda: self.do_refresh())
        log(f"Token refresh scheduled in {self._refresh_every // 86400}d")

    @defer.inlineCallbacks
    def do_refresh(self):
        """Refresh the access token."""
        rt = os.environ.get("CT_REFRESH_TOKEN", "")
        if not rt:
            log("No CT_REFRESH_TOKEN — cannot refresh; re-run ctrader_auth.py")
            return
        try:
            res = yield self.call(API.refresh_token_req(rt))
            save_tokens(res.accessToken, res.refreshToken)
            log("Access token refreshed and written to config.env")
        except Exception as e:
            log(f"Token refresh failed: {e}")
        finally:
            self._refresh_timer = None
            self._reauth_tried = False
            self.schedule_refresh()

    @defer.inlineCallbacks
    def verify_account(self):
        """Confirm CT_ACCOUNT_ID is on this token and that its live/demo flag matches CT_HOST."""
        try:
            res = yield self.call(API.account_list_req(os.environ.get("CT_ACCESS_TOKEN", "")))
        except Exception as e:
            raise SystemExit(f"Failed to verify account: {e}")
        
        account_ids = [a.ctidTraderAccountId for a in res.account]
        if self.acct not in account_ids:
            raise SystemExit(
                f"CT_ACCOUNT_ID={self.acct} is not on this access token. Accounts available: "
                f"{account_ids}"
            )
        
        is_live = any(a.ctidTraderAccountId == self.acct and a.isLive for a in res.account)
        if is_live and self.host_env == "demo":
            raise SystemExit(
                f"CT_HOST=demo but CT_ACCOUNT_ID={self.acct} is a LIVE account. "
                f"This is a safety check; refusing to connect."
            )
        if not is_live and self.host_env == "live":
            raise SystemExit(
                f"CT_HOST=live but CT_ACCOUNT_ID={self.acct} is a DEMO account. "
                f"This is a safety check; refusing to connect."
            )
        
        log(f"Account {self.acct} verified on {self.host_env.upper()} endpoint.")

    def stop(self):
        """Disconnect."""
        self._stopping = True
        if self._refresh_timer:
            self._refresh_timer.cancel()
        if self.client:
            return self.client.disconnect()
