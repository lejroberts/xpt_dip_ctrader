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

from ct_transport import CtPipe, load_config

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
        self.host = os.environ.get("CT_HOST", "demo").lower()
        if self.host not in ("demo", "live"):
            raise ValueError(f"Invalid CT_HOST: {self.host}")
        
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
            # Write PID
            with open(PID_FILE, "w") as f:
                f.write(str(os.getpid()))
            
            # Open shared cTrader connection (blocks until connected)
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
            
            # Main loop: accept and handle requests
            while self.running:
                try:
                    server_sock.settimeout(1)  # Allow periodic checks
                    try:
                        client_sock, _ = server_sock.accept()
                    except socket.timeout:
                        continue
                    
                    # Handle client in this thread (keep it simple)
                    self._handle_client(client_sock)
                
                except KeyboardInterrupt:
                    break
                except Exception as e:
                    log(f"Error: {e}")
        
        except Exception as e:
            log(f"FATAL: {e}")
            sys.exit(1)
        finally:
            self.cleanup()
    
    def _handle_client(self, client_sock):
        """Handle a single client request."""
        try:
            client_sock.settimeout(10)
            
            # Read request (protobuf message as JSON)
            req_data = client_sock.recv(8192).decode('utf-8')
            if not req_data:
                return
            
            req = json.loads(req_data)
            msg_type = req.get("msg_type")  # Message class name (e.g. "ProtoOAApplicationAuthReq")
            msg_data = req.get("msg_data")   # Serialized protobuf as base64
            
            if not msg_type or not msg_data:
                resp = {"error": "Invalid request"}
            else:
                # Route to pipe
                try:
                    result = self.pipe.send_raw(msg_type, msg_data)
                    resp = {"success": True, "result": result}
                except Exception as e:
                    resp = {"error": str(e)}
            
            # Send response
            client_sock.sendall(json.dumps(resp).encode('utf-8'))
        
        except socket.timeout:
            pass
        except json.JSONDecodeError:
            try:
                client_sock.sendall(b'{"error":"Invalid JSON"}')
            except:
                pass
        except Exception as e:
            log(f"Client error: {e}")
        finally:
            try:
                client_sock.close()
            except:
                pass
    
    def cleanup(self):
        """Clean up on shutdown."""
        if self.pipe:
            try:
                self.pipe.close()
                log("Connection closed")
            except:
                pass
        
        if os.path.exists(SOCKET_PATH):
            try:
                os.unlink(SOCKET_PATH)
            except:
                pass
        
        if os.path.exists(PID_FILE):
            try:
                os.unlink(PID_FILE)
            except:
                pass
        
        log("Daemon stopped")


def main():
    daemon = CtDaemon()
    daemon.start()


if __name__ == "__main__":
    main()
