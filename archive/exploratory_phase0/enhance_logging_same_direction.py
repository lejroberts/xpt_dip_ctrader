#!/usr/bin/env python3
"""
Enhanced real-time logging for pairs bot - logs each trade with symbol-level detail
Now using SPREAD TRADE P&L calculation (opposite leg directions)
"""

import csv
import json
import os
import math
from datetime import datetime

J = '/opt/pairs-bot/journal'

def calculate_pnl_spread(symbol_a, price_a_entry, price_a_exit, symbol_b, price_b_entry, price_b_exit, side, notional=1500):
    """
    Calculate P&L for spread trades (opposite directions).
    Leg A: direction matches side
    Leg B: opposite direction
    
    Formula: d = (log(B_exit) - log(B_entry)) - (log(A_exit) - log(A_entry))
    gross_bps = (-d if short_spread else d) * 10000
    """
    
    a_log_return = math.log(price_a_exit) - math.log(price_a_entry)
    b_log_return = math.log(price_b_exit) - math.log(price_b_entry)
    d = b_log_return - a_log_return
    d_bps = d * 10000
    
    if side.lower().startswith("short"):
        gross_bps = -d_bps
    else:
        gross_bps = d_bps
    
    pnl_usd = gross_bps * (notional / 10000)
    
    pnl_a_bps = a_log_return * 10000 if not side.lower().startswith("short") else -a_log_return * 10000
    pnl_b_bps = -b_log_return * 10000 if not side.lower().startswith("short") else b_log_return * 10000
    
    pnl_a_usd = pnl_a_bps * (notional / 10000)
    pnl_b_usd = pnl_b_bps * (notional / 10000)
    
    return {
        'gross_bps': round(gross_bps, 2),
        'pnl_usd': round(pnl_usd, 2),
        'pnl_a_bps': round(pnl_a_bps, 2),
        'pnl_a_usd': round(pnl_a_usd, 2),
        'pnl_b_bps': round(pnl_b_bps, 2),
        'pnl_b_usd': round(pnl_b_usd, 2),
    }

def load_forward_trades():
    """Load trades from forward_trades.csv"""
    path = os.path.join(J, 'forward_trades.csv')
    if not os.path.exists(path):
        return []
    
    trades = []
    try:
        with open(path) as f:
            reader = csv.DictReader(f)
            for row in reader:
                trades.append(row)
    except Exception as e:
        print(f"Error reading forward_trades.csv: {e}")
    
    return trades

def generate_enhanced_log():
    """Read forward_trades.csv and generate enhanced log with correct P&L"""
    trades = load_forward_trades()
    
    if not trades:
        print("No trades found")
        return
    
    output_path = os.path.join(J, 'enhanced_trades_detail.csv')
    
    with open(output_path, 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=[
            'closed_utc', 'pair', 'symbol_a', 'symbol_b', 'side',
            'z_in', 'z_out', 'entry_a', 'entry_b', 'exit_a', 'exit_b',
            'pnl_a_bps', 'pnl_b_bps', 'pnl_a_usd', 'pnl_b_usd', 'total_pnl_usd',
            'bars_held', 'reason'
        ])
        writer.writeheader()
        
        for trade in trades:
            pair = trade['pair']
            a, b = pair.split('/')
            
            try:
                pnl = calculate_pnl_spread(
                    a, float(trade['entry_price_a']), float(trade['exit_price_a']),
                    b, float(trade['entry_price_b']), float(trade['exit_price_b']),
                    trade.get('side', 'long_spread')
                )
                
                writer.writerow({
                    'closed_utc': trade['closed_utc'],
                    'pair': pair,
                    'symbol_a': a,
                    'symbol_b': b,
                    'side': trade.get('side', 'long_spread'),
                    'z_in': trade.get('z_in', ''),
                    'z_out': trade.get('z_out', ''),
                    'entry_a': trade['entry_price_a'],
                    'entry_b': trade['entry_price_b'],
                    'exit_a': trade['exit_price_a'],
                    'exit_b': trade['exit_price_b'],
                    'pnl_a_bps': pnl['pnl_a_bps'],
                    'pnl_b_bps': pnl['pnl_b_bps'],
                    'pnl_a_usd': pnl['pnl_a_usd'],
                    'pnl_b_usd': pnl['pnl_b_usd'],
                    'total_pnl_usd': pnl['pnl_usd'],
                    'bars_held': trade.get('bars_held', ''),
                    'reason': trade.get('reason', ''),
                })
            except Exception as e:
                print(f"Error processing trade {trade.get('closed_utc')}: {e}")
    
    print(f"✓ Enhanced log generated: {output_path}")

if __name__ == '__main__':
    generate_enhanced_log()

