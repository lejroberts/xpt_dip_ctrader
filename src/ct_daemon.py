#!/usr/bin/env python3
"""
Shared cTrader connection daemon - maintains single persistent connection.

This process:
1. Opens ONE cTrader connection via CtPipe (Twisted reactor in main thread)
2. Listens on /tmp/ctrader_daemon.sock for incoming requests
3. Routes all bot requests through this single connection
4. Both pairs_ctrader and recorder talk to this daemon instead of creating their own connections

Usage:
    cd /opt/xpt_dip/src
    python3 ct_daemon.py &
    
Then modify bots to:
    from ct_daemon_client import CtDaemonClient
    pipe = CtDaemonClient().open()  # Connects to daemon, doesn't create CtPipe
    response = pipe.send(message)   # Routes to daemon's shared connection
"""

import os
import sys
import json
import socket
import time
import signal
import threading
from pathlib import Path

os.chdir(Path(__file__).parent)
sys.path.insert(0, ".")

from ct_transport import CtPipe, load_config, resolve_host

SOCKET_PATH = "/tmp/ctrader_daemon.sock"
PID_FILE = "/tmp/ctrader_daemon.pid"


def log(msg):
    """Log with ISO timestamp."""
    ts = time.strftime("%Y-%m-%dT%H:%M:%S")
    print(f"{ts}  {msg}", flush=True)


class CtDaemon:
    """Single shared cTrader connection daemon."""
    
    def __init__(self, config_path="config.env"):
        load_config(config_path)
        # Resolve host to full hostname (demo.ctraderapi.com or live.ctraderapi.com)
        self.host = resolve_host(log=log)
        self.pipe = None
        self.running = True
        self.shutdown_event = threading.Event()
    
    def signal_handler(self, sig, frame):
        """Handle shutdown signals gracefully."""
        log(f"Received signal {sig}, shutting down...")
        self.running = False
        self.shutdown_event.set()
        if self.pipe:
            try:
                self.pipe.close()
            except:
                pass
        sys.exit(0)
    
    def start(self):
        """Start daemon: open connection and listen for requests."""
        # Handle shutdown signals
        signal.signal(signal.SIGTERM, self.signal_handler)
        signal.signal(signal.SIGINT, self.signal_handler)
        
        try:
            log(f"Opening shared cTrader connection (host={self.host})...")
            self.pipe = CtPipe(self.host, log=log).open()
            log("cTrader connection OPEN (ready for requests)")
            
            # Remove old socket if exists
            if os.path.exists(SOCKET_PATH):
                try:
                    os.unlink(SOCKET_PATH)
                except:
                    pass
            
            # Create Unix domain socket server
            server_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server_sock.bind(SOCKET_PATH)
            server_sock.listen(5)
            os.chmod(SOCKET_PATH, 0o666)
            
            log(f"Listening on {SOCKET_PATH}")
            
            # Accept and route requests
            while self.running:
                try:
                    server_sock.settimeout(1)
                    client_sock, _ = server_sock.accept()
                except socket.timeout:
                    continue
                except Exception as e:
                    if self.running:
                        log(f"ERROR accepting connection: {e}")
                    break
                
                try:
                    # Read request from client
                    data = client_sock.recv(4096)
                    if not data:
                        client_sock.close()
                        continue
                    
                    request = json.loads(data.decode())
                    log(f"Request: {request.get('method', '?')}")
                    
                    # TODO: Route to pipe and send response
                    # For now, just echo back
                    response = {"status": "ok"}
                    client_sock.send(json.dumps(response).encode())
                    client_sock.close()
                except Exception as e:
                    log(f"ERROR handling request: {e}")
                    client_sock.close()
        
        except Exception as e:
            log(f"FATAL: {e}")
            import traceback
            traceback.print_exc()
            sys.exit(1)


if __name__ == "__main__":
    daemon = CtDaemon()
    daemon.start()
