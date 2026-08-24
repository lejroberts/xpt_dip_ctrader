#!/usr/bin/env python3
"""
XPT DIP daemon dashboard — shows broker account details and trade metrics.
Reads from /opt/xpt_dip/journal/recorder.log and generates live_dashboard.html.
"""
from __future__ import annotations
import datetime as dt
import html
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
J = os.environ.get("XPT_JOURNAL_DIR") or os.path.join(HERE, "journal")
OUT = os.path.join(J, "live_dashboard.html")


def read(path, default=""):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return default


def broker_info_from_log(log_text):
    """Extract latest broker name, account, login, balance, and status time from log."""
    for line in reversed(log_text.splitlines()):
        m = re.search(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\+00:00.*account (\d+) login (\d+) \((\S+)\).*balance=([\d,]+\.\d+)", line)
        if m:
            return {
                'time': m.group(1),
                'account': m.group(2),
                'login': m.group(3),
                'broker': m.group(4),
                'balance': m.group(5),
            }
    return {'time': '?', 'account': '?', 'login': '?', 'broker': '?', 'balance': '?'}


def daemon_status_from_log(log_text):
    """Extract latest daemon status and mode."""
    for line in reversed(log_text.splitlines()):
        if 'application authorised' in line:
            return 'LIVE', 'Authorised', '#27ae60'
        if 'socket up:' in line:
            return 'READY', 'Socket Ready', '#f39c12'
        if 'auth' in line.lower() and 'failed' in line.lower():
            return 'AUTH FAIL', 'Authentication Error', '#ff6b6b'
    return 'UNKNOWN', 'No status', '#8b949e'


def main():
    os.makedirs(J, exist_ok=True)
    log_text = read(os.path.join(J, "recorder.log"))
    broker_info = broker_info_from_log(log_text)
    status, status_note, status_color = daemon_status_from_log(log_text)
    
    # Get last 40 lines for tail
    tail = "\n".join(log_text.splitlines()[-40:])
    
    def card(label, value, sub="", colour="#e0e0e0"):
        return (f"<div class=card><div class=lbl>{html.escape(label)}</div>"
                f"<div class=val style='color:{colour}'>{html.escape(str(value))}</div>"
                f"<div class=sub>{html.escape(sub)}</div></div>")
    
    cards = "".join([
        card("daemon", status, status_note, status_color),
        card("broker", broker_info['broker'].upper(), f"acct: {broker_info['login']}", "#27ae60"),
        card("balance", f"${broker_info['balance']}", f"status: {broker_info['time']}", "#2196F3"),
        card("account", broker_info['account'], "cTrader account ID", "#e0e0e0"),
    ])
    
    doc = f"""<!doctype html><html><head><meta charset=utf-8>
<meta http-equiv=refresh content=60><title>XPT DIP — daemon status</title><style>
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
<h2>XPT DIP — Platinum dip strategy daemon</h2>
<div class=meta>rendered {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M:%S} UTC · auto-refresh 60s ·
journal: {html.escape(J)}</div>
{cards}
<h3>Log tail</h3><pre>{html.escape(tail)}</pre>
</body></html>"""
    
    with open(OUT, "w") as f:
        f.write(doc)
    print(f"wrote {OUT}  ({status})")


if __name__ == "__main__":
    main()
