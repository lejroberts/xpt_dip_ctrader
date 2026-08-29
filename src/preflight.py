"""
preflight.py — answer, in one screen, whether this box can run the bot.

    python src/preflight.py

It sends nothing and changes nothing. Every line is either OK or a reason not to
proceed, with the fix next to it. Run it after filling in config.env and before
Phase 2, and again any time something behaves oddly.

Works against whichever broker `XPT_BROKER` selects. The cTrader path is the
interesting one for this project: it is the same Open API connection the pairs
bot uses, on a different account, so most of what can go wrong is about which
account you are pointed at rather than whether anything is installed.
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from broker import broker_name, load_config, open_broker    # noqa: E402
from risk import RiskGate                                    # noqa: E402
from xpt_dip import WARMUP, evaluate                         # noqa: E402

OK, BAD, WARN = "  OK  ", " FAIL ", " WARN "
failures = []


def line(status, label, detail=""):
    print(f"[{status}] {label:<30} {detail}")
    if status == BAD:
        failures.append(label)


def check_ctrader_config() -> None:
    for key in ("CT_CLIENT_ID", "CT_CLIENT_SECRET", "CT_ACCESS_TOKEN"):
        line(OK if os.environ.get(key) else BAD, key,
             "set (value never printed)" if os.environ.get(key)
             else "missing — copy it from the pairs bot's own config.env")

    account = os.environ.get("CT_ACCOUNT_ID", "").strip()
    pairs = os.environ.get("CT_PAIRS_ACCOUNT_ID", "").strip()
    line(OK if account else BAD, "CT_ACCOUNT_ID",
         account or "missing — run `python src/ct_accounts.py` to list the "
                    "accounts this token covers")
    if not pairs:
        line(WARN, "CT_PAIRS_ACCOUNT_ID",
             "not set. Set it to the pairs bot's account id — the bot refuses "
             "to start if the two ever match, but only if it knows what to "
             "compare against.")
    elif account and pairs == account:
        line(BAD, "CT_PAIRS_ACCOUNT_ID",
             f"{pairs} is the SAME account as CT_ACCOUNT_ID. Two bots on one "
             "book confuse each other's position state and daily P&L.")
    else:
        line(OK, "CT_PAIRS_ACCOUNT_ID", f"{pairs} — different account, good")
    line(OK, "CT_HOST", os.environ.get("CT_HOST", "demo") + " (demo enforced in code)")


def check_mt5_config() -> None:
    for key in ("MT5_LOGIN", "MT5_SERVER"):
        line(OK if os.environ.get(key) else BAD, key,
             os.environ.get(key, "missing — copy config.env.template"))
    line(OK if os.environ.get("MT5_PASSWORD") else BAD, "MT5_PASSWORD",
         "set (value never printed)" if os.environ.get("MT5_PASSWORD")
         else "missing — type it into config.env yourself")
    line(OK, "MT5_TRANSPORT", os.environ.get("MT5_TRANSPORT", "native"))


def main() -> int:
    load_config()
    which = broker_name()
    print(f"XPT DIP preflight — broker: {which}\n")

    if which == "ctrader":
        try:
            import ctrader_open_api  # noqa: F401
            line(OK, "ctrader-open-api", "installed")
        except ImportError:
            line(BAD, "ctrader-open-api", "pip install ctrader-open-api")
            return 1
        check_ctrader_config()
    elif which == "mt5":
        check_mt5_config()
    else:
        line(BAD, "XPT_BROKER", f"{which!r} is not a broker")
        return 1

    if failures:
        print(f"\nNOT READY — fix the FAIL lines above before connecting.")
        return 1

    symbol = os.environ.get("XPT_SYMBOL", "XPTUSD")
    try:
        session = open_broker(symbol, dry_run=True, log=lambda m: None)
    except Exception as e:
        line(BAD, "connection", str(e))
        print("\nNOT READY.")
        return 1

    try:
        # Identity. On cTrader this is the whole point: the right account, and
        # demonstrably not the other one.
        if which == "ctrader":
            line(OK, "account", f"{session.account_id} "
                                f"(login {session.trader.traderLogin}, "
                                f"{session.trader.brokerName})")
            line(OK, "DEMO guard", "broker reports isLive=false")
        else:
            info = session.account
            line(OK, "account", f"{info.login} @ {info.server}")
            line(OK, "DEMO guard", f"trade_mode={info.trade_mode} (demo)")

        equity = session.equity()
        line(OK, "equity", f"{equity:,.2f}")

        meta = session.symbol_meta()
        line(OK, f"symbol {meta.name}",
             f"contract {meta.contract_size:g} per volume unit  "
             f"step {meta.volume_step:g}  min {meta.volume_min:g}  "
             f"digits {meta.digits}")

        # The one check that cannot be fooled by our own assumptions.
        try:
            line(OK, "volume scale", session.verify_volume_scale())
        except Exception as e:
            line(BAD, "volume scale", str(e))

        line(OK if meta.stops_level_points == 0 else WARN, "min stop distance",
             f"{meta.stops_level_points} points "
             f"(= {meta.stops_level_points * meta.point:.2f}); a 1.45xATR stop "
             "on platinum is around $17")

        bid, ask, spread_bp = session.tick()
        verdict = ("cheaper than the 11 bp the backtest assumed" if spread_bp < 10
                   else "about the 11 bp the backtest assumed" if spread_bp <= 13
                   else "WORSE than the 11 bp assumed — the net margin is only "
                        "10 bp. See GATE 1.")
        line(OK if spread_bp <= 13 else WARN, "spread right now",
             f"{bid:.2f} / {ask:.2f} = {spread_bp:.1f} bp — {verdict}")
        print("        (one sample is not a measurement. Run recorder.py for 48h.)")

        try:
            bars = session.closed_h1_bars(260)
            line(OK, "H1 history", f"{len(bars)} closed bars, warm-up needs {WARMUP}")
            sig = evaluate(bars, len(bars) - 1)
            line(OK, "rule evaluates", f"{sig.action} — {sig.reason}")
        except Exception as e:
            line(BAD, "H1 history", str(e))

        ours = session.our_positions()
        foreign = session.foreign_positions()
        line(OK if not ours else WARN, "our open positions",
             f"{len(ours)}" + (f" — #{ours[0].ticket}" if ours else ""))
        line(OK, "other positions here",
             f"{len(foreign)} (reported, never touched): {', '.join(foreign)}"
             if foreign else "none")

        gate = RiskGate(
            symbol=symbol,
            risk_frac=float(os.environ.get("XPT_RISK_FRAC", "0.02")),
            max_daily_loss=float(os.environ.get("XPT_MAX_DAILY_LOSS", "4000")),
            max_position_loss=float(os.environ.get("XPT_MAX_POSITION_LOSS", "3000")),
        )
        try:
            gate.validate_against_equity(equity)
            line(OK, "risk settings",
                 f"{gate.risk_frac:.2%} = {equity * gate.risk_frac:,.0f} a trade; "
                 f"position cap {gate.max_position_loss:,.0f}, "
                 f"daily cap {gate.max_daily_loss:,.0f}")
        except ValueError as e:
            line(BAD, "risk settings", str(e))

        stop_file = os.path.join(os.path.dirname(HERE), "journal", "STOP")
        line(WARN if os.path.exists(stop_file) else OK, "kill switch",
             "journal/STOP EXISTS — the bot will halt"
             if os.path.exists(stop_file) else "clear")
    finally:
        session.close()

    print()
    if failures:
        print(f"NOT READY — {len(failures)} blocking item(s): {', '.join(failures)}")
        return 1
    print("Ready. Next step is the recorder, then DRY-RUN. Not --live:")
    print("    python src/recorder.py --backfill      # 48 hours, trades nothing")
    print("    python src/xpt_dip_bot.py              # DRY-RUN")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
