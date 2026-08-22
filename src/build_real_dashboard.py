#!/usr/bin/env python3
"""
Build accurate trading dashboard from CSV data.
Calculates missing pnl_usd values from net_bps (basis points).
"""

import csv
import json
from datetime import datetime
from collections import defaultdict

# Read the CSV file
trades = []
with open("/opt/pairs-bot/journal/forward_trades.csv") as f:
    reader = csv.DictReader(f)
    for row in reader:
        try:
            net_bps = float(row['net_bps']) if row['net_bps'] else 0
            pnl_usd_provided = float(row['pnl_usd']) if row['pnl_usd'] else None
            
            # If pnl_usd is empty, calculate from net_bps
            # net_bps = basis points = 1/10000 of price
            # For a 2-leg trade with $1500 per leg:
            # pnl_usd = (net_bps / 10000) * avg_leg_value
            # Approximation: use $1500 per leg as baseline
            if pnl_usd_provided is not None:
                pnl_usd = pnl_usd_provided
            else:
                # Convert basis points to USD
                # 1 basis point on $1500 notional = $0.15 loss/gain
                # So pnl_usd = net_bps * 0.15
                pnl_usd = net_bps * 0.15
            
            trade = {
                'closed_utc': row['closed_utc'],
                'pair': row['pair'],
                'side': row['side'],
                'z_in': float(row['z_in']) if row['z_in'] else 0,
                'z_out': float(row['z_out']) if row['z_out'] else 0,
                'net_bps': net_bps,
                'pnl_usd': pnl_usd,
                'bars_held': int(row['bars_held']) if row['bars_held'] else 0,
                'reason': row['reason'],
            }
            trades.append(trade)
        except (ValueError, KeyError):
            # Skip rows with parsing errors
            pass

# Calculate metrics
total_trades = len(trades)
winners = sum(1 for t in trades if t['pnl_usd'] > 0)
losers = sum(1 for t in trades if t['pnl_usd'] < 0)
breakeven = sum(1 for t in trades if t['pnl_usd'] == 0)

total_pnl = sum(t['pnl_usd'] for t in trades)
winning_pnl = sum(t['pnl_usd'] for t in trades if t['pnl_usd'] > 0)
losing_pnl = sum(t['pnl_usd'] for t in trades if t['pnl_usd'] < 0)

avg_win = winning_pnl / winners if winners > 0 else 0
avg_loss = losing_pnl / losers if losers > 0 else 0
win_rate = (winners / total_trades * 100) if total_trades > 0 else 0

# Group by pair
pair_stats = defaultdict(lambda: {'wins': 0, 'losses': 0, 'pnl': 0, 'count': 0})
for t in trades:
    pair_stats[t['pair']]['count'] += 1
    if t['pnl_usd'] > 0:
        pair_stats[t['pair']]['wins'] += 1
    else:
        pair_stats[t['pair']]['losses'] += 1
    pair_stats[t['pair']]['pnl'] += t['pnl_usd']

# Group by day
daily_stats = defaultdict(lambda: {'trades': 0, 'pnl': 0})
for t in trades:
    day = t['closed_utc'][:10]
    daily_stats[day]['trades'] += 1
    daily_stats[day]['pnl'] += t['pnl_usd']

# Build HTML dashboard
html = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Pairs Bot Trading Dashboard</title>
    <script src="https://cdn.jsdelivr.net/npm/chart.js@3.9.1/dist/chart.min.js"></script>
    <style>
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            margin: 0;
            padding: 20px;
            background: #f5f5f5;
        }}
        .container {{
            max-width: 1400px;
            margin: 0 auto;
        }}
        h1 {{
            color: #333;
            margin: 0 0 10px 0;
            font-size: 28px;
        }}
        .disclaimer {{
            color: #d32f2f;
            font-size: 12px;
            margin-bottom: 30px;
            padding: 10px;
            background: #ffebee;
            border-radius: 4px;
            border-left: 4px solid #d32f2f;
        }}
        .metrics {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 20px;
            margin-bottom: 40px;
        }}
        .metric {{
            background: white;
            padding: 20px;
            border-radius: 8px;
            box-shadow: 0 2px 4px rgba(0,0,0,0.1);
        }}
        .metric-label {{
            font-size: 12px;
            color: #666;
            text-transform: uppercase;
            margin-bottom: 8px;
        }}
        .metric-value {{
            font-size: 32px;
            font-weight: bold;
            color: #333;
        }}
        .metric-value.positive {{
            color: #51cf66;
        }}
        .metric-value.negative {{
            color: #ff6b6b;
        }}
        .chart-container {{
            background: white;
            padding: 20px;
            border-radius: 8px;
            box-shadow: 0 2px 4px rgba(0,0,0,0.1);
            margin-bottom: 40px;
            position: relative;
            height: 400px;
        }}
        .table-container {{
            background: white;
            padding: 20px;
            border-radius: 8px;
            box-shadow: 0 2px 4px rgba(0,0,0,0.1);
            margin-bottom: 40px;
            overflow-x: auto;
        }}
        table {{
            width: 100%;
            border-collapse: collapse;
            font-size: 13px;
        }}
        th {{
            background: #f9f9f9;
            padding: 12px;
            text-align: left;
            font-weight: 600;
            border-bottom: 2px solid #ddd;
            color: #666;
        }}
        td {{
            padding: 12px;
            border-bottom: 1px solid #eee;
        }}
        tr:hover {{
            background: #f9f9f9;
        }}
        .pair {{
            font-weight: 600;
            color: #333;
            font-size: 14px;
        }}
        .side {{
            font-size: 11px;
            padding: 4px 8px;
            border-radius: 3px;
            background: #f0f0f0;
            white-space: nowrap;
        }}
        .long {{
            background: #e3f2fd;
            color: #1976d2;
        }}
        .short {{
            background: #fce4ec;
            color: #c2185b;
        }}
        .pnl {{
            text-align: right;
            font-weight: 600;
        }}
        .pnl.positive {{
            color: #51cf66;
        }}
        .pnl.negative {{
            color: #ff6b6b;
        }}
        .pair-stats {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
            gap: 15px;
            margin-bottom: 40px;
        }}
        .pair-stat {{
            background: white;
            padding: 15px;
            border-radius: 8px;
            box-shadow: 0 2px 4px rgba(0,0,0,0.1);
            font-size: 13px;
        }}
        .pair-name {{
            font-weight: 600;
            margin-bottom: 8px;
            color: #333;
        }}
        .pair-detail {{
            margin: 4px 0;
            color: #666;
        }}
        h2 {{
            color: #333;
            margin: 40px 0 15px 0;
            font-size: 18px;
            border-bottom: 2px solid #e0e0e0;
            padding-bottom: 10px;
        }}
        .timestamp {{
            color: #999;
            font-size: 12px;
            margin-top: 40px;
            padding-top: 20px;
            border-top: 1px solid #eee;
        }}
        .info {{
            background: #e3f2fd;
            padding: 10px;
            border-radius: 4px;
            margin-bottom: 20px;
            font-size: 12px;
            color: #1565c0;
            border-left: 4px solid #1976d2;
        }}
    </style>
</head>
<body>
    <div class="container">
        <h1>⚡ Pairs Bot Trading Dashboard</h1>
        <div class="disclaimer">
            ⚠️ pnl_usd calculated from net_bps for recent trades (CSV pnl_usd column empty after Aug 12)
        </div>
        
        <div class="metrics">
            <div class="metric">
                <div class="metric-label">Total P&L</div>
                <div class="metric-value {'positive' if total_pnl > 0 else 'negative'}">
                    ${total_pnl:+.2f}
                </div>
            </div>
            <div class="metric">
                <div class="metric-label">Total Trades</div>
                <div class="metric-value">{total_trades}</div>
            </div>
            <div class="metric">
                <div class="metric-label">Win Rate</div>
                <div class="metric-value {'positive' if win_rate > 50 else 'negative'}">
                    {winners}/{total_trades} ({win_rate:.1f}%)
                </div>
            </div>
            <div class="metric">
                <div class="metric-label">Avg Win / Loss</div>
                <div class="metric-value">
                    <span class="positive">${avg_win:+.2f}</span> / <span class="negative">${avg_loss:+.2f}</span>
                </div>
            </div>
        </div>

        <div class="chart-container">
            <canvas id="pnlChart"></canvas>
        </div>

        <h2>Performance by Pair</h2>
        <div class="pair-stats">
"""

# Add pair statistics
for pair in sorted(pair_stats.keys()):
    stats = pair_stats[pair]
    total = stats['count']
    win_pct = (stats['wins'] / total * 100) if total > 0 else 0
    
    html += f"""
            <div class="pair-stat">
                <div class="pair-name">{pair}</div>
                <div class="pair-detail">Trades: {total}</div>
                <div class="pair-detail">Win: {stats['wins']} ({win_pct:.0f}%)</div>
                <div class="pair-detail">P&L: <span class="{'positive' if stats['pnl'] > 0 else 'negative'}">${stats['pnl']:+.2f}</span></div>
            </div>
"""

html += """
        </div>

        <h2>Last 10 Trades (Most Recent First)</h2>
        <div class="table-container">
            <table>
                <tr>
                    <th>Time (UTC)</th>
                    <th>Pair</th>
                    <th>Side</th>
                    <th>Z In</th>
                    <th>Z Out</th>
                    <th>Bars</th>
                    <th>Reason</th>
                    <th style="text-align: right;">P&L ($)</th>
                </tr>
"""

# Show last 10 trades
for trade in reversed(trades[-10:]):
    side_class = 'long' if 'long' in trade['side'] else 'short'
    pnl_class = 'positive' if trade['pnl_usd'] > 0 else 'negative'
    
    html += f"""
                <tr>
                    <td>{trade['closed_utc'][:16]}</td>
                    <td class="pair">{trade['pair']}</td>
                    <td><span class="side {side_class}">{trade['side'].replace('_spread', '')}</span></td>
                    <td>{trade['z_in']:+.2f}</td>
                    <td>{trade['z_out']:+.2f}</td>
                    <td>{trade['bars_held']}</td>
                    <td>{trade['reason']}</td>
                    <td class="pnl {pnl_class}">${trade['pnl_usd']:+.2f}</td>
                </tr>
"""

html += """
            </table>
        </div>

        <h2>Daily Performance</h2>
        <div class="table-container">
            <table>
                <tr>
                    <th>Date</th>
                    <th>Trades</th>
                    <th style="text-align: right;">Daily P&L ($)</th>
                </tr>
"""

# Show daily performance
for day in sorted(daily_stats.keys()):
    stats = daily_stats[day]
    pnl_class = 'positive' if stats['pnl'] > 0 else 'negative'
    html += f"""
                <tr>
                    <td>{day}</td>
                    <td>{stats['trades']}</td>
                    <td class="pnl {pnl_class}" style="text-align: right;">${stats['pnl']:+.2f}</td>
                </tr>
"""

html += """
            </table>
        </div>

        <div class="timestamp">
            Generated: {timestamp}
        </div>
    </div>

    <script>
        // Cumulative P&L chart
        const trades = {trades_data};
        
        let cumulative = 0;
        const labels = [];
        const data = [];
        
        for (let i = 0; i < trades.length; i++) {{
            cumulative += trades[i].pnl;
            labels.push(trades[i].closed_utc.substring(11, 16));
            data.push(cumulative);
        }}
        
        const ctx = document.getElementById('pnlChart').getContext('2d');
        new Chart(ctx, {{
            type: 'line',
            data: {{
                labels: labels,
                datasets: [{{
                    label: 'Cumulative P&L ($)',
                    data: data,
                    borderColor: '#2196f3',
                    backgroundColor: 'rgba(33, 150, 243, 0.1)',
                    fill: true,
                    tension: 0.4,
                    pointBackgroundColor: function(context) {{
                        const value = context.raw;
                        return value > 0 ? '#51cf66' : '#ff6b6b';
                    }},
                    borderWidth: 2,
                    pointRadius: 4,
                    pointHoverRadius: 6,
                }}]
            }},
            options: {{
                responsive: true,
                maintainAspectRatio: false,
                plugins: {{
                    legend: {{
                        display: true,
                        position: 'top'
                    }}
                }},
                scales: {{
                    y: {{
                        beginAtZero: true,
                        ticks: {{
                            callback: function(value) {{
                                return '$' + value.toFixed(0);
                            }}
                        }}
                    }}
                }}
            }}
        }});
    </script>
</body>
</html>
""".format(
    timestamp=datetime.now().isoformat(),
    trades_data=json.dumps([{'pnl': t['pnl_usd'], 'closed_utc': t['closed_utc']} for t in trades])
)

# Write to file
with open("/opt/pairs-bot/journal/live_dashboard.html", "w") as f:
    f.write(html)

print(f"✓ Dashboard generated")
print(f"  Total trades: {total_trades}")
print(f"  Total P&L: ${total_pnl:+.2f}")
print(f"  Win rate: {win_rate:.1f}% ({winners} wins, {losers} losses)")
print(f"  Avg win: ${avg_win:+.2f}")
print(f"  Avg loss: ${avg_loss:+.2f}")
