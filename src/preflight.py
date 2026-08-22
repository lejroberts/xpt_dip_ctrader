#!/usr/bin/env python3
"""
preflight.py — run this before arming the bot, and after any config change.

It checks the things that have actually broken this deployment before: missing or wrong protobuf
usage, an unreachable endpoint, a config pointing at the wrong account, symbols the broker names
differently, and a per-leg notional that cannot be sized at the broker's volume step.

  python3 preflight.py            # full check, including a real connection to the broker
  python3 preflight.py --offline  # skip everything that needs the network

Exit status is 0 only if every check passes.
"""
from __future__ import annotations
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
OFFLINE = "--offline" in sys.argv
REQUIRED_KEYS = ["CT_CLIENT_ID", "CT_CLIENT_SECRET", "CT_ACCESS_TOKEN", "CT_REFRESH_TOKEN",
                 "CT_ACCOUNT_ID", "CT_HOST", "PAIRS_PER_LEG_NOTIONAL"]

results = []


def check(name, ok, detail="", fatal=True, hint=""):
    """detail is always shown; hint only appears when the check fails."""
    shown = detail if ok else (hint or detail)
    results.append((name, ok, shown, fatal))
    mark = "PASS" if ok else ("FAIL" if fatal else "WARN")
    print(f"[{mark}] {name}" + (f" — {shown}" if shown else ""))
    return ok


def read_config():
    p = os.path.join(HERE, "config.env")
    cfg = {}
    if os.path.exists(p):
        for ln in open(p):
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                cfg[k.strip()] = v.split(" #", 1)[0].strip()
    return p, cfg


def main():
    print("=" * 70)
    print("pairs bot preflight" + ("  (offline mode)" if OFFLINE else ""))
    print("=" * 70)

    check("python >= 3.10", sys.version_info >= (3, 10), sys.version.split()[0])

    try:
        import google.protobuf
        import ctrader_open_api          # noqa: F401
        import numpy, pandas             # noqa: F401
        import twisted                   # noqa: F401
        pb = google.protobuf.__version__
        check("dependencies importable", True, f"protobuf {pb}, twisted {twisted.__version__}")
        check("protobuf is 3.x", pb.startswith("3."), pb,
              hint=f"got {pb}; ctrader-open-api 0.9.2 needs protobuf<4 — pip install 'protobuf<4'")
    except ImportError as e:
        check("dependencies importable", False, str(e))
        return finish()

    # the exact protobuf usages that were previously wrong
    try:
        import ctrader_api as API
        API.trendbars_req(1, 41, 70, int(time.time() * 1000))
        API.symbol_by_id_req(1, [41, 42])
        API.market_order_req(1, 41, True, 100, "PAIRSZ-TEST")
        check("protobuf message construction", True, "trendbars/symbol-detail/order all build cleanly")
    except Exception as e:                                        # noqa: BLE001
        check("protobuf message construction", False, repr(e))

    path, cfg = read_config()
    check("config.env exists", os.path.exists(path), path)
    missing = [k for k in REQUIRED_KEYS if not cfg.get(k)]
    check("config.env complete", not missing, "missing: " + ", ".join(missing) if missing else "")
    if os.path.exists(path):
        mode = oct(os.stat(path).st_mode & 0o777)
        check("config.env not world-readable", (os.stat(path).st_mode & 0o077) == 0,
              f"mode {mode}", fatal=False, hint=f"mode {mode} — run: chmod 600 config.env")

    # risk settings must be coherent with each other, not just present
    per_leg = float(cfg.get("PAIRS_PER_LEG_NOTIONAL") or 0)
    pct = float(cfg.get("PAIRS_MAX_DAILY_LOSS_PCT") or 6.0)
    explicit = (cfg.get("PAIRS_MAX_DAILY_LOSS") or "").strip()
    derived = per_leg * pct / 100.0
    stop = float(explicit) if explicit else derived
    ratio = stop / derived if derived else 0
    check("daily-loss stop scaled to the notional", 0.5 <= ratio <= 2.0 if derived else False,
          f"${stop:,.0f} on ${per_leg:,.0f} per leg" + (" (explicit)" if explicit else f" ({pct:.0f}%)"),
          fatal=False,
          hint=f"${stop:,.0f} vs ~${derived:,.0f} implied by ${per_leg:,.0f} per leg — one bad trade "
               f"has historically reached ${2.31 * per_leg / 100:,.0f}, so this stop may trip most sessions")

    host = cfg.get("CT_HOST", "demo").lower()
    check("CT_HOST is demo or live", host in ("demo", "live"), host)
    if host == "live":
        print("      NOTE: CT_HOST=live — this configuration trades a funded account.")

    j = os.path.join(HERE, "journal")
    try:
        os.makedirs(j, exist_ok=True)
        probe = os.path.join(j, ".writetest")
        open(probe, "w").write("x")
        os.unlink(probe)
        check("journal directory writable", True, j)
    except OSError as e:
        check("journal directory writable", False, str(e))

    check("kill switch not engaged", not os.path.exists(os.path.join(j, "STOP")),
          hint="journal/STOP exists — remove it before starting")

    check("system clock is UTC-sane", time.gmtime().tm_year >= 2024,
          time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()), fatal=False)

    # offline strategy sanity: the engine still reproduces the gate
    try:
        out = subprocess.run([sys.executable, "tests/test_offline.py"], cwd=HERE,
                             capture_output=True, text=True, timeout=300)
        ok = out.returncode == 0
        tail = (out.stderr or out.stdout).strip().splitlines()[-1] if (out.stderr or out.stdout) else ""
        check("offline test suite", ok, tail)
    except Exception as e:                                        # noqa: BLE001
        check("offline test suite", False, repr(e))

    # trade direction verification: prove the bot trades the right way for each pair
    try:
        out = subprocess.run([sys.executable, "tests/direction_check.py"], cwd=HERE,
                             capture_output=True, text=True, timeout=300)
        check("trade direction (every pair fades the right way)", out.returncode == 0,
              hint=(out.stdout or "").strip().splitlines()[-1] if out.stdout else "")
    except Exception as e:                                        # noqa: BLE001
        check("trade direction (every pair fades the right way)", False, repr(e))

    if OFFLINE:
        return finish()

    endpoint = "live.ctraderapi.com" if host == "live" else "demo.ctraderapi.com"
    try:
        s = socket.create_connection((endpoint, 5035), timeout=10)
        s.close()
        check(f"TCP reach {endpoint}:5035", True)
    except OSError as e:
        check(f"TCP reach {endpoint}:5035", False, str(e))
        return finish()

    print("\n--- connecting to the broker (dry run, no orders) ---")
    try:
        out = subprocess.run([sys.executable, "pairs_ctrader.py", "--size-check"], cwd=HERE,
                             capture_output=True, text=True, timeout=120)
        text = out.stdout + out.stderr
        print("\n".join("      " + l for l in text.strip().splitlines()[-25:]))
        check("broker auth + account identity", "confirmed" in text and "authorised" in text)
        check("symbols mapped", "symbols mapped" in text and "None" not in text.split("symbols mapped")[-1][:120])
        check("leg sizing within tolerance", "WOULD SKIP" not in text,
              hint="a leg cannot be sized within tolerance — adjust PAIRS_PER_LEG_NOTIONAL")
        check("margin quoted by the broker", "margin required by the broker" in text,
              hint="expected-margin query did not return — check the log above")
        check("margin within limit", "MARGIN LIMIT EXCEEDED" not in text,
              hint="broker-quoted margin exceeds PAIRS_MAX_MARGIN_PCT of the balance")
    except subprocess.TimeoutExpired:
        check("broker connection", False, "timed out after 120s")

    return finish()


def finish():
    fails = [r for r in results if not r[1] and r[3]]
    warns = [r for r in results if not r[1] and not r[3]]
    print("\n" + "=" * 70)
    if fails:
        print(f"PREFLIGHT FAILED — {len(fails)} blocking issue(s):")
        for n, _, d, _ in fails:
            print(f"  - {n}: {d}")
        print("Do NOT arm the bot until these are fixed.")
        return 1
    print(f"PREFLIGHT PASSED ({len(results) - len(warns)}/{len(results)} checks, {len(warns)} warning(s))")
    print("Next: python3 pairs_ctrader.py           # watch a few dry-run cycles")
    print("      python3 pairs_ctrader.py --live    # arm, or start the systemd service")
    return 0


if __name__ == "__main__":
    sys.exit(main())
