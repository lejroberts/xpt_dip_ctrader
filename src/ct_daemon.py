#!/usr/bin/env python3
"""
Shared cTrader connection daemon.

Single process that maintains one cTrader connection and serves requests
from multiple bots (pairs_ctrader, recorder, etc.) via a local socket.

Eliminates connection conflicts and CANT_ROUTE_REQUEST errors caused by
multiple simultaneous CtPipe instances.
"""
import os
import sys
import json
import socket
import threading
import time
import argparse
from pathlib import Path

os.chdir(Path(__file__).parent)
sys.path.insert(0, ".")

from ct_transport import CtPipe, load_config, CtError
from ctrader_open_api.messages import OpenApiMessages_pb2
from ctrader_open_api import Protobuf

SOCKET_PATH = "/tmp/ctrader_daemon.sock"
LISTEN_BACKLOG = 5


def log(msg):
    """Log with timestamp."""
    ts = time.strftime("%Y-%m-%dT%H:%M:%S")
    print(f"{ts}  {msg}", flush=True)


class CtDaemon:
    """Single shared cTrader connection daemon."""
    
    def __init__(self, config_path="config.env"):
        load_config(config_path)
        self.host = os.environ.get("CT_HOST", "demo").lower()
        if self.host not in ("demo", "live"):
            raise ValueError(f"Invalid CT_HOST: {self.host}")
        
        self.pipe: CtPipe = None
        self.client_socks = []
        self.lock = threading.Lock()
    
    def start(self):
        """Start daemon: open cTrader connection and listen for clients."""
        try:
            # Open shared cTrader connection
            log(f"Opening cTrader connection (host={self.host})...")
            self.pipe = CtPipe(self.host, log=log).open()
            log("Connection open. Waiting for client requests...")
            
            # Remove old socket if exists
            if os.path.exists(SOCKET_PATH):
                os.unlink(SOCKET_PATH)
            
            # Listen for local client connections
            server_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server_sock.bind(SOCKET_PATH)
            server_sock.listen(LISTEN_BACKLOG)
            os.chmod(SOCKET_PATH, 0o666)  # Allow any process to connect
            
            log(f"Listening on {SOCKET_PATH}")
            
            # Accept and handle client requests
            while True:
                try:
                    client_sock, _ = server_sock.accept()
                    threading.Thread(
                        target=self._handle_client,
                        args=(client_sock,),
                        daemon=True
                    ).start()
                except Exception as e:
                    log(f"ERROR accepting client: {e}")
        
        except Exception as e:
            log(f"FATAL: {e}")
            sys.exit(1)
    
    def _handle_client(self, client_sock: socket.socket):
        """Handle a single client request."""
        try:
            # Read request (JSON-encoded protobuf message name + args)
            data = client_sock.recv(65536).decode('utf-8')
            if not data:
                return
            
            req = json.loads(data)
            method = req.get("method")
            args = req.get("args", {})
            
            # Dispatch to pipe method
            if not hasattr(self.pipe, method):
                resp = {"error": f"Unknown method: {method}"}
            else:
                try:
                    result = getattr(self.pipe, method)(**args)
                    resp = {"result": result}
                except Exception as e:
                    resp = {"error": str(e)}
            
            # Send response back
            client_sock.sendall(json.dumps(resp).encode('utf-8'))
        
        except Exception as e:
            log(f"ERROR handling client: {e}")
        
        finally:
            try:
                client_sock.close()
            except:
                pass


def main():
    parser = argparse.ArgumentParser(description="Shared cTrader connection daemon")
    parser.add_argument("--config", default="config.env", help="Config file path")
    args = parser.parse_args()
    
    daemon = CtDaemon(args.config)
    daemon.start()


if __name__ == "__main__":
    main()
