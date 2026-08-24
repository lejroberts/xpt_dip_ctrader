#!/usr/bin/env python3
"""
XPT DIP dashboard generator - reads log and shows Phase 1 status.
"""
import datetime as dt
import html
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
    """Extract latest daemon status from recorder log."""
    if not log_text:
        return 'UNKNOWN', 'No log data', '#8b949e'
    
    for line in reversed(log_text.splitlines()):
        if 'application authorised' in line:
            return 'LIVE', 'Recorder running', '#27ae60'
        if 'socket up:' in line:
            return 'READY', 'Socket connected', '#f39c12'
        if 'auth' in line.lower() and 'failed' in line.lower():
            return 'AUTH FAIL', 'Authentication error', '#ff6b6b'
    
    return 'UNKNOWN', 'Awaiting data', '#8b949e'


def phase1_status_from_log(log_text):
    """Extract Phase 1 recorder status."""
    if not log_text:
        return {'status': 'NOT STARTED', 'bars': '0', 'spread': '—', 'color': '#8b949e'}
    
    lines = log_text.splitlines()
    bar_count = len([l for l in lines if 'bar:' in l.lower()])
    
    latest_spread = '—'
    for line in reversed(lines):
        if 'spread' in line.lower() and 'bp' in line.lower():
            m = re.search(r'(\d+\.?\d*)\s*bp', line)
            if m:
                latest_spread = m.group(1) + ' bp'
            break
    
    if bar_count == 0:
        return {'status': 'INITIALIZING', 'bars': '0', 'spread': 'Measuring...', 'color': '#f39c12'}
    
    status = 'ACCUMULATING' if bar_count > 0 else 'STARTING'
    color = '#27ae60' if bar_count > 100 else '#f39c12'
    
    return {'status': status, 'bars': str(bar_count), 'spread': latest_spread, 'color': color}


def main():
    os.makedirs(J, exist_ok=True)
    log_text = read(os.path.join(J, "recorder.log"))
    broker_info = broker_info_from_log(log_text)
    status, status_note, status_color = daemon_status_from_log(log_text)
    phase1 = phase1_status_from_log(log_text)
    
    tail = "\n".join(log_text.splitlines()[-40:]) if log_text else "(no log data)"
    
    def card(label, value, sub="", colour="#e0e0e0"):
        return ('<div class=card><div class=lbl>' + html.escape(label) + '</div>'
                '<div class=val style=\'color:' + colour + '\'>' + html.escape(str(value)) + '</div>'
                '<div class=sub>' + html.escape(sub) + '</div></div>')
    
    cards = ''.join([
        card("daemon", status, status_note, status_color),
        card("broker", broker_info['broker'].upper(), "acct: " + broker_info['login'], "#27ae60"),
        card("balance", "$" + broker_info['balance'], "status: " + broker_info['time'], "#2196F3"),
        card("account", broker_info['account'], "cTrader account ID", "#e0e0e0"),
        card("phase 1", phase1['status'], phase1['bars'] + " bars · " + phase1['spread'], phase1['color']),
    ])
    
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
    
    doc = '<!doctype html><html><head><meta charset=utf-8>\n' + \
'<meta http-equiv=refresh content=60><title>XPT DIP — daemon status</title><style>\n' + \
'* { box-sizing: border-box; }\n' + \
'body { \n' + \
'  font-family: system-ui, -apple-system, sans-serif;\n' + \
'  margin: 24px;\n' + \
'  background: #0d1117;\n' + \
'  color: #c9d1d9;\n' + \
'}\n' + \
'h2 { margin: 0 0 4px; color: #f0f6fc; }\n' + \
'h3 { color: #f0f6fc; margin-top: 28px; }\n' + \
'.meta { color: #8b949e; font-size: 13px; margin-bottom: 18px; }\n' + \
'.card { \n' + \
'  display: inline-block;\n' + \
'  background: #161b22;\n' + \
'  border: 1px solid #30363d;\n' + \
'  border-radius: 10px;\n' + \
'  padding: 14px 18px;\n' + \
'  margin: 0 10px 10px 0;\n' + \
'  min-width: 150px;\n' + \
'  vertical-align: top;\n' + \
'}\n' + \
'.lbl { font-size: 11px; text-transform: uppercase; letter-spacing: .08em; color: #8b949e; }\n' + \
'.val { font-size: 26px; font-weight: 700; margin: 4px 0; }\n' + \
'.sub { font-size: 12px; color: #6e7681; }\n' + \
'pre {\n' + \
'  background: #0d1117;\n' + \
'  color: #8b949e;\n' + \
'  padding: 14px;\n' + \
'  border-radius: 8px;\n' + \
'  overflow-x: auto;\n' + \
'  font-size: 12px;\n' + \
'  border: 1px solid #30363d;\n' + \
'}\n' + \
'</style></head><body>\n' + \
'<h2>XPT DIP — Platinum dip strategy daemon</h2>\n' + \
'<div class=meta>rendered ' + now + ' UTC · auto-refresh 60s ·\n' + \
'journal: ' + J + '</div>\n' + \
cards + \
'\n<h3>Log tail</h3><pre>' + html.escape(tail) + '</pre>\n' + \
'</body></html>'
    
    with open(OUT, "w") as f:
        f.write(doc)
    
    print("wrote " + OUT + "  (" + status + ")")


if __name__ == "__main__":
    main()
