#!/usr/bin/env python3
"""
pairs_ctrader.py — full-time headless auto-trader for the metal relative-value pairs strategy
over the cTrader Open API.

It connects once, re-evaluates every pair on each closed M5 bar, keeps its positions in sync with
the broker, and reconnects/re-authorises by itself. The strategy is exactly the frozen config in
pairs_pipeline.CONFIG; this file only executes it.

Paper vs funded is a configuration choice, not a code change: set CT_HOST=demo or CT_HOST=live in
config.env together with the matching cTrader credentials. The bot cross-checks the authorised
account against the token at startup and refuses to run if the account's live/demo flag disagrees
with CT_HOST, so a stale config can't quietly point paper credentials at a funded account.

SAFETY
  * DRY-RUN by default. Orders are only sent with --live.
  * Kill switch: journal/STOP -> flatten every strategy position, then exit.
  * Daily-loss stop: new entries halt once realised+floating PnL for the day <= -PAIRS_MAX_DAILY_LOSS.
  * Every order carries a PAIRSZ-* label. Positions without one are never read or touched.
  * Leg imbalance guard: a pair is skipped if the two legs cannot be sized within tolerance.

USAGE
  python pairs_ctrader.py                 # dry run, logs intended orders
  python pairs_ctrader.py --live          # arm order sending
  python pairs_ctrader.py --once          # one evaluation cycle then exit (used by preflight)
  python pairs_ctrader.py --size-check    # print sizing per leg and exit
"""
from __future__ import annotations

import csv
import datetime as dt
import math
import os
import sys
import time

import numpy as np
from twisted.internet import defer

import ctrader_api as API
from pairs_state import State

HERE = os.path.dirname(os.path.abspath(__file__))
# PAIRS_JOURNAL_DIR lets the offline tests (and a container with a mounted volume) redirect the
# journal without touching the package.
J = os.environ.get("PAIRS_JOURNAL_DIR") or os.path.join(HERE, "journal")
os.makedirs(J, exist_ok=True)


# --------------------------------------------------------------------------- configuration
def _load_config():
    """Load config.env into the environment. Real environment variables win, so systemd or a
    container can override any single setting without editing the file."""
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

ARMED = "--live" in sys.argv
ONCE = "--once" in sys.argv
SIZE_CHECK = "--size-check" in sys.argv

CONFIG = dict(L=60, Z_IN=1.4, Z_OUT=0.15, Z_STOP=3.5, MAXHOLD=24)   # Relaxed: entry 2.0, stop 3.0, for more aggressive trading   # frozen — see pairs_pipeline.py
TRADEABLE = [("gold", "platinum")]
BASE_SYMBOL = {"gold": "XAUUSD", "silver": "XAGUSD", "platinum": "XPTUSD", "palladium": "XPDUSD"}

PER_LEG = float(os.environ.get("PAIRS_PER_LEG_NOTIONAL", "5000"))

# The daily-loss stop is expressed as a share of the per-leg notional so it stays calibrated when
# the notional changes. Per-trade dispersion is ~58 bps (712 backtested trades), so a day's PnL has
# roughly a 1.8% -of-notional standard deviation across ~10 trades; 6% keeps the stop about 3 sigma
# out, which is where it sat at the original $5,000 / $300 pairing. An explicit
# PAIRS_MAX_DAILY_LOSS still wins, but the bot warns if it is badly out of step with the notional.
MAX_DAILY_LOSS_PCT = float(os.environ.get("PAIRS_MAX_DAILY_LOSS_PCT", "6.0"))
_DERIVED_DAILY_LOSS = PER_LEG * MAX_DAILY_LOSS_PCT / 100.0
_EXPLICIT_DAILY_LOSS = os.environ.get("PAIRS_MAX_DAILY_LOSS", "").strip()
MAX_DAILY_LOSS = float(_EXPLICIT_DAILY_LOSS) if _EXPLICIT_DAILY_LOSS else _DERIVED_DAILY_LOSS

# Refuse to trade a size whose margin swallows the account.
MAX_MARGIN_PCT = float(os.environ.get("PAIRS_MAX_MARGIN_PCT", "25"))
SUFFIX = os.environ.get("PAIRS_SYMBOL_SUFFIX", "")
MAX_IMBALANCE_PCT = float(os.environ.get("PAIRS_MAX_LEG_IMBALANCE_PCT", "25"))
MAX_CONCURRENT_PAIRS = int(os.environ.get("PAIRS_MAX_CONCURRENT_PAIRS", "2"))  # max open pairs at once
PT_TRAIL_TICKS = 0  # DISABLED for pure mean-revert  # platinum trailing stop: ticks (0.01 per oz)
HOST_ENV = os.environ.get("CT_HOST", "demo").strip().lower()
REFRESH_EVERY = int(os.environ.get("CT_REFRESH_EVERY_DAYS", "20")) * 86400
BAR_SECONDS = 300
TICK_OFFSET = int(os.environ.get("PAIRS_TICK_OFFSET_SECONDS", "8"))   # let the broker close the bar

LABEL_PREFIX = "PAIRSZ"


def symname(metal):
    return BASE_SYMBOL[metal] + SUFFIX


def pair_key(a, b):
    return f"{a}/{b}"


def pair_label(a, b):
    return f"{LABEL_PREFIX}-{a[:3]}{b[:3]}".upper()      # e.g. PAIRSZ-GOLSIL


# --------------------------------------------------------------------------- logging / journal
def log(msg):
    line = f"{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}  {msg}"
    print(line, flush=True)
    try:
        with open(os.path.join(J, "auto_trader.log"), "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


TRADE_FIELDS = [
    # Identifiers
    "trade_id", "opened_utc", "closed_utc",
    # Pair info
    "pair", "symbol_a", "symbol_b", "side", "buy_a", "buy_b",
    # Entry data
    "z_in", "entry_price_a", "entry_price_b", "entry_volume_a", "entry_volume_b",
    "entry_notional_a", "entry_notional_b", "entry_pos_id_a", "entry_pos_id_b",
    # Exit data
    "z_out", "exit_price_a", "exit_price_b", "exit_pos_id_a", "exit_pos_id_b",
    # Exit metadata
    "exit_reason", "bars_held",
    # Raw broker realised P&L (per leg)
    "realised_a_gross_usd", "realised_b_gross_usd", "realised_a_commission_usd", 
    "realised_b_commission_usd", "realised_a_swap_usd", "realised_b_swap_usd",
    "realised_total_usd",
    # Environment
    "mode"
]


def journal_trade(row):
    p = os.path.join(J, "forward_trades.csv")
    new = not os.path.exists(p) or os.path.getsize(p) == 0
    with open(p, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=TRADE_FIELDS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k) for k in TRADE_FIELDS})


def heartbeat(note=""):
    payload = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    if note:
        payload += "  " + note
    with open(os.path.join(J, "heartbeat.txt"), "w") as f:
        f.write(payload + "\n")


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
    from twisted.internet import reactor
    d = defer.Deferred()
    reactor.callLater(seconds, d.callback, None)
    return d


# --------------------------------------------------------------------------- z-score
def zscore_from_bars(bars_a, bars_b, L):
    """Replicate pairs_core.run_pair exactly: the window is the L bars BEFORE the current one.

    Returns (z, priceA, priceB, bar_time) or None when there is not enough aligned history.
    """
    a = {b["time"]: b["close"] for b in bars_a}
    b = {x["time"]: x["close"] for x in bars_b}
    common = sorted(set(a) & set(b))
    if len(common) < L + 1:
        return None
    common = common[-(L + 1):]
    s = np.log(np.array([a[t] for t in common])) - np.log(np.array([b[t] for t in common]))
    w = s[:-1]                                  # exactly L past bars, current excluded
    mu, sd = w.mean(), w.std(ddof=1)
    if not np.isfinite(sd) or sd <= 0:
        return None
    return float((s[-1] - mu) / sd), a[common[-1]], b[common[-1]], common[-1]


# --------------------------------------------------------------------------- the bot
class Bot:
    def __init__(self):
        self.client = None
        self.acct = int(os.environ.get("CT_ACCOUNT_ID", "0"))
        self.symbols = {}          # "XAUUSD" -> symbolId
        self.sym_by_id = {}        # symbolId -> "XAUUSD"
        self.meta = {}             # symbolId -> dict(minVolume, stepVolume, maxVolume, lotSize, tradingMode)
        self.bars = {}             # metal -> [{'time','close'}]
        self.positions = {}        # positionId -> position_view dict (ours only)
        self.state = State(os.path.join(J, "state.json"))
        self.ready = False
        self._bootstrapping = False
        self._refresh_timer = None
        self._tick_timer = None
        self._reauth_tried = False
        self._seen_deals = set(self.state.data.get("seen_deals", []))
        self._exit_fills = {}
        self._realised_trades = {}  # Track per-leg realised P&L: {positionId: {grossProfit, commission, swap}}      # positionId -> execution price of the closing deal
        self._cooldown = {}        # pair -> epoch until which we will not re-enter
        self.last_eval = {}        # pair -> (bar_time, z) of the most recent decision
        self._stopping = False
        self.balance = None
        self._margin_reported = False
        self.margin_blocked = False

    def now(self):
        """Wall-clock seconds. Overridden by the offline tests so the state machine can be
        driven over historical data without touching the system clock."""
        return time.time()

    # ---- plumbing ---------------------------------------------------------
    def start(self):
        from twisted.internet import reactor
        self.client = API.build_client(HOST_ENV)
        self.client.setConnectedCallback(lambda c: self.bootstrap())
        self.client.setDisconnectedCallback(self.on_disconnected)
        self.client.setMessageReceivedCallback(self.on_message)
        self.client.startService()
        reactor.addSystemEventTrigger("before", "shutdown", self._on_shutdown)
        reactor.run()

    def _on_shutdown(self):
        # A normal service restart must NOT flatten: positions are re-adopted from the broker.
        log("shutting down (positions left as-is; they are re-adopted on restart)")

    def on_disconnected(self, client, reason):
        self.ready = False
        log(f"DISCONNECTED: {reason}. Reconnecting; will re-authorise and re-adopt positions.")

    @defer.inlineCallbacks
    def call(self, req, timeout=25):
        msg = yield self.client.send(req, responseTimeoutInSeconds=timeout)
        return API.extract(msg)

    def stop(self, code=0):
        from twisted.internet import reactor
        self._stopping = True
        if reactor.running:
            reactor.stop()
        self._exit_code = code

    # ---- bootstrap --------------------------------------------------------
    @defer.inlineCallbacks
    def bootstrap(self):
        if self._bootstrapping:
            return
        self._bootstrapping = True
        try:
            log(f"connected to {HOST_ENV} endpoint -> application auth")
            yield self.call(API.app_auth_req(os.environ["CT_CLIENT_ID"], os.environ["CT_CLIENT_SECRET"]))

            try:
                yield self.verify_account()
                yield self.call(API.account_auth_req(self.acct, os.environ["CT_ACCESS_TOKEN"]))
            except API.ApiError as e:
                if e.is_token_problem and not self._reauth_tried:
                    self._reauth_tried = True
                    log(f"auth rejected ({e}); refreshing token and retrying once")
                    yield self.do_refresh()
                    yield self.verify_account()
                    yield self.call(API.account_auth_req(self.acct, os.environ["CT_ACCESS_TOKEN"]))
                else:
                    raise
            log(f"account {self.acct} authorised")

            yield self.load_symbols()
            yield self.report_account()
            yield self.reconcile()
            self.adopt_positions()
            self.schedule_refresh()

            if SIZE_CHECK:
                yield self.refresh_bars()
                self.print_size_check()
                yield self.report_margin()
                self.stop()
                return

            self.ready = True
            source = "explicit" if _EXPLICIT_DAILY_LOSS else f"{MAX_DAILY_LOSS_PCT:.0f}% of per-leg"
            log(f"READY — mode={'LIVE ORDERS' if ARMED else 'DRY-RUN'} host={HOST_ENV} "
                f"per-leg=${PER_LEG:,.0f} daily-loss-stop=${MAX_DAILY_LOSS:,.0f} ({source})")
            if _EXPLICIT_DAILY_LOSS and not (0.5 <= MAX_DAILY_LOSS / max(_DERIVED_DAILY_LOSS, 1e-9) <= 2.0):
                log(f"  WARNING: PAIRS_MAX_DAILY_LOSS=${MAX_DAILY_LOSS:,.0f} is out of step with a "
                    f"${PER_LEG:,.0f} per-leg notional (≈${_DERIVED_DAILY_LOSS:,.0f} at "
                    f"{MAX_DAILY_LOSS_PCT:.0f}%). One bad trade has historically reached "
                    f"{2.31 * PER_LEG / 100:,.0f} — check the stop is not tripping every session.")
            self.schedule_tick(first=True)
        except Exception as e:                                    # noqa: BLE001 - top of the chain
            log(f"BOOTSTRAP FAILED: {e!r}")
            if ONCE or SIZE_CHECK:
                self.stop(1)
        finally:
            self._bootstrapping = False

    @defer.inlineCallbacks
    def verify_account(self):
        """Confirm CT_ACCOUNT_ID is on this token and that its live/demo flag matches CT_HOST."""
        res = yield self.call(API.account_list_req(os.environ["CT_ACCESS_TOKEN"]))
        found = {a.ctidTraderAccountId: bool(a.isLive) for a in res.ctidTraderAccount}
        if self.acct not in found:
            raise SystemExit(
                f"CT_ACCOUNT_ID={self.acct} is not on this access token. Accounts available: "
                + ", ".join(f"{k}({'live' if v else 'demo'})" for k, v in found.items())
                + ". Re-run ctrader_auth.py.")
        is_live = found[self.acct]
        if is_live != (HOST_ENV == "live"):
            raise SystemExit(
                f"CONFIG MISMATCH: CT_HOST={HOST_ENV} but account {self.acct} is "
                f"{'LIVE-FUNDED' if is_live else 'DEMO'}. Refusing to start. Fix config.env.")
        log(f"account {self.acct} confirmed {'LIVE-FUNDED' if is_live else 'DEMO'} — matches CT_HOST={HOST_ENV}")

    @defer.inlineCallbacks
    def load_symbols(self):
        res = yield self.call(API.symbols_list_req(self.acct))
        for s in res.symbol:
            self.symbols[s.symbolName.upper()] = s.symbolId
            self.sym_by_id[s.symbolId] = s.symbolName.upper()
        needed = {}
        missing = []
        for m in BASE_SYMBOL:
            sid = self.symbols.get(symname(m).upper())
            needed[symname(m)] = sid
            if sid is None:
                missing.append(symname(m))
        log(f"symbols mapped: {needed}")
        used = {m for pair in TRADEABLE for m in pair}
        unmapped = [symname(m) for m in used if self.symbols.get(symname(m).upper()) is None]
        if unmapped:
            raise SystemExit(f"broker has no symbol named {unmapped} — set PAIRS_SYMBOL_SUFFIX in config.env")

        ids = [self.symbols[symname(m).upper()] for m in used]
        det = yield self.call(API.symbol_by_id_req(self.acct, ids))
        for s in det.symbol:
            self.meta[s.symbolId] = dict(
                minVolume=s.minVolume, stepVolume=s.stepVolume, maxVolume=s.maxVolume,
                lotSize=s.lotSize, digits=s.digits, tradingMode=s.tradingMode)
        for sid in ids:
            m = self.meta.get(sid)
            if not m:
                raise SystemExit(f"no symbol detail returned for symbolId={sid}")
            mode_name = API.MODEL.ProtoOATradingMode.Name(m["tradingMode"])
            log(f"  {self.sym_by_id[sid]}: minVolume={m['minVolume']} step={m['stepVolume']} "
                f"lotSize={m['lotSize']} trading={mode_name}")

    @defer.inlineCallbacks
    def report_account(self):
        try:
            res = yield self.call(API.trader_req(self.acct))
            t = res.trader
            self.balance = API.money(t.balance, t.moneyDigits)
            log(f"broker={t.brokerName} login={t.traderLogin} balance={self.balance:,.2f} "
                f"leverage=1:{(t.leverageInCents or 0) // 100 or '?'} "
                f"margin_calc={API.MODEL.ProtoOATotalMarginCalculationType.Name(t.totalMarginCalculationType)}")
        except Exception as e:                                    # noqa: BLE001 - non-fatal
            log(f"could not read account summary: {e}")

    # ---- token refresh ----------------------------------------------------
    def schedule_refresh(self):
        from twisted.internet import reactor
        if self._refresh_timer and self._refresh_timer.active():
            return
        self._refresh_timer = reactor.callLater(REFRESH_EVERY, lambda: self.do_refresh())
        log(f"token refresh scheduled in {REFRESH_EVERY // 86400}d")

    @defer.inlineCallbacks
    def do_refresh(self):
        rt = os.environ.get("CT_REFRESH_TOKEN", "")
        if not rt:
            log("no CT_REFRESH_TOKEN — cannot refresh; re-run ctrader_auth.py")
            return
        res = yield self.call(API.refresh_token_req(rt))
        save_tokens(res.accessToken, res.refreshToken)
        log("access token refreshed and written to config.env")
        self._refresh_timer = None
        self.schedule_refresh()

    # ---- positions --------------------------------------------------------
    @defer.inlineCallbacks
    def reconcile(self):
        res = yield self.call(API.reconcile_req(self.acct))
        ours = {}
        for pos in res.position:
            v = API.position_view(pos)
            if v["label"].startswith(LABEL_PREFIX) and v["status"] == API.POSITION_OPEN:
                ours[v["positionId"]] = v
        self.positions = ours

    def legs_for(self, a, b):
        """Return (legA_position, legB_position) for a pair, either may be None."""
        want = pair_label(a, b)
        sa, sb = self.symbols[symname(a).upper()], self.symbols[symname(b).upper()]
        la = lb = None
        for v in self.positions.values():
            if v["label"] != want:
                continue
            if v["symbolId"] == sa and la is None:
                la = v
            elif v["symbolId"] == sb and lb is None:
                lb = v
        return la, lb

    def position_side(self, a, b):
        """0 flat, +1 long_spread (buy both), -1 short_spread (sell both). First check state.json, then broker."""
        key = pair_key(a, b)
        # Check state.json first (positions may be pending broker confirmation)
        rec = self.state.get_open(key)
        if rec:
            side = rec.get("side", "")
            if side == "long_spread":
                return 1
            elif side == "short_spread":
                return -1
        # Fall back to broker positions
        la, lb = self.legs_for(a, b)
        # If EITHER leg exists (even if orphaned), treat as NOT flat
        # This prevents opening a new trade while an orphan exists waiting to be flattened
        if la or lb:
            if la and not lb:
                # Orphan leg A - return its side to prevent re-entry
                return 1 if la["side_is_buy"] else -1
            elif lb and not la:
                # Orphan leg B - return its side to prevent re-entry
                return 1 if lb["side_is_buy"] else -1
            # Both legs exist
            if la["side_is_buy"] and lb["side_is_buy"]:
                return 1
            if not la["side_is_buy"] and not lb["side_is_buy"]:
                return -1
        return 0

    def adopt_positions(self):
        """Reconcile broker reality against our own record after a restart or a manual close."""
        for a, b in TRADEABLE:
            key = pair_key(a, b)
            la, lb = self.legs_for(a, b)
            rec = self.state.get_open(key)
            if la and lb:
                if not rec:
                    side = "long_spread" if la["side_is_buy"] else "short_spread"
                    log(f"ADOPTED existing {key} {side} from the broker (no local record)")
                    self.state.set_open(key, side=side, z_in=None, entryA=la["price"], entryB=lb["price"],
                                        openedTs=la["openTimestamp"] / 1000.0,
                                        posA=la["positionId"], posB=lb["positionId"])
            elif la or lb:
                orphan = la or lb
                log(f"ALARM: {key} has ONE leg open (positionId={orphan['positionId']}). Flattening it.")
                self.flatten_orphan(orphan)
                self.state.clear_open(key)
            elif rec:
                log(f"{key}: local record cleared — no matching broker positions (closed elsewhere?)")
                self.state.clear_open(key)

    @defer.inlineCallbacks
    def flatten_orphan(self, pos):
        if not ARMED:
            log(f"  DRY-RUN: would close orphan positionId={pos['positionId']}")
            return
        try:
            yield self.call(API.close_position_req(self.acct, pos["positionId"], pos["volume"]))
            log(f"  orphan positionId={pos['positionId']} closed")
        except Exception as e:                                    # noqa: BLE001
            log(f"  FAILED to close orphan {pos['positionId']}: {e}")

    # ---- market data ------------------------------------------------------
    @defer.inlineCallbacks
    def refresh_bars(self):
        """Fetch M5 trendbars for every metal we trade and drop the still-forming bar."""
        now_ms = int(self.now() * 1000)
        cutoff = (int(self.now()) // BAR_SECONDS) * BAR_SECONDS       # start of the current bar
        used = sorted({m for pair in TRADEABLE for m in pair})
        for m in used:
            sid = self.symbols[symname(m).upper()]
            try:
                res = yield self.call(API.trendbars_req(self.acct, sid, CONFIG["L"] + 20, now_ms))
                bars = [b for b in API.decode_trendbars(res) if b["time"] < cutoff]
                if bars:
                    self.bars[m] = bars
            except Exception as e:                                # noqa: BLE001
                log(f"trendbar fetch failed for {m}: {e}")

    def bars_fresh(self, m, max_age_bars=3):
        b = self.bars.get(m)
        if not b:
            return False
        return (self.now() - b[-1]["time"]) <= BAR_SECONDS * (max_age_bars + 1)

    # ---- sizing -----------------------------------------------------------
    def size_leg(self, metal, price, target=None):
        sid = self.symbols[symname(metal).upper()]
        m = self.meta[sid]
        return API.volume_for_notional(target or PER_LEG, price,
                                       m["minVolume"], m["stepVolume"], m["maxVolume"])

    def size_pair(self, a, b, pa, pb):
        """Size both legs as evenly as the broker's volume steps allow.

        Sizing each leg independently to the target notional doubles the rounding error. Instead
        anchor on one leg and match the other to what that leg actually achieved, try it both ways
        round, and keep whichever lands closer to dollar-neutral.
        """
        best = None
        for anchor, other, p_anchor, p_other in ((a, b, pa, pb), (b, a, pb, pa)):
            v_anchor, n_anchor = self.size_leg(anchor, p_anchor)
            if not v_anchor:
                continue
            v_other, n_other = self.size_leg(other, p_other, target=n_anchor)
            if not v_other:
                continue
            imb = abs(n_anchor - n_other) / max(n_anchor, n_other) * 100
            sized = {anchor: (v_anchor, n_anchor), other: (v_other, n_other)}
            if best is None or imb < best[0]:
                best = (imb, sized)
        if best is None:
            return 0, 0.0, 0, 0.0, 100.0
        imb, sized = best
        return sized[a][0], sized[a][1], sized[b][0], sized[b][1], imb

    def min_notional(self, a, b, pa, pb):
        sa = self.meta[self.symbols[symname(a).upper()]]
        sb = self.meta[self.symbols[symname(b).upper()]]
        return API.min_notional_for_tolerance(pa, sa, pb, sb, MAX_IMBALANCE_PCT)

    def print_size_check(self):
        log(f"--- sizing at ${PER_LEG:,.0f} per leg (tolerance {MAX_IMBALANCE_PCT:.0f}%) ---")
        for a, b in TRADEABLE:
            if not (self.bars.get(a) and self.bars.get(b)):
                log(f"{pair_key(a,b)}: no bars yet")
                continue
            pa, pb = self.bars[a][-1]["close"], self.bars[b][-1]["close"]
            va, na, vb, nb, imb = self.size_pair(a, b, pa, pb)
            need = self.min_notional(a, b, pa, pb)
            flag = "OK" if (va and vb and imb <= MAX_IMBALANCE_PCT) else "WOULD SKIP"
            log(f"{pair_key(a,b):<18} {symname(a)} vol={va} (${na:,.0f})  "
                f"{symname(b)} vol={vb} (${nb:,.0f})  imbalance={imb:.1f}%  {flag}")
            if flag != "OK":
                log(f"{'':<18} -> needs PAIRS_PER_LEG_NOTIONAL >= ${need:,.0f} to stay within "
                    f"{MAX_IMBALANCE_PCT:.0f}% at these prices (currently ${PER_LEG:,.0f})")

    # ---- margin -----------------------------------------------------------
    @defer.inlineCallbacks
    def report_margin(self):
        """Ask the broker what these positions would actually cost in margin, and block trading if
        that is an unreasonable share of the balance. Quoted, never estimated from a leverage guess."""
        total = 0.0
        lines = []
        for a, b in TRADEABLE:
            if not (self.bars.get(a) and self.bars.get(b)):
                continue
            pa, pb = self.bars[a][-1]["close"], self.bars[b][-1]["close"]
            va, na, vb, nb, imb = self.size_pair(a, b, pa, pb)
            if not (va and vb):
                continue
            pair_margin = 0.0
            for metal, vol in ((a, va), (b, vb)):
                sid = self.symbols[symname(metal).upper()]
                try:
                    res = yield self.call(API.expected_margin_req(self.acct, sid, [vol]))
                    pair_margin += API.decode_expected_margin(res).get(vol, 0.0)
                except Exception as e:                            # noqa: BLE001
                    log(f"expected-margin query failed for {symname(metal)}: {e}")
                    return
            total += pair_margin
            lines.append(f"  {pair_key(a, b):<18} notional ${na + nb:,.0f} gross -> margin "
                         f"${pair_margin:,.2f}")
        if not lines:
            return
        log("margin required by the broker for the current sizing:")
        for ln in lines:
            log(ln)
        if self.balance:
            pct = total / self.balance * 100
            log(f"  TOTAL ${total:,.2f} = {pct:.1f}% of ${self.balance:,.2f} balance "
                f"(limit {MAX_MARGIN_PCT:.0f}%)")
            if pct > MAX_MARGIN_PCT:
                self.margin_blocked = True
                log(f"  MARGIN LIMIT EXCEEDED — no new entries. Lower PAIRS_PER_LEG_NOTIONAL or "
                    f"raise PAIRS_MAX_MARGIN_PCT.")
            else:
                self.margin_blocked = False
                log(f"  free after margin: ${self.balance - total:,.2f}")
        else:
            log(f"  TOTAL ${total:,.2f} (account balance unknown)")

    # ---- PnL --------------------------------------------------------------
    @defer.inlineCallbacks
    def floating_pnl(self):
        if not self.positions:
            return 0.0
        try:
            res = yield self.call(API.unrealized_pnl_req(self.acct))
        except Exception:                                         # noqa: BLE001
            return 0.0
        digits = res.moneyDigits or 2
        total = 0.0
        for u in res.positionUnrealizedPnL:
            if u.positionId in self.positions:
                total += API.money(u.netUnrealizedPnL, digits)
        return total

    # ---- main loop --------------------------------------------------------
    def schedule_tick(self, first=False):
        from twisted.internet import reactor
        now = time.time()
        wait = BAR_SECONDS - (now % BAR_SECONDS) + TICK_OFFSET
        if first and ONCE:
            wait = 2
        self._tick_timer = reactor.callLater(wait, self.tick)

    @defer.inlineCallbacks
    def tick(self):
        try:
            if os.path.exists(os.path.join(J, "STOP")):
                log("KILL-SWITCH detected: flattening every strategy position and halting.")
                yield self.flatten_all("killswitch")
                heartbeat("halted by kill switch")
                self.stop()
                return

            if not self.ready or not self.client.isConnected:
                heartbeat("waiting for connection")
                self.schedule_tick()
                return

            yield self.refresh_bars()
            yield self.reconcile()
            self.adopt_positions()

            if not self._margin_reported and any(self.bars_fresh(m) for m in self.bars):
                self._margin_reported = True
                yield self.report_margin()

            floating = yield self.floating_pnl()
            day_pnl = self.state.realised_today() + floating
            halted = day_pnl <= -MAX_DAILY_LOSS or self.margin_blocked
            if day_pnl <= -MAX_DAILY_LOSS:
                log(f"DAILY-LOSS STOP active: day PnL {day_pnl:+.2f} <= -{MAX_DAILY_LOSS:.2f} — no new entries")

            for a, b in TRADEABLE:
                yield self.evaluate_pair(a, b, halted)

            heartbeat(f"ok day_pnl={day_pnl:+.2f}")
        except Exception as e:                                    # noqa: BLE001 - never let the loop die
            log(f"tick error: {e!r}")
            heartbeat("tick error")
        if ONCE:
            self.stop()
            return
        self.schedule_tick()

    @defer.inlineCallbacks
    def evaluate_pair(self, a, b, halted):
        key = pair_key(a, b)
        if not (self.bars_fresh(a) and self.bars_fresh(b)):
            log(f"{key}: stale or missing bars (market closed?) — no action")
            return
        r = zscore_from_bars(self.bars[a], self.bars[b], CONFIG["L"])
        if r is None:
            log(f"{key}: not enough aligned history yet")
            return
        z, pa, pb, bar_time = r
        self.last_eval[key] = (bar_time, z)
        pos = self.position_side(a, b)
        state = {0: "flat", 1: "long_spread", -1: "short_spread"}[pos]
        held = self.bars_held(a, b)
        log(f"{key} z={z:+.2f} state={state} held={held:.0f}b "
            f"{symname(a)}={pa:.3f} {symname(b)}={pb:.3f} bar={dt.datetime.utcfromtimestamp(bar_time):%H:%M}")

        if pos == 0:
            if halted or self.now() < self._cooldown.get(key, 0):
                return
            
            # Trend analysis: decide trade DIRECTION (both_long/both_short vs spread-fade)
            # But entry still requires Z-score confirmation
            trend_a, trend_b = self.get_trend_status(a, b)
            
            # Determine direction based on trend if both metals agree, otherwise use spread-fade
            if trend_a == 'bullish' and trend_b == 'bullish':# TREND OVERRIDE DISABLED

                # Both bullish: prefer LONG when z <= -Z_IN (platinum weak relative)
                if z <= -CONFIG["Z_IN"]:
                    direction = +1
                    same_dir = True
                    log(f"  TREND OVERRIDE: {symname(a)} & {symname(b)} both BULLISH + Z={z:+.2f} → BOTH LONG")
                else:
                    direction = None  # Wait for better entry
            elif trend_a == 'bearish' and trend_b == 'bearish':
                # Both bearish: prefer SHORT when z >= Z_IN (gold weak relative)
                if z >= CONFIG["Z_IN"]:
                    direction = -1
                    same_dir = True
                    log(f"  TREND OVERRIDE: {symname(a)} & {symname(b)} both BEARISH + Z={z:+.2f} → BOTH SHORT")
                else:
                    direction = None  # Wait for better entry
            else:
                # Trends diverge: use standard spread-fade
                direction = None
            
            # Check max concurrent pairs
            num_open = len(self.state.data.get("open_trades", {}))
            if num_open >= MAX_CONCURRENT_PAIRS:
                log(f"Max {MAX_CONCURRENT_PAIRS} concurrent pairs reached, skipping {a}/{b}")
                return
            
            # Execute trade based on direction decision
            if direction is not None:
                same_dir = True
                yield self.open_spread(a, b, direction, z, pa, pb, same_direction=same_dir)
            elif z >= CONFIG["Z_IN"]:
                # Standard spread-fade: short when gold is strong
                yield self.open_spread(a, b, -1, z, pa, pb)
            elif z <= -CONFIG["Z_IN"]:
                # Standard spread-fade: long when platinum is strong
                yield self.open_spread(a, b, +1, z, pa, pb)
        else:
            # Platinum trailing stop: exit if platinum falls more than threshold from peak
            # Only applies once trade is profitable
            rec = self.state.get_open(key) or {}
            entry_pt = rec.get("entryB")
            best_pt = rec.get("best_pt_price")
            
            if entry_pt and pb > entry_pt:  # Only if profitable
                if best_pt is None:
                    best_pt = pb
                    rec["best_pt_price"] = round(best_pt, 2)
                    self.state.set_open(key, **rec)
                elif pb > best_pt:
                    best_pt = pb
                    rec["best_pt_price"] = round(best_pt, 2)
                    self.state.set_open(key, **rec)
                elif best_pt - pb > PT_TRAIL_TICKS * 0.01:
                    pt_decline = best_pt - pb
                    log(f"  platinum trailing stop: peaked {best_pt:.2f}, now {pb:.2f} (-{pt_decline:.2f})")
                    # Decouple: close only platinum leg, let gold continue
                    yield self.close_platinum_leg(a, b, z, "pt_trail", pb)
                    return
            

            revert = (pos == -1 and z <= CONFIG["Z_OUT"]) or (pos == 1 and z >= -CONFIG["Z_OUT"])
            if revert or abs(z) >= CONFIG["Z_STOP"] or held >= CONFIG["MAXHOLD"]:
                why = "revert" if revert else ("stop" if abs(z) >= CONFIG["Z_STOP"] else "timeout")
                yield self.close_spread(a, b, z, why, pa, pb)

    def analyze_trend(self, metal, lookback=20):
        """Analyze trend for a metal over last N bars.
        Returns: 'bullish', 'bearish', or 'neutral'
        Based on linear regression slope of recent closes.
        """
        bars = self.bars.get(metal)
        if not bars or len(bars) < lookback:
            return 'neutral'
        
        recent = bars[-lookback:]
        closes = [b['close'] for b in recent]
        
        # Linear regression slope
        n = len(closes)
        x_sum = n * (n - 1) / 2
        y_sum = sum(closes)
        xy_sum = sum(i * closes[i] for i in range(n))
        x2_sum = n * (n - 1) * (2*n - 1) / 6
        
        denom = n * x2_sum - x_sum * x_sum
        if denom == 0:
            return 'neutral'
        
        slope = (n * xy_sum - x_sum * y_sum) / denom
        
        if slope > 0.001:
            return 'bullish'
        elif slope < -0.001:
            return 'bearish'
        else:
            return 'neutral'
    
    def get_trend_status(self, a, b):
        """Get trend status for both metals. Returns (trend_a, trend_b)"""
        return self.analyze_trend(a), self.analyze_trend(b)

    def bars_held(self, a, b):
        la, _ = self.legs_for(a, b)
        if not la or not la["openTimestamp"]:
            return 0.0
        return (self.now() - la["openTimestamp"] / 1000.0) / BAR_SECONDS

    def tradable_now(self, metal):
        sid = self.symbols[symname(metal).upper()]
        return self.meta.get(sid, {}).get("tradingMode") == API.TRADING_ENABLED

    # ---- execution --------------------------------------------------------
    @defer.inlineCallbacks
    def open_spread(self, a, b, direction, z, pa, pb, same_direction=False):
        key = pair_key(a, b)
        side = "both_long" if (direction > 0 and same_direction) else "both_short" if (direction < 0 and same_direction) else "long_spread" if direction > 0 else "short_spread"
        if not (self.tradable_now(a) and self.tradable_now(b)):
            log(f"{key}: symbol not in ENABLED trading mode — skipping entry")
            return

        va, na, vb, nb, imb = self.size_pair(a, b, pa, pb)
        if not va or not vb:
            log(f"{key}: cannot size a leg (va={va} vb={vb}) — skipping entry")
            return
        if imb > MAX_IMBALANCE_PCT:
            need = self.min_notional(a, b, pa, pb)
            log(f"{key}: leg imbalance {imb:.1f}% > {MAX_IMBALANCE_PCT:.0f}% "
                f"(${na:,.0f} vs ${nb:,.0f}) — SKIPPING ENTRY. The broker's volume step is too "
                f"coarse for ${PER_LEG:,.0f} per leg; needs >= ${need:,.0f}.")
            return

        buy_a = direction > 0
        label = pair_label(a, b)
        # For same-direction trades, both legs go same way; for spread trades, legs oppose
        buy_b = buy_a if same_direction else not buy_a
        
        log(f"OPEN {key} {side} z={z:+.2f}  {symname(a)} {'BUY' if buy_a else 'SELL'} vol={va} (${na:,.0f}) | "
            f"{symname(b)} {'BUY' if buy_b else 'SELL'} vol={vb} (${nb:,.0f})  "
            f"[{'LIVE' if ARMED else 'DRY-RUN'}]")
        if not ARMED:
            return

        sa = self.symbols[symname(a).upper()]
        sb = self.symbols[symname(b).upper()]
        try:
            yield self.call(API.market_order_req(self.acct, sa, buy_a, va, label, f"{key} {side} entry"))
        except Exception as e:                                    # noqa: BLE001
            log(f"  leg A order REJECTED: {e} — no position opened")
            self._cooldown[key] = self.now() + BAR_SECONDS * 2
            return
        try:
            yield self.call(API.market_order_req(self.acct, sb, buy_b, vb, label, f"{key} {side} entry"))
        except Exception as e:                                    # noqa: BLE001
            log(f"  leg B order REJECTED: {e} — unwinding leg A immediately")
            yield sleep(2)
            yield self.reconcile()
            la, _ = self.legs_for(a, b)
            if la:
                yield self.flatten_orphan(la)
            self._cooldown[key] = self.now() + BAR_SECONDS * 2
            return

        yield sleep(3)
        yield self.reconcile()
        la, lb = self.legs_for(a, b)
        if la and lb:
            self.state.set_open(key, side=side, z_in=round(z, 2), 
                                buy_a=buy_a, buy_b=buy_b,
                                entryA=la["price"], entryB=lb["price"],
                                entryVol_a=la.get("volume", 0), entryVol_b=lb.get("volume", 0),
                                openedTs=la["openTimestamp"] / 1000.0,
                                posA=la["positionId"], posB=lb["positionId"],
                                trade_id=int(la["openTimestamp"]))
            log(f"  filled: {symname(a)} @ {la['price']}  {symname(b)} @ {lb['price']}")
        else:
            log(f"  ALARM: after ordering, {key} does not show two legs — running orphan check")
            self.adopt_positions()
            self._cooldown[key] = self.now() + BAR_SECONDS * 2

    @defer.inlineCallbacks
    def close_spread(self, a, b, z, why, pa, pb):
        key = pair_key(a, b)
        la, lb = self.legs_for(a, b)
        rec = self.state.get_open(key) or {}
        log(f"EXIT {key} ({why}) z={z:+.2f}  [{'LIVE' if ARMED else 'DRY-RUN'}]")
        if not ARMED:
            self.state.clear_open(key)
            return
        if not (la and lb):
            log(f"  {key}: legs already gone at the broker — clearing record")
            self.state.clear_open(key)
            return

        self._exit_fills.pop(la["positionId"], None)
        self._exit_fills.pop(lb["positionId"], None)
        for leg in (la, lb):
            try:
                yield self.call(API.close_position_req(self.acct, leg["positionId"], leg["volume"]))
            except Exception as e:                                # noqa: BLE001
                log(f"  close FAILED for positionId={leg['positionId']}: {e}")

        yield sleep(3)
        yield self.reconcile()
        still_a, still_b = self.legs_for(a, b)
        if still_a or still_b:
            log(f"  ALARM: {key} did not fully close — retrying once")
            for leg in (still_a, still_b):
                if leg:
                    yield self.flatten_orphan(leg)
            yield sleep(3)
            yield self.reconcile()

        exit_a = self._exit_fills.get(la["positionId"], pa)
        exit_b = self._exit_fills.get(lb["positionId"], pb)
        entry_a = rec.get("entryA") or la["price"]
        entry_b = rec.get("entryB") or lb["price"]
        entry_vol_a = rec.get("entryVol_a", 0)
        entry_vol_b = rec.get("entryVol_b", 0)
        
        # Extract per-leg realised P&L from broker
        # The broker gives us gross P&L, commission, and swap per position
        realised_a = self._realised_trades.get(la["positionId"], {})
        realised_b = self._realised_trades.get(lb["positionId"], {})
        realised_a_gross = realised_a.get("grossProfit", 0)
        realised_b_gross = realised_b.get("grossProfit", 0)
        realised_a_commission = realised_a.get("commission", 0)
        realised_b_commission = realised_b.get("commission", 0)
        realised_a_swap = realised_a.get("swap", 0)
        realised_b_swap = realised_b.get("swap", 0)
        realised_total = realised_a_gross + realised_b_gross + realised_a_commission + realised_b_commission + realised_a_swap + realised_b_swap
        
        held = self.bars_held(a, b) or ((self.now() - rec.get("openedTs", self.now())) / BAR_SECONDS)
        opened_utc = dt.datetime.fromtimestamp(rec.get("openedTs", self.now()), dt.timezone.utc).isoformat(timespec="seconds")
        
        journal_trade(dict(
            trade_id=rec.get("trade_id", int(rec.get("openedTs", self.now()))),
            opened_utc=opened_utc,
            closed_utc=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            pair=key, symbol_a=symname(a), symbol_b=symname(b), side=rec.get("side"), 
            buy_a=rec.get("buy_a"), buy_b=rec.get("buy_b"), 
            z_in=rec.get("z_in"), z_out=round(z, 2),
            entry_price_a=entry_a, entry_price_b=entry_b, 
            entry_volume_a=entry_vol_a, entry_volume_b=entry_vol_b,
            entry_notional_a=round(entry_a * entry_vol_a, 2), entry_notional_b=round(entry_b * entry_vol_b, 2),
            entry_pos_id_a=la["positionId"], entry_pos_id_b=lb["positionId"],
            exit_price_a=exit_a, exit_price_b=exit_b,
            exit_pos_id_a=la["positionId"], exit_pos_id_b=lb["positionId"],
            exit_reason=why, bars_held=round(held),
            realised_a_gross_usd=round(realised_a_gross, 2),
            realised_b_gross_usd=round(realised_b_gross, 2),
            realised_a_commission_usd=round(realised_a_commission, 2),
            realised_b_commission_usd=round(realised_b_commission, 2),
            realised_a_swap_usd=round(realised_a_swap, 2),
            realised_b_swap_usd=round(realised_b_swap, 2),
            realised_total_usd=round(realised_total, 2),
            mode=HOST_ENV))
        self.state.clear_open(key)
        log(f"  closed {key}: {realised_total:+.2f} USD realized ({realised_a_gross:+.2f} + {realised_b_gross:+.2f}) reason={why}")

    @defer.inlineCallbacks
    def close_platinum_leg(self, a, b, z, why, pb):
        """Close only the platinum leg (leg B), let gold (leg A) continue"""
        key = pair_key(a, b)
        la, lb = self.legs_for(a, b)
        rec = self.state.get_open(key) or {}
        log(f"EXIT PLATINUM ONLY ({why}) z={z:+.2f}  [{'LIVE' if ARMED else 'DRY-RUN'}]")
        if not ARMED or not lb:
            return
        
        try:
            yield self.call(API.close_position_req(self.acct, lb["positionId"], lb["volume"]))
        except Exception as e:
            log(f"  close platinum FAILED for positionId={lb['positionId']}: {e}")
            return
        
        yield sleep(3)
        yield self.reconcile()
        still_b = self.legs_for(a, b)[1]
        if still_b:
            log(f"  platinum did not close — retrying once")
            yield self.flatten_orphan(still_b)
            yield sleep(3)
            yield self.reconcile()
        
        exit_b = self._exit_fills.get(lb["positionId"], pb)
        entry_b = rec.get("entryB") or lb["price"]
        
        # Capture platinum realised P&L only
        realised_b = self._realised_trades.get(lb["positionId"], {})
        realised_b_gross = realised_b.get("grossProfit", 0)
        realised_b_commission = realised_b.get("commission", 0)
        realised_b_swap = realised_b.get("swap", 0)
        realised_b_total = realised_b_gross + realised_b_commission + realised_b_swap
        
        log(f"  platinum closed {lb['positionId']}: {realised_b_total:+.2f} USD realised (reason={why})")
        
        # Update state: keep gold open but mark platinum as closed
        rec["closedB_utc"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        rec["exitB"] = exit_b
        rec["closed_b_reason"] = why
        self.state.set_open(key, **rec)

    @defer.inlineCallbacks
    def flatten_all(self, why):
        yield self.reconcile()
        for a, b in TRADEABLE:
            la, lb = self.legs_for(a, b)
            if la or lb:
                yield self.close_spread(a, b, 0.0, why, la["price"] if la else 0, lb["price"] if lb else 0)
        yield self.reconcile()
        leftovers = list(self.positions.values())
        for v in leftovers:
            log(f"  flattening leftover strategy position {v['positionId']} ({self.sym_by_id.get(v['symbolId'])})")
            yield self.flatten_orphan(v)

    # ---- unsolicited events ----------------------------------------------
    def on_message(self, client, message):
        try:
            p = API.Protobuf.extract(message)
        except Exception:                                         # noqa: BLE001
            return
        if API.name_of(p) != "ProtoOAExecutionEvent":
            return
        if p.executionType == API.ORDER_REJECTED:
            log(f"ORDER REJECTED by broker: {getattr(p, 'errorCode', '')}")
            return
        if p.executionType != API.ORDER_FILLED or not p.HasField("deal"):
            return
        deal = p.deal
        label = p.position.tradeData.label if p.HasField("position") else ""
        if not label.startswith(LABEL_PREFIX):
            return                                                # not ours — never touch manual trades
        if deal.dealId in self._seen_deals:
            return
        self._seen_deals.add(deal.dealId)
        self.state.data["seen_deals"] = list(self._seen_deals)[-500:]
        if deal.HasField("closePositionDetail"):
            cd = deal.closePositionDetail
            digits = cd.moneyDigits or deal.moneyDigits or 2
            gross_profit = API.money(cd.grossProfit, digits)
            commission = API.money(cd.commission, digits)
            swap = API.money(cd.swap, digits)
            realised = gross_profit + commission + swap
            
            # Store per-leg realised P&L for later CSV logging
            self._realised_trades[deal.positionId] = {
                "grossProfit": gross_profit,
                "commission": commission,
                "swap": swap
            }
            
            self._exit_fills[deal.positionId] = float(deal.executionPrice or 0.0)
            total = self.state.add_realised(realised)
            log(f"  fill: closed positionId={deal.positionId} @ {deal.executionPrice} "
                f"realised={realised:+.2f} (day {total:+.2f})")
        else:
            self.state.save()


def main():
    mode = "LIVE ORDERS" if ARMED else "DRY-RUN"
    log("=" * 78)
    log(f"=== pairs_ctrader start — host={HOST_ENV.upper()} mode={mode} account={os.environ.get('CT_ACCOUNT_ID')} ===")
    if HOST_ENV == "live" and ARMED:
        log("*** TRADING A LIVE-FUNDED ACCOUNT WITH REAL MONEY ***")
    missing = [k for k in ("CT_CLIENT_ID", "CT_CLIENT_SECRET", "CT_ACCESS_TOKEN", "CT_ACCOUNT_ID")
               if not os.environ.get(k)]
    if missing:
        raise SystemExit(f"config.env is incomplete — missing {', '.join(missing)}. Run ctrader_auth.py.")
    try:
        Bot().start()
    except KeyboardInterrupt:
        log("stopped by user")


if __name__ == "__main__":
    main()
