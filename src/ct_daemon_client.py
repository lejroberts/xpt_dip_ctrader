#!/usr/bin/env python3
"""
Client for the shared cTrader connection daemon.

Bots import this instead of using CtPipe directly.
Transparently routes requests to /tmp/ctrader_daemon.sock.

Usage:
    from ct_daemon_client import CtDaemonClient
    pipe = CtDaemonClient().open()
    response = pipe.send(message)
"""

import socket
import json
import time
import sys

SOCKET_PATH = "/tmp/ctrader_daemon.sock"
MAX_RETRIES = 30  # 30 seconds of retries
RETRY_DELAY = 1


class CtDaemonClient:
    """Client for shared cTrader daemon connection."""
    
    def __init__(self, timeout=60, log=print):
        self.timeout = timeout
        self.log = log
        self._sock = None
    
    def open(self):
        """Connect to daemon and wait if not ready."""
        for attempt in range(MAX_RETRIES):
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(2)
                sock.connect(SOCKET_PATH)
                sock.close()
                self.log(f"Connected to cTrader daemon at {SOCKET_PATH}")
                return self
            
            except FileNotFoundError:
                if attempt == 0:
                    self.log(f"Waiting for cTrader daemon to start...")
                if attempt < MAX_RETRIES - 1:
                    time.sleep(RETRY_DELAY)
                else:
                    raise RuntimeError(
                        f"cTrader daemon not running after {MAX_RETRIES}s. "
                        "Start it with: python3 ct_daemon.py"
                    )
            
            except (socket.error, socket.timeout) as e:
                if attempt == MAX_RETRIES - 1:
                    raise RuntimeError(f"Cannot connect to daemon: {e}")
                time.sleep(RETRY_DELAY)
        
        return self
    
    def send(self, message):
        """
        Send a message to daemon and get response.
        
        Args:
            message: protobuf message object
        
        Returns:
            Response message from cTrader
        """
        try:
            # Serialize message
            msg_type = type(message).__name__
            msg_data = message.SerializeToString()
            
            # Prepare request
            req = json.dumps({
                "msg_type": msg_type,
                "msg_data": msg_data.hex()  # Send as hex string
            })
            
            # Send to daemon
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self.timeout)
            sock.connect(SOCKET_PATH)
            sock.sendall(req.encode('utf-8'))
            
            # Receive response
            resp_data = sock.recv(65536).decode('utf-8')
            sock.close()
            
            resp = json.loads(resp_data)
            if "error" in resp:
                raise RuntimeError(f"Daemon error: {resp['error']}")
            
            return resp.get("result")
        
        except Exception as e:
            raise RuntimeError(f"Error communicating with daemon: {e}")
    
    def close(self):
        """Close client connection (daemon stays running)."""
        if self._sock:
            try:
                self._sock.close()
            except:
                pass
            self._sock = None


# For backward compatibility with code that expects CtPipe-like object
__all__ = ["CtDaemonClient"]
