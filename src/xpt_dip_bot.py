"""
xpt_dip_bot.py - Simple entry point using CtPipe.
"""

import sys, os, time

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

def log(msg):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S+00:00')}  {msg}", flush=True)

HOST_ENV = os.environ.get("CT_HOST", "demo")
ACCOUNT_ID = int(os.environ.get("CT_ACCOUNT_ID", "0"))

class XPTBot:
    def __init__(self):
        self.pipe = None
        self.account_id = ACCOUNT_ID
        self.ready = False
        self.last_tick = 0
        
    def start(self):
        log("=" * 70)
        log(f"XPT DIP BOT - host={HOST_ENV} mode=LIVE account={self.account_id}")
        log("=" * 70)
        
        try:
            self.pipe = CtPipe(resolve_host())
            self.pipe.open()
            log("✓ Socket connected")
            
            # Auth app
            from ctrader_api import app_auth_req, account_auth_req, trader_req
            self.pipe.send(app_auth_req(
                os.environ["CT_CLIENT_ID"],
                os.environ["CT_CLIENT_SECRET"]
            ), timeout=10)
            log("✓ App authenticated")
            
            # Auth account
            token = os.environ.get("CT_ACCESS_TOKEN", "")
            self.pipe.send(account_auth_req(self.account_id, token), timeout=10)
            log(f"✓ Account authenticated: {self.account_id}")
            
            # Get account details
            result = self.pipe.send(trader_req(self.account_id), timeout=10)
            balance = result.trader.balance / 100
            login = result.trader.traderLogin
            
            log(f"Account #{login}")
            log(f"  Balance: {balance:.2f}")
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
                
                if now - self.last_tick > 10:
                    self.tick()
                    self.last_tick = now
                
                time.sleep(0.5)
        except KeyboardInterrupt:
            log("\nShutdown...")
        finally:
            self.stop()
    
    def tick(self):
        try:
            from ctrader_api import trader_req
            result = self.pipe.send(trader_req(self.account_id), timeout=10)
            balance = result.trader.balance / 100
            log(f"Balance: {balance:.2f}")
        except Exception as e:
            log(f"Tick error: {e}")
    
    def stop(self):
        if self.pipe:
            self.pipe.close()
        log("✓ XPT Bot stopped")

def main():
    bot = XPTBot()
    bot.start()

if __name__ == "__main__":
    main()
