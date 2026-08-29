"""
xpt_dip_bot.py - XPT DIP trading bot with RPC connection and strategy integration.
"""

import sys, os, time, csv, json
from datetime import datetime, timezone

sys.path.insert(0, "/opt/ctrader-connection/src")
os.chdir("/opt/xpt_dip")

def load_config():
    path = "/opt/xpt_dip/config.env"
    if os.path.exists(path):
        for line in open(path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

load_config()

from ct_transport import CtPipe, resolve_host
import ctrader_api as API

JOURNAL = "/opt/xpt_dip/journal"
DATA = "/opt/xpt_dip/data/live"
LOG_PATH = os.path.join(JOURNAL, "xpt_bot.log")
STATE_FILE = os.path.join(JOURNAL, "xpt_bot_state.json")

def log(msg):
    line = f"{datetime.now(timezone.utc).isoformat(timespec='seconds')}  {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a") as f:
        f.write(line + "\n")

def log_tick(msg):
    """Log tick-level detail"""
    log(f"[TICK] {msg}")

HOST_ENV = os.environ.get("CT_HOST", "demo")
ACCOUNT_ID = int(os.environ.get("CT_ACCOUNT_ID", "0"))

class CtPipeRPCWrapper:
    """Adapter: makes RPC client look like CtPipe"""
    def __init__(self, rpc_client):
        self.rpc_client = rpc_client
        self.connected = False
    
    def open(self):
        """Open connection to broker"""
        if self.rpc_client.connect():
            self.connected = True
            return True
        return False
    
    def close(self):
        """Close connection"""
        self.rpc_client.close()
        self.connected = False
    
    def send(self, request, timeout=30, expect=''):
        """Send request through broker RPC"""
        req_type = type(request).__name__
        
        try:
            if 'ApplicationAuthReq' in req_type:
                return self.rpc_client.app_auth(
                    request.clientId,
                    request.clientSecret,
                    timeout=timeout
                )
            elif 'AccountAuthReq' in req_type:
                return self.rpc_client.account_auth(
                    request.ctidTraderAccountId,
                    request.accessToken,
                    timeout=timeout
                )
            elif 'AccountListReq' in req_type:
                return self.rpc_client.account_list(timeout=timeout)
            elif 'SymbolsListReq' in req_type:
                return self.rpc_client.symbols_list(
                    request.ctidTraderAccountId,
                    timeout=timeout
                )
            elif 'TraderReq' in req_type:
                resp_bytes = self.rpc_client.trader(request.ctidTraderAccountId, timeout=timeout)
                from ctrader_open_api.messages import OpenApiMessages_pb2 as MSG
                resp = MSG.ProtoOATraderRes()
                resp.ParseFromString(resp_bytes)
                return resp
            else:
                raise NotImplementedError(f"RPC mapping for {req_type}")
        except Exception as e:
            from ct_transport import CtError
            raise CtError(str(e))

class StrategyEvaluator:
    """Wraps the XPT DIP strategy"""
    
    def __init__(self):
        from xpt_dip import XPT_DIP, WARMUP
        self.strategy = XPT_DIP()
        self.warmup = WARMUP
    
    def load_bars_from_csv(self, path: str, symbol="XPTUSD"):
        """Load H1 bars from CSV file"""
        from xpt_dip import Bar
        
        bars = []
        try:
            with open(path, 'r') as f:
                reader = csv.reader(f)
                for row in reader:
                    if not row or row[0].startswith('#'):
                        continue
                    try:
                        ts = int(row[0])
                        o = float(row[2])
                        h = float(row[3])
                        l = float(row[4])
                        c = float(row[5])
                        bars.append(Bar(ts=ts, o=o, h=h, l=l, c=c))
                    except (ValueError, IndexError):
                        continue
            
            log_tick(f"Loaded {len(bars)} bars from CSV")
            return bars
        except Exception as e:
            log_tick(f"Error loading bars: {e}")
            return []
    
    def evaluate(self, bars):
        """Run strategy evaluation on bars"""
        try:
            if len(bars) < self.warmup:
                return {
                    'signal': 'FLAT',
                    'reason': f'warmup {len(bars)}/{self.warmup}',
                    'gates': {}
                }
            
            # Call strategy evaluate
            decision = self.strategy.evaluate(bars)
            
            # decision is True for BUY, False/None for FLAT
            result = {
                'signal': 'BUY' if decision else 'FLAT',
                'reason': getattr(self.strategy, '_last_reason', 'unknown'),
                'gates': {}
            }
            
            return result
        except Exception as e:
            return {
                'signal': 'ERROR',
                'reason': str(e),
                'gates': {}
            }

class XPTBot:
    def __init__(self):
        self.pipe = None
        self.account_id = ACCOUNT_ID
        self.ready = False
        self.last_tick = 0
        self.evaluator = StrategyEvaluator()
        self.open_positions = {}
        self.csv_path = os.path.join(DATA, "XPTUSD_H1.csv")
        
    def start(self):
        log("=" * 70)
        log(f"XPT DIP BOT - host={HOST_ENV} mode=LIVE account={self.account_id}")
        log("=" * 70)
        
        try:
            from ctrader_rpc_client import CTraderRPCClient
            self.pipe = CtPipeRPCWrapper(CTraderRPCClient())
            self.pipe.open()
            log("✓ Socket connected")
            
            from ctrader_api import app_auth_req, account_auth_req, trader_req
            self.pipe.send(app_auth_req(
                os.environ["CT_CLIENT_ID"],
                os.environ["CT_CLIENT_SECRET"]
            ), timeout=10)
            log("✓ App authenticated")
            
            token = os.environ.get("CT_ACCESS_TOKEN", "")
            self.pipe.send(account_auth_req(self.account_id, token), timeout=10)
            log(f"✓ Account authenticated: {self.account_id}")
            
            result = self.pipe.send(trader_req(self.account_id), timeout=10)
            balance = result.trader.balance / 100
            login = result.trader.traderLogin
            
            log(f"Account #{login}")
            log(f"  Balance: ${balance:,.2f}")
            log(f"✓ XPT Bot ready\n")
            
            self.ready = True
            self.run_loop()
            
        except Exception as e:
            log(f"✗ Error: {e}")
            import traceback
            traceback.print_exc()
            self.stop()
    
    def run_loop(self):
        try:
            while True:
                now = time.time()
                
                # Respect broker rate limit: only 1 tick per 60 seconds
                if now - self.last_tick > 60:
                    self.tick()
                    self.last_tick = now
                
                time.sleep(1)
        except KeyboardInterrupt:
            log("\nShutdown...")
        finally:
            self.stop()
    
    def tick(self):
        """Main evaluation loop - loads bars, runs strategy, logs decisions"""
        try:
            # Load bars from CSV
            bars = self.evaluator.load_bars_from_csv(self.csv_path)
            
            if not bars:
                log("✗ No bars loaded from CSV")
                return
            
            # Log bar count
            log(f"Bars: {len(bars)} (warmup threshold: {self.evaluator.warmup})")
            
            # Get latest bar timestamp
            last_bar_ts = bars[-1].ts
            last_bar_dt = datetime.fromtimestamp(last_bar_ts, tz=timezone.utc)
            now = datetime.now(timezone.utc)
            age = (now - last_bar_dt).total_seconds() / 3600
            
            log(f"Latest bar: {last_bar_dt.isoformat()} ({age:.1f}h old)")
            
            # Evaluate strategy
            decision = self.evaluator.evaluate(bars)
            
            log(f"Signal: {decision['signal']} (reason: {decision['reason']})")
            
            # Update state file for dashboard
            self.update_state_file(bars, decision)
            
            # If BUY signal, place order
            if decision['signal'] == 'BUY' and not self.open_positions:
                self.place_buy_order(bars[-1])
            
            # Get account status
            from ctrader_api import trader_req
            result = self.pipe.send(trader_req(self.account_id), timeout=10)
            balance = result.trader.balance / 100
            log(f"Account balance: ${balance:,.2f}")
            
        except Exception as e:
            log(f"✗ Tick error: {e}")
            import traceback
            log(traceback.format_exc())
    
    def update_state_file(self, bars, decision):
        """Write state to JSON for dashboard"""
        try:
            state = {
                'timestamp': datetime.now(timezone.utc).isoformat(),
                'bars_loaded': len(bars),
                'warmup_threshold': self.evaluator.warmup,
                'latest_bar': {
                    'ts': bars[-1].ts,
                    'o': bars[-1].o,
                    'h': bars[-1].h,
                    'l': bars[-1].l,
                    'c': bars[-1].c,
                } if bars else None,
                'signal': decision['signal'],
                'reason': decision['reason'],
                'open_positions': self.open_positions,
            }
            
            with open(STATE_FILE, 'w') as f:
                json.dump(state, f, indent=2)
        except Exception as e:
            log(f"Error updating state file: {e}")
    
    def place_buy_order(self, bar):
        """Place BUY order on signal"""
        log(f"*** BUY SIGNAL at {bar.c} ***")
        # TODO: Implement order placement
        log("(Order placement not yet implemented)")
    
    def stop(self):
        if self.pipe:
            self.pipe.close()
        log("✓ XPT Bot stopped")

def main():
    bot = XPTBot()
    bot.start()

if __name__ == "__main__":
    main()
