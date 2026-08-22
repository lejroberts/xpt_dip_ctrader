#!/usr/bin/env python3
"""
Generate pairs trading dashboard with real-time indicators and per-leg P&L tracking.
"""

import csv
import json
import os
import re
from datetime import datetime

J = '/opt/pairs-bot/journal'

def get_latest_realtime_data():
    """Extract latest Z-score and prices from auto_trader.log"""
    try:
        with open(os.path.join(J, 'auto_trader.log')) as f:
            lines = f.readlines()
            for line in reversed(lines):
                if 'gold/platinum' in line:
                    match = re.search(r'z=([+-]?\d+\.\d+).*XAUUSD=(\d+\.\d+).*XPTUSD=(\d+\.\d+)', line)
                    if match:
                        return {
                            'timestamp': line[:19],
                            'z_score': float(match.group(1)),
                            'gold_price': float(match.group(2)),
                            'platinum_price': float(match.group(3)),
                        }
    except:
        pass
    return None

def load_trades():
    """Load all gold/platinum trades from either CSV format.
    Prioritizes forward_trades.csv (broker P&L) over enhanced_trades_detail.csv (price-calculated).
    Handles both column name formats (camelCase and snake_case).
    """
    trades = []
    
    # Priority 1: Try forward_trades.csv (new format with broker P&L: gross - commission - swap)
    try:
        with open(os.path.join(J, "forward_trades.csv")) as f:
            reader = csv.DictReader(f)
            for row in reader:
                if row.get("pair", "") == "gold/platinum":
                    try:
                        # Handle BOTH column formats (camelCase from old format, snake_case from new format)
                        entry_a = float(row.get("entry_price_a") or row.get("entryA") or row.get("entry_a") or 0)
                        entry_b = float(row.get("entry_price_b") or row.get("entryB") or row.get("entry_b") or 0)
                        exit_a = float(row.get("exit_price_a") or row.get("exitA") or row.get("exit_a") or 0)
                        exit_b = float(row.get("exit_price_b") or row.get("exitB") or row.get("exit_b") or 0)
                        
                        # Check if it has broker P&L fields (new 32-col format)
                        if "realised_a_gross_usd" in row:
                            realised_a_gross = float(row.get("realised_a_gross_usd", 0) or 0)
                            realised_b_gross = float(row.get("realised_b_gross_usd", 0) or 0)
                            realised_a_commission = float(row.get("realised_a_commission_usd", 0) or 0)
                            realised_b_commission = float(row.get("realised_b_commission_usd", 0) or 0)
                            realised_a_swap = float(row.get("realised_a_swap_usd", 0) or 0)
                            realised_b_swap = float(row.get("realised_b_swap_usd", 0) or 0)
                            pnl_a = realised_a_gross + realised_a_commission + realised_a_swap
                            pnl_b = realised_b_gross + realised_b_commission + realised_b_swap
                        else:
                            # Old 14-col format - just use the total pnl_usd or calculate from bps if available
                            pnl_a = float(row.get("pnl_a_usd", 0) or 0)
                            pnl_b = float(row.get("pnl_b_usd", 0) or 0)
                        
                        row["pnl_a_usd"] = pnl_a
                        row["pnl_b_usd"] = pnl_b
                        row["total_pnl_usd"] = pnl_a + pnl_b
                        row["entry_a"] = entry_a
                        row["entry_b"] = entry_b
                        row["exit_a"] = exit_a
                        row["exit_b"] = exit_b
                        row["exit_reason"] = row.get("exit_reason") or row.get("reason", "unknown")
                        row["side"] = row.get("side", "unknown")
                        row["closed_utc"] = row.get("closed_utc", "")
                        trades.append(row)
                    except (ValueError, TypeError, KeyError):
                        continue
        if trades:
            return trades
    except FileNotFoundError:
        pass
    except Exception:
        pass
    
    # Priority 2: Fall back to enhanced_trades_detail.csv (price-calculated, no commission/swap)
    try:
        with open(os.path.join(J, "enhanced_trades_detail.csv")) as f:
            reader = csv.DictReader(f)
            for row in reader:
                if row.get("pair", "") == "gold/platinum":
                    try:
                        row["pnl_a_usd"] = float(row.get("pnl_a_usd", 0) or 0)
                        row["pnl_b_usd"] = float(row.get("pnl_b_usd", 0) or 0)
                        row["total_pnl_usd"] = float(row.get("total_pnl_usd", 0) or 0)
                        row["exit_reason"] = row.get("reason", "unknown")
                        row["side"] = row.get("side", "unknown")
                        row["closed_utc"] = row.get("closed_utc", "")
                        row["entry_a"] = float(row.get("entry_a", 0) or 0)
                        row["entry_b"] = float(row.get("entry_b", 0) or 0)
                        row["exit_a"] = float(row.get("exit_a", 0) or 0)
                        row["exit_b"] = float(row.get("exit_b", 0) or 0)
                        trades.append(row)
                    except (ValueError, TypeError, KeyError):
                        continue
        if trades:
            return trades
    except Exception:
        pass
    
    return trades

def generate_dashboard():
    realtime = get_latest_realtime_data()
    trades = load_trades()
    
    total_pnl = sum(t['total_pnl_usd'] for t in trades) if trades else 0
    wins = sum(1 for t in trades if t['total_pnl_usd'] > 0) if trades else 0
    
    html = f"""<!DOCTYPE html>
<html>
<head>
    <title>Pairs Bot Dashboard - Gold/Platinum</title>
    <script src="https://cdn.jsdelivr.net/npm/chart.js@3/dist/chart.min.js"></script>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{ font-family: 'Courier New', monospace; background: #0a0e27; color: #e0e0e0; padding: 20px; }}
        .container {{ max-width: 1400px; margin: 0 auto; }}
        .header {{ text-align: center; margin-bottom: 30px; }}
        .header h1 {{ font-size: 28px; color: #ffd700; margin-bottom: 5px; }}
        .header p {{ color: #888; font-size: 12px; }}
        
        .realtime-indicators {{
            display: grid;
            grid-template-columns: repeat(4, 1fr);
            gap: 15px;
            margin-bottom: 30px;
        }}
        
        .indicator {{
            background: linear-gradient(135deg, #1a1f3a 0%, #252d4a 100%);
            border: 1px solid #404857;
            border-radius: 8px;
            padding: 15px;
            text-align: center;
        }}
        
        .indicator-label {{
            font-size: 11px;
            color: #888;
            text-transform: uppercase;
            margin-bottom: 8px;
        }}
        
        .indicator-value {{
            font-size: 24px;
            font-weight: bold;
            color: #ffd700;
        }}
        
        .z-score {{
            font-size: 28px;
        }}
        
        .z-score.danger {{ color: #ff6b6b; }}
        .z-score.warning {{ color: #ffa500; }}
        .z-score.neutral {{ color: #888; }}
        
        .spread-ratio {{
            font-size: 20px;
            color: #87ceeb;
        }}
        
        .metrics {{
            display: grid;
            grid-template-columns: repeat(4, 1fr);
            gap: 15px;
            margin-bottom: 30px;
        }}
        
        .metric {{
            background: #1a1f3a;
            border: 1px solid #404857;
            border-radius: 8px;
            padding: 15px;
            text-align: center;
        }}
        
        .metric-value {{
            font-size: 28px;
            font-weight: bold;
            margin-bottom: 8px;
        }}
        
        .metric-value.positive {{ color: #2ecc71; }}
        .metric-value.negative {{ color: #e74c3c; }}
        .metric-value.neutral {{ color: #f39c12; }}
        
        .metric-label {{
            font-size: 11px;
            color: #888;
            text-transform: uppercase;
        }}
        
        .chart-container {{
            background: #1a1f3a;
            border: 1px solid #404857;
            border-radius: 8px;
            padding: 20px;
            margin-bottom: 30px;
        }}
        
        .chart-title {{
            font-size: 16px;
            color: #ffd700;
            font-weight: bold;
            margin-bottom: 15px;
        }}
        
        .trades-table {{
            background: #1a1f3a;
            border: 1px solid #404857;
            border-radius: 8px;
            overflow: hidden;
            margin-bottom: 20px;
        }}
        
        table {{
            width: 100%;
            border-collapse: collapse;
        }}
        
        th {{
            background: #0f1629;
            padding: 12px;
            text-align: left;
            border-bottom: 2px solid #404857;
            color: #ffd700;
            font-weight: bold;
            font-size: 12px;
        }}
        
        td {{
            padding: 12px;
            border-bottom: 1px solid #303545;
            font-size: 13px;
        }}
        
        tr:hover {{
            background: #252d4a;
        }}
        
        .win {{ color: #2ecc71; font-weight: bold; }}
        .loss {{ color: #e74c3c; font-weight: bold; }}
        .neutral {{ color: #f39c12; font-weight: bold; }}
        
        .updated {{
            text-align: center;
            color: #666;
            font-size: 11px;
            margin-top: 20px;
        }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>⚡ Gold/Platinum Pairs Bot</h1>
            <p>Real-time Trading Dashboard | Spread Trades Only</p>
        </div>
        
        <!-- Real-time Indicators -->
        <div class="realtime-indicators">
            <div class="indicator">
                <div class="indicator-label">Current Z-Score</div>
                <div class="indicator-value z-score {'danger' if realtime and abs(realtime['z_score']) >= 3 else 'warning' if realtime and abs(realtime['z_score']) >= 2 else 'neutral'}">
                    {f"{realtime['z_score']:.2f}" if realtime else "N/A"}
                </div>
                <div class="indicator-label" style="margin-top: 8px; font-size: 9px; color: #666;">σ deviations</div>
            </div>
            
            <div class="indicator">
                <div class="indicator-label">Gold Price</div>
                <div class="indicator-value">${f"{realtime['gold_price']:.2f}" if realtime else "N/A"}</div>
                <div class="indicator-label" style="margin-top: 8px; font-size: 9px; color: #666;">XAUUSD</div>
            </div>
            
            <div class="indicator">
                <div class="indicator-label">Platinum Price</div>
                <div class="indicator-value">${f"{realtime['platinum_price']:.2f}" if realtime else "N/A"}</div>
                <div class="indicator-label" style="margin-top: 8px; font-size: 9px; color: #666;">XPTUSD</div>
            </div>
            
            <div class="indicator">
                <div class="indicator-label">Pt/Au Ratio</div>
                <div class="indicator-value spread-ratio">
                    {f"{(realtime['platinum_price'] / realtime['gold_price'] * 1000):.2f}" if realtime else "N/A"}
                </div>
                <div class="indicator-label" style="margin-top: 8px; font-size: 9px; color: #666;">×1000</div>
            </div>
        </div>
        
        <!-- Session Metrics -->
        <div class="metrics">
            <div class="metric">
                <div class="metric-label">Total P&L</div>
                <div class="metric-value {'positive' if total_pnl >= 0 else 'negative'}">
                    ${total_pnl:+.2f}
                </div>
            </div>
            <div class="metric">
                <div class="metric-label">Win Rate</div>
                <div class="metric-value {'positive' if len(trades) > 0 and wins/len(trades) >= 0.5 else 'negative' if trades else 'neutral'}">
                    {f"{(wins/len(trades)*100):.1f}%" if trades else "N/A"}
                </div>
            </div>
            <div class="metric">
                <div class="metric-label">Trades Closed</div>
                <div class="metric-value neutral">{len(trades)}</div>
            </div>
            <div class="metric">
                <div class="metric-label">Avg Trade P&L</div>
                <div class="metric-value {'positive' if len(trades) > 0 and total_pnl/len(trades) >= 0 else 'negative' if len(trades) > 0 else 'neutral'}">
                    {f"${total_pnl/len(trades):+.2f}" if trades else "N/A"}
                </div>
            </div>
        </div>
        
        <!-- P&L Chart -->
        <div class="chart-container">
            <div class="chart-title">Cumulative P&L</div>
            <canvas id="pnlChart" height="50"></canvas>
        </div>
        
        <!-- Last 10 Trades -->
        <div class="trades-table">
            <div style="padding: 20px; border-bottom: 1px solid #404857;">
                <div class="chart-title">Last 10 Trades</div>
            </div>
            <table>
                <thead>
                    <tr>
                        <th>Time</th>
                        <th>Strategy</th>
                        <th colspan="4" style="text-align: center;">LEG A (Gold)</th>
                        <th colspan="4" style="text-align: center;">LEG B (Platinum)</th>
                        <th>Total P&L</th>
                        <th>Exit Reason</th>
                    </tr>
                    <tr>
                        <th></th>
                        <th></th>
                        <th>Dir</th>
                        <th>Entry</th>
                        <th>Exit</th>
                        <th>P&L</th>
                        <th>Dir</th>
                        <th>Entry</th>
                        <th>Exit</th>
                        <th>P&L</th>
                        <th></th>
                        <th></th>
                    </tr>
                </thead>
                <tbody>
"""
    
    # Add last 10 trades
    for trade in reversed(sorted(trades, key=lambda x: x['closed_utc'])[-10:]):
        # Leg directions from CSV buy_a/buy_b if available, else derive from side
        side = trade['side'].lower()
        if 'buy_a' in trade and trade.get('buy_a') is not None:
            # New format with explicit buy_a/buy_b
            leg_a_dir = 'BUY' if trade.get('buy_a') in [True, 'True', 'true', '1', 1] else 'SELL'
            leg_b_dir = 'BUY' if trade.get('buy_b') in [True, 'True', 'true', '1', 1] else 'SELL'
        else:
            # Old format - derive from side field
            if 'both_short' in side:
                leg_a_dir, leg_b_dir = 'SELL', 'SELL'
            elif 'both_long' in side:
                leg_a_dir, leg_b_dir = 'BUY', 'BUY'
            elif 'short' in side:
                leg_a_dir, leg_b_dir = 'SELL', 'BUY'
            else:  # long_spread
                leg_a_dir, leg_b_dir = 'BUY', 'SELL'
        
        # Per-leg P&L colors
        pnl_a = float(trade['pnl_a_usd'])
        pnl_b = float(trade['pnl_b_usd'])
        pnl_total = pnl_a + pnl_b
        
        pnl_a_class = 'win' if pnl_a > 0 else 'loss' if pnl_a < 0 else 'neutral'
        pnl_b_class = 'win' if pnl_b > 0 else 'loss' if pnl_b < 0 else 'neutral'
        pnl_total_class = 'win' if pnl_total > 0 else 'loss' if pnl_total < 0 else 'neutral'
        
        html += f"""
                    <tr>
                        <td>{trade['closed_utc'][:16]}</td>
                        <td>{trade['side'][:4].upper()}</td>
                        <td><strong>{leg_a_dir}</strong></td>
                        <td>${float(trade['entry_a']):.2f}</td>
                        <td>${float(trade['exit_a']):.2f}</td>
                        <td class="{pnl_a_class}">${pnl_a:+.2f}</td>
                        <td><strong>{leg_b_dir}</strong></td>
                        <td>${float(trade['entry_b']):.2f}</td>
                        <td>${float(trade['exit_b']):.2f}</td>
                        <td class="{pnl_b_class}">${pnl_b:+.2f}</td>
                        <td class="{pnl_total_class}">${pnl_total:+.2f}</td>
                        <td>{trade.get('exit_reason', 'unknown').replace('_', ' ').title()}</td>
                    </tr>
"""
    
    html += """
                </tbody>
            </table>
        </div>
        
        <div class="updated">
            <p>Dashboard updated: """ + datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S UTC') + """</p>
            <p>Data Source: forward_trades.csv (broker P&L: gross - commission - swap) | Fallback: enhanced_trades_detail.csv (price-calculated)</p>
        </div>
    </div>
    
    <script>
        const trades = """ + json.dumps([
            {
                'time': t['closed_utc'],
                'pnl': t['total_pnl_usd']
            }
            for t in trades
        ]) + """;
        
        // Calculate cumulative P&L
        let cumulative = 0;
        const cumulativePnL = trades.map(t => {
            cumulative += t.pnl;
            return cumulative;
        });
        
        const ctx = document.getElementById('pnlChart').getContext('2d');
        new Chart(ctx, {
            type: 'line',
            data: {
                labels: trades.map(t => t.time.substring(5, 16)),
                datasets: [{
                    label: 'Cumulative P&L ($)',
                    data: cumulativePnL,
                    borderColor: cumulativePnL[cumulativePnL.length-1] >= 0 ? '#2ecc71' : '#e74c3c',
                    backgroundColor: 'rgba(255, 215, 0, 0.1)',
                    tension: 0.1,
                    fill: true,
                    pointRadius: 3,
                    pointHoverRadius: 5,
                }]
            },
            options: {
                responsive: true,
                maintainAspectRatio: true,
                plugins: {
                    legend: {
                        display: false
                    },
                    filler: {
                        propagate: true
                    }
                },
                scales: {
                    y: {
                        ticks: { color: '#888' },
                        grid: { color: '#303545' },
                        beginAtZero: true
                    },
                    x: {
                        ticks: { color: '#888' },
                        grid: { color: '#303545' }
                    }
                }
            }
        });
    </script>
</body>
</html>
"""
    
    output_path = os.path.join(J, 'dashboard.html')
    with open(output_path, 'w') as f:
        f.write(html)
    
    print(f"✓ Dashboard generated: {output_path}")
    print(f"  Trades: {len(trades)}")
    print(f"  P&L: ${total_pnl:.2f}")
    print(f"  Data Source: {'forward_trades.csv' if any('realised' in str(t) for t in trades) else 'enhanced_trades_detail.csv'}")

if __name__ == '__main__':
    generate_dashboard()
