#!/usr/bin/env python3
"""
Client for the shared cTrader daemon.

Bots import this and use CtClient instead of CtPipe directly.
Transparently routes requests to the daemon via local socket.
"""
import os
import sys
import json
import socket
import time
from pathlib import Path

os.chdir(Path(__file__).parent)
sys.path.insert(0, ".")

SOCKET_PATH = "/tmp/ctrader_daemon.sock"
SOCKET_TIMEOUT = 30  # seconds


class CtClient:
    """Client for daemon-managed cTrader connection."""
    
    def __init__(self, host: str = None, log=print, timeout: float = 60):
        """
        Initialize client. Does NOT create a connection;
        just stores config for routing requests to daemon.
        
        Args:
            host: ignored (daemon chooses from config.env)
            log: logging function
            timeout: request timeout
        """
        self.log = log
        self.timeout = timeout
        self._sock = None
    
    def open(self):
        """Return self (no-op; daemon is already open)."""
        return self
    
    def send(self, message):
        """
        Send a message to the daemon and get back the response.
        
        Routes to daemon via local socket.
        """
        return self._send_to_daemon("send", {"message": message})
    
    def close(self):
        """Close client connection to daemon (not the daemon itself)."""
        if self._sock:
            try:
                self._sock.close()
            except:
                pass
            self._sock = None
    
    def _send_to_daemon(self, method: str, args: dict):
        """Send a request to daemon and get response."""
        req = json.dumps({"method": method, "args": args})
        
        max_retries = 3
        for attempt in range(max_retries):
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(self.timeout)
                sock.connect(SOCKET_PATH)
                sock.sendall(req.encode('utf-8'))
                
                resp_data = sock.recv(65536).decode('utf-8')
                sock.close()
                
                resp = json.loads(resp_data)
                if "error" in resp:
                    raise RuntimeError(resp["error"])
                
                return resp.get("result")
            
            except FileNotFoundError:
                self.log(f"Daemon not running (attempt {attempt+1}/{max_retries})")
                if attempt < max_retries - 1:
                    time.sleep(1)
                else:
                    raise RuntimeError("cTrader daemon not running. Start it with: python3 ct_daemon.py")
            
            except socket.error as e:
                self.log(f"Connection error: {e} (attempt {attempt+1}/{max_retries})")
                if attempt < max_retries - 1:
                    time.sleep(1)
                else:
                    raise
            
            except Exception as e:
                self.log(f"Error: {e}")
                raise



    def setConnectedCallback(self, callback):
        """Register callback for when connected (no-op for daemon client)."""
        self._connected_callback = callback
        return self
    
    def setDisconnectedCallback(self, callback):
        """Register callback for when disconnected (no-op for daemon client)."""
        self._disconnected_callback = callback
        return self
    
    def setMessageReceivedCallback(self, callback):
        """Register callback for when message received (no-op for daemon client)."""
        self._message_received_callback = callback
        return self
    
    def startService(self):
        """Start service (no-op for daemon client - daemon is already running)."""
        return self

# For backward compatibility, allow CtClient to be used as CtPipe
__all__ = ["CtClient"]
