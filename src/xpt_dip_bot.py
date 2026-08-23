"""
xpt_dip_bot.py — the bot. Buys a one-day dip in platinum inside a multi-day
uptrend on an IC Markets DEMO account. Long only. One position at a time.

    python src/xpt_dip_bot.py                 DRY-RUN, persistent loop
    python src/xpt_dip_bot.py --once          DRY-RUN, single pass
    python src/xpt_dip_bot.py --live          sends orders — still demo only

Broker-agnostic. `XPT_BROKER=ctrader` (default) trades the second cTrader
account over the same Open API socket the pairs bot uses; `XPT_BROKER=mt5`
trades a MetaTrader 5 demo. Nothing in this file knows the difference.

Structure, and why:

    xpt_dip.py       the rule. Pure functions. FROZEN. No broker, no clock, no I/O.
    risk.py          the refusals. Pure arithmetic. No broker import at all.
    broker.py        the adapter contract and the factory.
    ct_session.py    everything that knows what cTrader is.
    mt5_session.py   everything that knows what MT5 is.
    this file        the loop that joins them, and nothing else.

The rule is not re-derived, re-tuned or "improved" here. If you think a parameter
is wrong, that is a conversation with Leon and an out-of-sample test, not an edit.

Every entry carries its stop in the same request. There is no code path that does
otherwise. See docs/XPT_DIP_KICKOFF.md rule 3 for why that is written in capitals.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import xpt_dip                                              # noqa: E402
from xpt_dip import Bar, evaluate, trail, MAX_HOLD_H, WARMUP  # noqa: E402
from risk import OrderIntent, RiskGate, RiskRefusal          # noqa: E402
from broker import (                                         # noqa: E402
    bar_index_at_or_before, broker_errors, broker_name, load_config, open_broker,
)

BROKER_ERRORS = broker_errors()

JOURNAL = os.path.join(ROOT, "journal")
os.makedirs(JOURNAL, exist_ok=True)

LOG_PATH = os.path.join(JOURNAL, "xpt_dip.log")
STATE_PATH = os.path.join(JOURNAL, "state.json")
HEARTBEAT = os.path.join(JOURNAL, "heartbeat.txt")
STOP_FILE = os.path.join(JOURNAL, "STOP")
DECISIONS = os.path.join(JOURNAL, "decisions.csv")
TRADES = os.path.join(JOURNAL, "trades.csv")

BUFFER_BARS = 260          # warm-up is 106; 260 leaves room for a 72-bar hold


# ---------------------------------------------------------------- plumbing

def log(msg: str) -> None:
    line = f"{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}  {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def append_csv(path: str, header, row) -> None:
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(header)
        w.writerow(row)


def read_state() -> dict:
    if not os.path.exists(STATE_PATH):
        return {}
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        log("state.json unreadable — treating as empty and reconciling from broker")
        return {}


def write_state(state: dict) -> None:
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)
    os.replace(tmp, STATE_PATH)


def heartbeat(note: str) -> None:
    with open(HEARTBEAT, "w", encoding="utf-8") as fh:
        fh.write(f"{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')} {note}\n")


def utc(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------- the bot

class Bot:
    def __init__(self, session, gate: RiskGate, live: bool):
        self.s = session
        self.gate = gate
        self.live = live
        self.last_bar_ts = 0

    # -- one pass -------------------------------------------------------

    def pass_once(self) -> None:
        bars = self.s.closed_h1_bars(BUFFER_BARS)
        if len(bars) < WARMUP + 5:
            log(f"only {len(bars)} closed bars, need {WARMUP + 5} — waiting")
            return

        now_idx = len(bars) - 1
        newest = bars[now_idx].ts
        positions = self.s.our_positions()

        foreign = self.s.foreign_positions()
        if foreign:
            log(f"NOTE: {len(foreign)} position(s) on {self.s.symbol} that are not "
                f"ours — not touching them: {', '.join(foreign)}")

        state = read_state()

        if positions:
            self.manage(positions[0], bars, now_idx, state)
        else:
            if state.get("ticket"):
                self.record_exit(state, bars, now_idx)
                write_state({})
                state = {}
            # Only look for an entry once per closed bar.
            if newest != self.last_bar_ts:
                self.look_for_entry(bars, now_idx)

        self.last_bar_ts = newest

    # -- managing an open position --------------------------------------

    def manage(self, pos, bars, now_idx, state) -> None:
        # 1. The dollar backstop. Runs first, every pass, independent of bars.
        #    This is what catches a stop that gapped, was rejected, or vanished.
        if self.gate.hard_loss_breached(pos):
            log(f"HARD LOSS BACKSTOP: floating {pos.profit:+.2f} beyond "
                f"-{self.gate.max_position_loss:.2f} — closing ticket {pos.ticket}")
            self.s.close_position(pos, "hard-loss")
            return

        # 2. A position with no stop on the broker is an emergency, not a warning.
        if not pos.stop:
            log(f"ALERT: ticket {pos.ticket} has NO STOP on the broker. "
                "Closing immediately rather than running unprotected.")
            self.s.close_position(pos, "no-stop")
            return

        entry_idx = bar_index_at_or_before(bars, pos.open_time)
        if entry_idx is None:
            log(f"entry bar for ticket {pos.ticket} (opened {utc(pos.open_time)}) is "
                "outside the bar buffer — holding, not trailing, and escalating")
            return

        held = now_idx - entry_idx

        # 3. Max hold. The longest real hold Leon ever ran was 71 hours.
        if held >= MAX_HOLD_H:
            log(f"max hold reached ({held}h) — closing ticket {pos.ticket}")
            self.s.close_position(pos, "max-hold")
            return

        # 4. Ratchet the stop. Once per closed bar; never away from price.
        if bars[now_idx].ts != state.get("last_trail_ts"):
            proposed = trail(pos.stop, bars, entry_idx, now_idx)
            applied = RiskGate.ratchet(pos.stop, proposed, pos.side)
            if applied > pos.stop:
                if self.s.modify_stop(pos, applied):
                    state["stop"] = applied
            state["last_trail_ts"] = bars[now_idx].ts
            state.setdefault("ticket", pos.ticket)
            write_state(state)

        bid, ask, spread_bp = self.s.tick()
        log(f"holding #{pos.ticket} {pos.volume} lots  entry {pos.open_price:.2f} "
            f"stop {pos.stop:.2f}  held {held}h/{MAX_HOLD_H}h  "
            f"float {pos.profit:+.2f}  spread {spread_bp:.1f}bp")

    # -- looking for an entry -------------------------------------------

    def look_for_entry(self, bars, now_idx) -> None:
        sig = evaluate(bars, now_idx)
        bar_time = utc(bars[now_idx].ts)

        ma_now = xpt_dip._sma(bars, now_idx, xpt_dip.TREND_HOURS)
        ma_then = xpt_dip._sma(bars, now_idx - xpt_dip.TREND_SLOPE_H, xpt_dip.TREND_HOURS)
        pos24 = xpt_dip.range_position(bars, now_idx)
        ret24 = bars[now_idx].c / bars[now_idx - xpt_dip.DIP_HOURS].c - 1.0
        bid, ask, spread_bp = self.s.tick()

        # Every input to every decision, logged. A BUY must be reproducible by
        # hand from this row alone.
        append_csv(
            DECISIONS,
            ["bar_utc", "action", "close", "sma72", "sma72_24h_ago", "ret24h",
             "range_pos", "atr24", "stop", "spread_bp", "reason"],
            [bar_time, sig.action, f"{sig.price:.2f}",
             f"{ma_now:.2f}" if ma_now else "",
             f"{ma_then:.2f}" if ma_then else "",
             f"{ret24 * 100:.2f}%",
             f"{pos24:.3f}" if pos24 is not None else "",
             f"{sig.atr:.2f}", f"{sig.stop:.2f}", f"{spread_bp:.1f}", sig.reason],
        )

        if sig.action != "BUY":
            log(f"{bar_time}  FLAT  {sig.price:.2f}  {sig.reason}")
            return

        log(f"{bar_time}  SIGNAL BUY  close {sig.price:.2f}  stop {sig.stop:.2f} "
            f"({sig.price - sig.stop:.2f} wide)  {sig.reason}")

        meta = self.s.symbol_meta()
        equity = self.s.equity()
        daily = self.s.daily_pnl()

        # The signal was computed on the bar close. We deal at the current ask,
        # so the stop travels with the price — the DISTANCE is the rule's output,
        # not the level.
        distance = sig.price - sig.stop
        entry_price = ask
        stop_price = entry_price - distance

        intent = OrderIntent(symbol=self.s.symbol, side="BUY", price=entry_price,
                             stop=stop_price, reason=sig.reason)
        try:
            volume = self.gate.check_entry(
                intent, meta, equity, self.s.our_positions(), daily)
        except RiskRefusal as r:
            log(f"REFUSED  {r.code}: {r.detail}")
            append_csv(DECISIONS,
                       ["bar_utc", "action", "close", "sma72", "sma72_24h_ago",
                        "ret24h", "range_pos", "atr24", "stop", "spread_bp", "reason"],
                       [bar_time, "REFUSED", f"{sig.price:.2f}", "", "", "", "",
                        f"{sig.atr:.2f}", f"{stop_price:.2f}", f"{spread_bp:.1f}",
                        f"{r.code}: {r.detail}"])
            return

        risk_dollars = distance * meta.contract_size * volume
        log(f"sizing: equity {equity:.2f} x {self.gate.risk_frac:.2%} = "
            f"{equity * self.gate.risk_frac:.2f} budget; stop {distance:.2f} wide x "
            f"{meta.contract_size:g} oz/lot = {distance * meta.contract_size:.2f} per lot "
            f"-> {volume} lots risking {risk_dollars:.2f}")

        try:
            result = self.s.buy_with_stop(volume, stop_price)
        except BROKER_ERRORS as e:
            log(f"ENTRY FAILED: {e}")
            return

        if result is None:      # dry run
            return

        write_state({
            "ticket": int(getattr(result, "ticket", None) or result.order),
            "entry_ts": int(bars[now_idx].ts),
            "entry_price": float(getattr(result, "open_price", None) or result.price),
            "initial_stop": float(stop_price),
            "stop": float(stop_price),
            "volume": float(result.volume),
            "broker": broker_name(),
            "entry_spread_bp": float(spread_bp),
            "entry_reason": sig.reason,
            "risk_dollars": float(risk_dollars),
            "last_trail_ts": int(bars[now_idx].ts),
        })

    # -- a position we had is gone --------------------------------------

    def record_exit(self, state, bars, now_idx) -> None:
        """The broker closed it — stop hit, or we closed it last pass. Find the
        closing deal so the journal records the real fill, not our guess."""
        ticket = state.get("ticket")
        bid, ask, spread_bp = self.s.tick()
        exit_price, exit_reason, profit, exit_ts = None, "closed", None, 0
        try:
            exit_price, exit_ts, profit, exit_reason = self.s.closing_deal(ticket)
        except Exception as e:
            log(f"could not read closing deal for {ticket}: {e}")

        entry = state.get("entry_price") or 0.0
        gross_bp = ((exit_price / entry - 1.0) * 10_000.0
                    if exit_price and entry else None)

        append_csv(
            TRADES,
            ["ticket", "entry_utc", "exit_utc", "hold_hours", "entry_price",
             "initial_stop", "stop_attached_at_entry", "volume",
             "exit_price", "exit_reason", "profit", "gross_bp",
             "entry_spread_bp", "exit_spread_bp", "risk_dollars", "entry_reason"],
            [ticket, utc(state.get("entry_ts", 0)),
             utc(exit_ts) if exit_ts else "",
             f"{(exit_ts - state.get('entry_ts', exit_ts)) / 3600.0:.1f}" if exit_ts else "",
             f"{entry:.2f}",
             f"{state.get('initial_stop', 0):.2f}",
             "yes" if state.get("initial_stop") else "NO",
             state.get("volume", ""),
             f"{exit_price:.2f}" if exit_price else "",
             exit_reason, f"{profit:.2f}" if profit is not None else "",
             f"{gross_bp:.1f}" if gross_bp is not None else "",
             f"{state.get('entry_spread_bp', 0):.1f}", f"{spread_bp:.1f}",
             f"{state.get('risk_dollars', 0):.2f}", state.get("entry_reason", "")],
        )
        log(f"TRADE CLOSED #{ticket}  entry {entry:.2f} -> exit "
            f"{exit_price if exit_price else '?'}  {exit_reason}  "
            f"P&L {profit if profit is not None else '?'}  "
            f"{f'{gross_bp:+.1f}bp' if gross_bp is not None else ''}")


# ---------------------------------------------------------------- runner

def kill_switch(session, live) -> bool:
    if not os.path.exists(STOP_FILE):
        return False
    log("KILL SWITCH: journal/STOP exists. Closing our positions and halting.")
    for p in session.our_positions():
        session.close_position(p, "kill-switch")
    write_state({})
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="XPT dip bot — IC Markets demo")
    ap.add_argument("--live", action="store_true",
                    help="actually send orders (still refuses a non-demo account)")
    ap.add_argument("--once", action="store_true",
                    help="single pass then exit (for cron / Task Scheduler)")
    ap.add_argument("--interval", type=int, default=60,
                    help="seconds between passes in loop mode")
    args = ap.parse_args()

    load_config()
    symbol = os.environ.get("XPT_SYMBOL", "XPTUSD")
    gate = RiskGate(
        symbol=symbol,
        risk_frac=float(os.environ.get("XPT_RISK_FRAC", "0.02")),
        max_daily_loss=float(os.environ.get("XPT_MAX_DAILY_LOSS", "4000")),
        max_position_loss=float(os.environ.get("XPT_MAX_POSITION_LOSS", "3000")),
        allow_short=False,          # not configurable. See kickoff rule 2.
        max_notional_mult=float(os.environ.get("XPT_MAX_NOTIONAL_MULT", "10")),
    )

    log(f"=== start  broker={broker_name()}  "
        f"mode={'LIVE-DEMO' if args.live else 'DRY-RUN'}  symbol={symbol} "
        f"risk={gate.risk_frac:.2%}  daily_cap=-{gate.max_daily_loss:.0f} "
        f"pos_cap=-{gate.max_position_loss:.0f} ===")

    try:
        session = open_broker(symbol, dry_run=not args.live, log=log)
    except Exception as e:
        log(f"FATAL: {e}")
        return 2

    # The caps and the risk fraction have to be arithmetically compatible with
    # the account they are pointed at. Check once, against real equity, at start.
    try:
        gate.validate_against_equity(session.equity())
    except ValueError as e:
        log(f"FATAL CONFIG: {e}")
        session.close()
        return 3

    # Ask the broker what margin it wants for a probe volume and compare it with
    # what we think that volume is worth. This is the ONLY check that can catch
    # a wrong contract size, because every check made from our own numbers
    # divides and multiplies by the same wrong constant and comes out clean.
    try:
        log("volume scale: " + str(session.verify_volume_scale()))
    except Exception as e:
        log(f"FATAL: {e}")
        session.close()
        return 4

    bot = Bot(session, gate, args.live)
    try:
        while True:
            try:
                if kill_switch(session, args.live):
                    heartbeat("halted by journal/STOP")
                    return 0
                session.maybe_refresh_token()
                bot.pass_once()
                heartbeat("ok")
            except BROKER_ERRORS as e:
                log(f"broker error: {e}")
                heartbeat(f"broker error: {e}")
                # Reconnect rather than die; systemd/Task Scheduler restarts are
                # a blunter instrument and lose the bar buffer.
                try:
                    session.close()
                    session = open_broker(symbol, dry_run=not args.live, log=log)
                    bot.s = session
                except Exception as e2:
                    log(f"reconnect failed: {e2}")
                    return 2
            except Exception:
                log("UNEXPECTED ERROR — staying flat this pass\n" + traceback.format_exc())
                heartbeat("error")
            if args.once:
                return 0
            time.sleep(max(10, args.interval))
    except KeyboardInterrupt:
        log("interrupted — leaving broker state exactly as it is")
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
