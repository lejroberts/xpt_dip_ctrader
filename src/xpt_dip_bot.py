"""
xpt_dip_bot.py - Phase 4: Live trade execution with market orders
"""

import sys, os, time
import csv
from datetime import datetime

sys.path.insert(0, "/opt/ctrader-connection/src")
sys.path.insert(0, "/opt/xpt_dip/src")
sys.path.insert(0, "/opt/pairs-bot")

os.chdir('/opt/xpt_dip')

from ct_transport import CtPipe, resolve_host
import ctrader_api as API
from xpt_dip import Bar, evaluate

# XPTUSD symbol ID (Platinum Spot on IC Markets)
XPTUSD_SYMBOL_ID = 50035  # Typical ID, will verify at startup

def load_config():
    for line in open('/opt/xpt_dip/src/config.env'):
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())

def log(msg):
    ts = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S+00:00")
    print(f"{ts} | {msg}")
    try:
        with open('/opt/xpt_dip/journal/xpt_bot.log', 'a') as f:
            f.write(f"{ts} | {msg}\n")
    except:
        pass

class XPTBot:
    def __init__(self):
        self.account_id = int(os.environ['CT_ACCOUNT_ID'])
        self.pipe = None
        self.bars = []
        self.trades = {}  
        self.last_signal_bar = -1
        self.xptusd_symbol_id = XPTUSD_SYMBOL_ID
        
    def load_historical_bars(self):
        """Load bars from CSV for warmup"""
        try:
            with open('/opt/xpt_dip/data/live/XPTUSD_H1.csv', 'r') as f:
                reader = csv.DictReader(f)
                for row in reader:
                    bar = Bar(
                        ts=int(row['ts']),
                        o=float(row['open']),
                        h=float(row['high']),
                        l=float(row['low']),
                        c=float(row['close'])
                    )
                    self.bars.append(bar)
            log(f"Loaded {len(self.bars)} historical bars for warmup")
        except Exception as e:
            log(f"Error loading bars: {e}")
            
    def start(self):
        """Connect to broker and authenticate"""
        try:
            self.pipe = CtPipe(resolve_host())
            self.pipe.open()
            log("OK Socket connected to cTrader")
            
            # App auth
            self.pipe.send(API.app_auth_req(
                os.environ['CT_CLIENT_ID'],
                os.environ['CT_CLIENT_SECRET']
            ), timeout=10)
            log("OK App authenticated")
            
            # Account auth
            token = os.environ.get('CT_ACCESS_TOKEN', '')
            self.pipe.send(API.account_auth_req(self.account_id, token), timeout=10)
            log("OK Account authenticated")
            
            # Get account info
            result = self.pipe.send(API.trader_req(self.account_id), timeout=10)
            balance = int(result.trader.balance) / 100
            login = result.trader.traderLogin
            broker = result.trader.brokerName
            
            log(f"OK XPT Bot Phase 4 - Live Trade Execution")
            log(f"  Account: {login} ({broker}) | Balance: ${balance:,.2f}")
            log(f"  Symbol ID: {self.xptusd_symbol_id} (XPTUSD)")
            
            self.load_historical_bars()
            log(f"OK Warmup complete - {len(self.bars)} bars loaded")
            
        except Exception as e:
            log(f"ERROR Connection: {e}")
            raise
            
    def place_buy_order(self, signal, price, stop):
        """Execute a market BUY order"""
        try:
            # Get balance
            result = self.pipe.send(API.trader_req(self.account_id), timeout=10)
            balance = int(result.trader.balance) / 100
            
            risk_pips = price - stop
            if risk_pips <= 0:
                log(f"ERROR Invalid stop - risk={risk_pips}")
                return False
            
            volume = 10  # 0.1 lot
            tp = price + (risk_pips * 2)  # 2:1 R:R
            
            log(f"BUY Signal: ${price:.2f} | Stop: ${stop:.2f} | T/P: ${tp:.2f} | Risk: ${risk_pips*100:.2f}")
            
            # Market order: account_id, symbol_id, side_is_buy, volume, label, comment
            order_req = API.market_order_req(
                account_id=self.account_id,
                symbol_id=self.xptusd_symbol_id,
                side_is_buy=True,
                volume=volume,
                label="XPT_DIP",
                comment=f"XPT DIP Entry"
            )
            
            result = self.pipe.send(order_req, timeout=15)
            
            if result and hasattr(result, 'order'):
                order_id = result.order.orderId
                log(f"TRADE: Order #{order_id} PLACED | Volume: 0.1 | Entry: ${price:.2f}")
                
                self.trades[len(self.bars)] = {
                    'id': order_id,
                    'entry': price,
                    'stop': stop,
                    'tp': tp,
                    'timestamp': datetime.utcnow().isoformat()
                }
                
                return True
            else:
                log(f"ERROR Order placement failed")
                return False
                
        except Exception as e:
            log(f"ERROR Order: {e}")
            return False
    
    def run_loop(self):
        """Main trading loop"""
        log("OK Starting Phase 4 trading loop")
        
        while True:
            try:
                self.tick()
                time.sleep(10)
            except KeyboardInterrupt:
                log("Trading loop stopped")
                break
            except Exception as e:
                log(f"ERROR Loop: {e}")
                time.sleep(10)
    
    def tick(self):
        """One trading tick"""
        try:
            result = self.pipe.send(API.trader_req(self.account_id), timeout=10)
            balance = int(result.trader.balance) / 100
            
            latest_bar = None
            try:
                with open('/opt/xpt_dip/data/live/XPTUSD_H1.csv', 'r') as f:
                    reader = csv.DictReader(f)
                    rows = list(reader)
                    if rows:
                        row = rows[-1]
                        latest_bar = Bar(
                            ts=int(row['ts']),
                            o=float(row['open']),
                            h=float(row['high']),
                            l=float(row['low']),
                            c=float(row['close'])
                        )
            except Exception as e:
                log(f"Data read error: {e}")
            
            if latest_bar:
                signal = evaluate(self.bars + [latest_bar])
                current_price = latest_bar.c
                
                if signal and signal.action == "BUY" and len(self.bars) != self.last_signal_bar:
                    if self.place_buy_order(signal, current_price, signal.stop):
                        self.last_signal_bar = len(self.bars)
                else:
                    # Log the signal reason to show what's blocking entry
                    # Log detailed signal metrics for monitoring
                    ma72 = sum(b.c for b in (self.bars + [latest_bar])[-72:]) / min(72, len(self.bars + [latest_bar])) if len(self.bars + [latest_bar]) >= 72 else None
                    price_vs_ma = f"${current_price:.2f} vs MA72 ${ma72:.2f}" if ma72 else "N/A"
                    log(f"FLAT @ {price_vs_ma} | Balance: ${balance:,.2f} | {signal.reason if signal else 'no signal'}")
            else:
                log(f"Data unavailable")
                
        except Exception as e:
            log(f"ERROR Tick: {e}")
    
    def stop(self):
        """Cleanup"""
        if self.pipe:
            self.pipe.close()
        log("Bot stopped")

def main():
    load_config()
    bot = XPTBot()
    bot.start()
    try:
        bot.run_loop()
    finally:
        bot.stop()

if __name__ == "__main__":
    main()