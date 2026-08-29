#!/usr/bin/env python3
"""Extract all trade data from CSV to JSON"""

import csv
import json

# Read CSV
with open("/opt/pairs-bot/journal/forward_trades.csv") as f:
    reader = csv.DictReader(f)
    trades = list(reader)

# Convert to clean JSON format
trade_data = []
for trade in trades:
    try:
        net_bps = float(trade['net_bps']) if trade['net_bps'] else 0
        pnl_provided = trade['pnl_usd']
        
        if pnl_provided:
            pnl_usd = float(pnl_provided)
        else:
            pnl_usd = net_bps * 0.15
        
        trade_obj = {
            'closed_utc': trade['closed_utc'],
            'pair': trade['pair'],
            'side': trade['side'],
            'z_in': float(trade['z_in']) if trade['z_in'] else 0,
            'z_out': float(trade['z_out']) if trade['z_out'] else 0,
            'entryA': float(trade['entryA']) if trade['entryA'] else 0,
            'entryB': float(trade['entryB']) if trade['entryB'] else 0,
            'exitA': float(trade['exitA']) if trade['exitA'] else 0,
            'exitB': float(trade['exitB']) if trade['exitB'] else 0,
            'net_bps': net_bps,
            'pnl_usd': pnl_usd,
            'bars_held': int(trade['bars_held']) if trade['bars_held'] else 0,
            'reason': trade['reason'],
            'mode': trade['mode']
        }
        trade_data.append(trade_obj)
    except (ValueError, KeyError) as e:
        pass

# Output as JSON
print(json.dumps(trade_data, indent=2))
