#!/usr/bin/env python3
"""
pairs_live_dashboard.py — operational status page for the running bot.

Reads only what the bot actually writes (journal/heartbeat.txt, journal/state.json,
journal/forward_trades.csv, journal/auto_trader.log) and renders journal/live_dashboard.html.
All paths are relative to this file, so it works wherever the package is installed.

  python3 pairs_live_dashboard.py          # render once
Serve it with:  python3 -m http.server 8080 --directory journal
"""
from __future__ import annotations
import csv
import datetime as dt
import html
import json
from collections import defaultdict
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
J = os.environ.get("PAIRS_JOURNAL_DIR") or os.path.join(HERE, "journal")
OUT = os.path.join(J, "live_dashboard.html")
STALE_WARN, STALE_DEAD = 420, 900          # seconds since last heartbeat


def read(path, default=""):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return default


def heartbeat_status():
    raw = read(os.path.join(J, "heartbeat.txt")).strip()
    if not raw:
        return "NEVER", None, "no heartbeat file yet", "#7f8c8d"
    stamp = raw.split()[0]
    note = raw[len(stamp):].strip()
    try:
        t = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return "UNKNOWN", None, raw, "#7f8c8d"
    age = (dt.datetime.now(dt.timezone.utc) - t).total_seconds()
    if age < STALE_WARN:
        return "LIVE", age, note, "#27ae60"
    if age < STALE_DEAD:
        return "STALE", age, note, "#e67e22"
    return "DEAD", age, note, "#c0392b"


def recent_z(log_text, limit=12):
    rows = []
    for line in reversed(log_text.splitlines()):
        m = re.search(r"^(\S+)\s+(\S+/\S+) z=([-+][\d.]+) state=(\w+) held=(\d+)b", line)
        if m:
            rows.append(dict(time=m.group(1), pair=m.group(2), z=float(m.group(3)),
                             state=m.group(4), held=m.group(5)))
        if len(rows) >= limit:
            break
    return rows


def latest_z_per_pair(log_text):
    """Extract latest z-score for each pair."""
    pairs = {}
    for line in reversed(log_text.splitlines()):
        m = re.search(r"^(\S+)\s+(\S+/\S+) z=([-+][\d.]+) state=(\w+) held=(\d+)b", line)
        if m:
            pair = m.group(2)
            if pair not in pairs:
                pairs[pair] = {
                    "z": float(m.group(3)),
                    "state": m.group(4),
                    "held": m.group(5),
                    "time": m.group(1)
                }
    return pairs


def trades():
    p = os.path.join(J, "forward_trades.csv")
    if not os.path.exists(p):
        return []
    with open(p) as f:
        return list(csv.DictReader(f))


def mode_from_log(log_text):
    for line in reversed(log_text.splitlines()):
        m = re.search(r"host=(\w+) mode=([A-Z\- ]+) account=(\d+)", line)
        if m:
            return m.group(1), m.group(2).strip(), m.group(3)
    return "?", "?", "?"


def z_color(z):
    """Return color for z-score."""
    abs_z = abs(z)
    if abs_z >= 2:
        return "#ff6b6b"  # red for |z| >= 2
    elif abs_z >= 1:
        return "#ffa94d"  # orange for |z| >= 1
    else:
        return "#51cf66"  # green for |z| < 1


def main():
    os.makedirs(J, exist_ok=True)
    log_text = read(os.path.join(J, "auto_trader.log"))
    status, age, note, colour = heartbeat_status()
    host, mode, account = mode_from_log(log_text)
    try:
        state = json.loads(read(os.path.join(J, "state.json"), "{}") or "{}")
    except ValueError:
        state = {}
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    realised = float(state.get("realised", {}).get(today, 0.0))
    open_trades = state.get("open_trades", {})
    tr = trades()
    
    # Use state.json realised for today's P&L (most reliable source)
    today_realised = float(state.get("realised", {}).get(today, 0.0))
    
    # Parse fills to calculate win rate for today only
    all_fills_today = []
    for line in log_text.splitlines():
        m = re.search(r"^(\S+)\s+fill: closed positionId=\d+.*realised=([-+][\d.]+)", line)
        if m:
            ts_str = m.group(1)
            if ts_str.startswith(today):  # Filter by today
                fill_realised = float(m.group(2))
                all_fills_today.append((ts_str, fill_realised))
    
    # Pair up fills for today's trade P&L
    trade_pnl_values = []
    for i in range(0, len(all_fills_today)-1, 2):
        if i+1 < len(all_fills_today):
            _, r1 = all_fills_today[i]
            _, r2 = all_fills_today[i+1]
            trade_pnl_values.append(r1 + r2)
    
    # Calculate stats from today's actual P&L
    win = (sum(1 for p in trade_pnl_values if p > 0) / len(trade_pnl_values) * 100) if trade_pnl_values else 0.0
    avg = (sum(trade_pnl_values) / len(trade_pnl_values)) if trade_pnl_values else 0.0
    
    # Fallback for nets bps display (not used for win% anymore)
    nets = [float(t["net_bps"]) for t in tr if t.get("net_bps") not in (None, "", "nan")]
    killed = os.path.exists(os.path.join(J, "STOP"))
    
    # Get latest z-scores per pair
    pairs_z = latest_z_per_pair(log_text)

    def card(label, value, sub="", colour="#e0e0e0"):
        return (f"<div class=card><div class=lbl>{html.escape(label)}</div>"
                f"<div class=val style='color:{colour}'>{html.escape(str(value))}</div>"
                f"<div class=sub>{html.escape(sub)}</div></div>")

    cards = "".join([
        card("bot", status, f"{int(age)}s since heartbeat" if age is not None else note, colour),
        card("mode", mode, f"host={host} account={account}",
             "#ff6b6b" if host == "live" else "#e0e0e0"),
        card("open pairs", len(open_trades), ", ".join(open_trades) or "flat"),
        card("realised today", f"${realised:,.2f}", "strategy positions only",
             "#ff6b6b" if realised < 0 else "#51cf66"),
        card("closed trades", len(tr), f"win {win:.0f}% · avg ${avg:+.2f}"),
        card("kill switch", "ENGAGED" if killed else "clear",
             "journal/STOP present" if killed else "", "#ff6b6b" if killed else "#51cf66"),
    ])
    
    # Current Z-scores card
    z_cards = ""
    for pair in sorted(pairs_z.keys()):
        z_info = pairs_z[pair]
        z_val = z_info["z"]
        state_val = z_info["state"]
        color = z_color(z_val)
        z_cards += card(pair, f"{z_val:+.2f}", f"{state_val}", color)

    # Build individual fills table instead of Z-score history
    # Build symbol map based on prices in fill lines
    pos_id_to_symbol = {}
    for line in log_text.splitlines():
        m_fill = re.search(r'fill: closed positionId=(\d+).*@ ([\d.]+)', line)
        if m_fill:
            pos_id = m_fill.group(1)
            price = float(m_fill.group(2))
            # Map price to symbol (gold ~4300, silver ~64, platinum ~1730, palladium ~1300)
            if 4000 <= price <= 4500:
                symbol = 'XAUUSD'
            elif 50 <= price <= 80:
                symbol = 'XAGUSD'
            elif 1600 <= price <= 1800:
                symbol = 'XPTUSD'
            elif 1200 <= price <= 1400:
                symbol = 'XPDUSD'
            else:
                symbol = '?'
            pos_id_to_symbol[pos_id] = symbol
    
    all_fills = []
    for line in log_text.splitlines():
        m = re.search(r"^(\S+)\s+fill: closed positionId=(\d+).*realised=([-+][\d.]+)", line)
        if m:
            ts_str = m.group(1)
            pos_id = m.group(2)
            realised = float(m.group(3))
            symbol = pos_id_to_symbol.get(pos_id, '?')
            all_fills.append((ts_str, pos_id, realised, symbol))
    
    # Show individual fills in reverse (most recent first, last 24 fills = 12 trades)
    zrows_list = []
    for ts_str, pos_id, realised, symbol in reversed(all_fills[-24:]):
        color = "#51cf66" if realised > 0 else "#ff6b6b"
        zrows_list.append(f"<tr><td>{ts_str[:19]}</td><td>{symbol}</td><td>Pos {pos_id}</td><td style='color:{color}' align=right>${realised:+.2f}</td></tr>")
    zrows = "".join(zrows_list)
    
    # Parse fills from log to get actual broker P&L per trade
    all_fills = []
    for line in log_text.splitlines():
        m = re.search(r"^(\S+)\s+fill: closed positionId=\d+.*realised=([-+][\d.]+)", line)
        if m:
            ts_str = m.group(1)
            realised = float(m.group(2))
            all_fills.append((ts_str, realised))
    
    # Build trade P&L by pairing fills: every 2 consecutive fills = 1 trade
    # Extract the trade close timestamp by looking at the "closed ..." log line after the fills
    trade_pnl_by_close_time = {}
    for i in range(0, len(all_fills)-1, 2):
        ts1, r1 = all_fills[i]
        ts2, r2 = all_fills[i+1]
        # The trade closes ~3-4 seconds after the second fill
        # We'll match by finding the trade whose close_utc is after these fills
        pair_pnl = r1 + r2
        # Store by the first fill's time (baseline for matching)
        key = ts1[:10] + "_" + ts1[11:19]  # YYYY-MM-DD_HH:MM:SS
        trade_pnl_by_close_time[key] = pair_pnl
    
    # Also create a mapping by extracting from "closed pair:" lines
    closed_trades_by_time = {}
    for line in log_text.splitlines():
        # Match: "2026-08-12T22:30:19+00:00    closed silver/palladium: ..."
        m = re.search(r"^(\S+)\s+closed (\S+/\S+):", line)
        if m:
            ts_str = m.group(1)
            pair = m.group(2)
            key = ts_str[:10] + "_" + ts_str[11:19]
            closed_trades_by_time[key] = (ts_str, pair)
    
    trows = ""
    for t in reversed(tr[-25:]):
        # Find actual P&L from parsed fills
        trade_close_time_str = t.get("closed_utc", "")
        trade_pair = t.get("pair", "")
        pnl_usd = None
        
        # Try to match by looking at recent fills before this trade close time
        if trade_close_time_str:
            from datetime import datetime, timedelta
            try:
                trade_close_dt = datetime.fromisoformat(trade_close_time_str.replace("Z", "+00:00"))
                # Look for 2 fills that happened in the ~10 seconds before this trade close
                for i in range(0, len(all_fills)-1, 2):
                    ts1_str, r1 = all_fills[i]
                    ts2_str, r2 = all_fills[i+1]
                    ts1_dt = datetime.fromisoformat(ts1_str.replace("Z", "+00:00"))
                    ts2_dt = datetime.fromisoformat(ts2_str.replace("Z", "+00:00"))
                    # Check if these fills are within 10 seconds before the trade close
                    if ts2_dt < trade_close_dt <= ts2_dt + timedelta(seconds=10):
                        pnl_usd = r1 + r2
                        break
            except (ValueError, TypeError):
                pass
        
        # Format PnL display
        pnl_display = ""
        if pnl_usd is not None:
            color = "#51cf66" if pnl_usd > 0 else "#ff6b6b"
            pnl_display = f"<td style='color:{color}'>${pnl_usd:+.2f}</td>"
        else:
            pnl_display = "<td>-</td>"
        
        # Build row
        cells = [f"<td>{html.escape(str(t.get(k, '')))}</td>"
                 for k in ("closed_utc", "pair", "side", "z_in", "z_out", "gross_bps")]
        cells.append(pnl_display)
        cells.extend([f"<td>{html.escape(str(t.get(k, '')))}</td>"
                      for k in ("bars_held", "reason")])
        trows += "<tr>" + "".join(cells) + "</tr>"

    tail = "\n".join(log_text.splitlines()[-40:])

    doc = f"""<!doctype html><html><head><meta charset=utf-8>
<meta http-equiv=refresh content=60><title>Metal pairs — bot status</title><style>
* {{ box-sizing: border-box; }}
body {{ 
  font-family: system-ui, -apple-system, sans-serif;
  margin: 24px;
  background: #0d1117;
  color: #c9d1d9;
}}
h2 {{ margin: 0 0 4px; color: #f0f6fc; }}
h3 {{ color: #f0f6fc; margin-top: 28px; }}
.meta {{ color: #8b949e; font-size: 13px; margin-bottom: 18px; }}
.card {{ 
  display: inline-block;
  background: #161b22;
  border: 1px solid #30363d;
  border-radius: 10px;
  padding: 14px 18px;
  margin: 0 10px 10px 0;
  min-width: 150px;
  vertical-align: top;
}}
.lbl {{ font-size: 11px; text-transform: uppercase; letter-spacing: .08em; color: #8b949e; }}
.val {{ font-size: 26px; font-weight: 700; margin: 4px 0; }}
.sub {{ font-size: 12px; color: #6e7681; }}
table {{
  border-collapse: collapse;
  background: #161b22;
  margin: 8px 0 24px;
  font-size: 13px;
  width: 100%;
}}
th, td {{
  border: 1px solid #30363d;
  padding: 8px 10px;
  text-align: left;
  color: #c9d1d9;
}}
th {{
  background: #0d1117;
  font-weight: 600;
  color: #f0f6fc;
}}
tr:hover {{
  background: #1c2128;
}}
pre {{
  background: #0d1117;
  color: #8b949e;
  padding: 14px;
  border-radius: 8px;
  overflow-x: auto;
  font-size: 12px;
  border: 1px solid #30363d;
}}
</style></head><body>
<h2>Metal pairs — bot status</h2>
<div class=meta>rendered {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M:%S} UTC · auto-refresh 60s ·
journal: {html.escape(J)}</div>
{cards}
<h3>Live Z-Scores</h3>
{z_cards}
<h3>Individual Fills</h3>
<table><tr><th>time (UTC)</th><th>symbol</th><th>position</th><th>realised ($)</th></tr>
{zrows or '<tr><td colspan=3>no fills logged yet</td></tr>'}</table>
<h3>Closed trades</h3>
<table><tr><th>closed</th><th>pair</th><th>side</th><th>z in</th><th>z out</th><th>gross bps</th>
<th>$ realised</th><th>bars</th><th>reason</th></tr>
{trows or '<tr><td colspan=9>no closed trades yet</td></tr>'}</table>
<h3>Log tail</h3><pre>{html.escape(tail)}</pre>
</body></html>"""
    with open(OUT, "w") as f:
        f.write(doc)
    print(f"wrote {OUT}  ({status}, {len(tr)} closed trades)")


if __name__ == "__main__":
    main()
