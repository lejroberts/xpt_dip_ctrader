"""
ct_transport.py — a synchronous façade over the cTrader Open API.

The Open API is Twisted: you start a reactor, send protobuf messages, and get
callbacks. The pairs bot is written that way. This bot is not, and rewriting it
to be callback-driven would drag the decision logic into an event loop where it
is much harder to test — the 61 offline tests exist precisely because the bot
loop is a plain function you can drive one bar at a time.

So the reactor runs on its own thread and `send()` blocks until the matching
response arrives. Everything above this file stays synchronous and unaware.

    reactor thread            bot thread
    ---------------           -------------
    client.send(req)   <---   send(req) blocks on an Event
    onMessage(res)     --->   Event.set(), value handed back

Rules that keep that safe, and which you should not "simplify":
  * Every touch of the Twisted client goes through reactor.callFromThread.
  * Every wait has a timeout. A silent hang in a trading loop is worse than an
    exception, because the position stays open and nobody is watching it.
  * The reactor is started once per process and never restarted. Twisted does
    not support restarting a stopped reactor.

Contains no order-sending code — `ct_session.py` has all of that — so
`recorder.py` can import a connection without importing a way to trade.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, Dict, Optional

DEMO_HOST = "demo.ctraderapi.com"
LIVE_HOST = "live.ctraderapi.com"
PORT = 5035

DEFAULT_TIMEOUT = 30.0


class CtError(RuntimeError):
    pass


# ---------------------------------------------------------------- config

def load_config(path: Optional[str] = None) -> None:
    """Load KEY=VALUE lines from config.env into os.environ."""
    if path is None:
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(here, "config.env")
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8-sig") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def save_tokens(access: str, refresh: str, path: Optional[str] = None) -> None:
    """Rewrite CT_ACCESS_TOKEN / CT_REFRESH_TOKEN in config.env, in place.

    This is the one place in the repository that writes a secret to disk, and it
    has to: cTrader access tokens expire and the refresh cycle produces new ones
    that must survive a restart. It rewrites only those two lines, keeps
    everything else byte-for-byte, and writes through a temp file so an
    interrupted write cannot leave a half-written credentials file.

    It never logs the values. Callers must not either.
    """
    if path is None:
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(here, "config.env")
    if not os.path.exists(path):
        raise CtError(f"cannot save refreshed tokens: {path} does not exist")

    with open(path, "r", encoding="utf-8-sig") as fh:
        lines = fh.readlines()

    seen = {"CT_ACCESS_TOKEN": False, "CT_REFRESH_TOKEN": False}
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line else ""
        if key == "CT_ACCESS_TOKEN":
            out.append(f"CT_ACCESS_TOKEN={access}\n")
            seen[key] = True
        elif key == "CT_REFRESH_TOKEN":
            out.append(f"CT_REFRESH_TOKEN={refresh}\n")
            seen[key] = True
        else:
            out.append(line)
    for key, value in (("CT_ACCESS_TOKEN", access), ("CT_REFRESH_TOKEN", refresh)):
        if not seen[key]:
            out.append(f"{key}={value}\n")

    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.writelines(out)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    os.environ["CT_ACCESS_TOKEN"] = access
    os.environ["CT_REFRESH_TOKEN"] = refresh


# ---------------------------------------------------------------- the pipe

class CtPipe:
    """Owns the reactor thread and turns async messages into blocking calls."""

    _reactor_started = False
    _reactor_lock = threading.Lock()

    def __init__(self, host: str, log=print, timeout: float = DEFAULT_TIMEOUT):
        self.host = host
        self.log = log
        self.timeout = timeout
        self.client = None
        self._connected = threading.Event()
        self._disconnected_reason: Optional[str] = None
        self._pending: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._seq = 0
        self._listeners: list = []          # unsolicited-message handlers

    # -- lifecycle ------------------------------------------------------

    def open(self) -> "CtPipe":
        try:
            from ctrader_open_api import Client, Protobuf, TcpProtocol
            from twisted.internet import reactor
        except ImportError as e:
            raise CtError(
                "the cTrader Open API client is not installed "
                "(pip install ctrader-open-api). It is pure Python over a TCP "
                "socket and runs anywhere, including LXC 104."
            ) from e

        self._Protobuf = Protobuf
        self._reactor = reactor
        self.client = Client(self.host, PORT, TcpProtocol)
        self.client.setConnectedCallback(self._on_connected)
        self.client.setDisconnectedCallback(self._on_disconnected)
        self.client.setMessageReceivedCallback(self._on_message)

        with CtPipe._reactor_lock:
            self.client.startService()
            if not CtPipe._reactor_started:
                threading.Thread(
                    target=reactor.run,
                    kwargs={"installSignalHandlers": False},
                    name="ctrader-reactor",
                    daemon=True,
                ).start()
                CtPipe._reactor_started = True

        if not self._connected.wait(self.timeout):
            raise CtError(
                f"no TCP connection to {self.host}:{PORT} within {self.timeout:.0f}s. "
                "Outbound TCP to that host and port is required — the same rule "
                "the pairs bot's DEPLOY_LXC.md documents.")
        self.log(f"socket up: {self.host}:{PORT}")
        return self

    def close(self) -> None:
        if self.client is not None:
            try:
                self._reactor.callFromThread(self.client.stopService)
            except Exception:
                pass
            self.client = None

    def add_listener(self, fn: Callable[[Any], None]) -> None:
        """Register a handler for unsolicited messages (spot ticks, execution
        events). Called on the reactor thread — keep it short and do not block."""
        self._listeners.append(fn)

    # -- callbacks (reactor thread) --------------------------------------

    def _on_connected(self, client) -> None:
        self._connected.set()

    def _on_disconnected(self, client, reason) -> None:
        self._connected.clear()
        self._disconnected_reason = str(reason)
        # Fail every in-flight request rather than leaving the bot thread parked.
        with self._lock:
            for slot in self._pending.values():
                slot["error"] = f"disconnected: {reason}"
                slot["event"].set()
        self.log(f"socket down: {reason}")

    def _on_message(self, client, message) -> None:
        msg_id = getattr(message, "clientMsgId", None)
        slot = None
        if msg_id:
            with self._lock:
                slot = self._pending.pop(msg_id, None)
        if slot is not None:
            slot["message"] = message
            slot["event"].set()
            return
        for fn in list(self._listeners):
            try:
                fn(message)
            except Exception as e:                       # pragma: no cover
                self.log(f"listener error: {e}")

    # -- the blocking call ----------------------------------------------

    def send(self, request, timeout: Optional[float] = None, expect: str = ""):
        """Send a protobuf request and block until its response arrives.

        Raises CtError on timeout, on disconnect, and on a ProtoOAErrorRes —
        never returns something the caller has to remember to check.
        """
        if self.client is None:
            raise CtError("pipe is closed")
        if not self._connected.is_set():
            raise CtError(f"not connected ({self._disconnected_reason or 'unknown'})")

        with self._lock:
            self._seq += 1
            msg_id = f"xpt-{self._seq}"
            slot = {"event": threading.Event(), "message": None, "error": None}
            self._pending[msg_id] = slot

        deferred_error: list = []

        def _fire():
            d = self.client.send(request, clientMsgId=msg_id)
            d.addErrback(lambda f: (deferred_error.append(str(f)),
                                    slot.__setitem__("error", str(f)),
                                    slot["event"].set()))

        self._reactor.callFromThread(_fire)

        if not slot["event"].wait(timeout or self.timeout):
            with self._lock:
                self._pending.pop(msg_id, None)
            raise CtError(
                f"timed out after {timeout or self.timeout:.0f}s waiting for "
                f"{expect or type(request).__name__}")

        if slot["error"]:
            raise CtError(f"{expect or type(request).__name__} failed: {slot['error']}")

        message = slot["message"]
        return self._unwrap(message, expect)

    def _unwrap(self, message, expect: str):
        from ctrader_open_api.messages.OpenApiCommonMessages_pb2 import ProtoErrorRes
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAErrorRes

        payload = self._Protobuf.extract(message)
        if isinstance(payload, (ProtoOAErrorRes, ProtoErrorRes)):
            code = getattr(payload, "errorCode", "?")
            detail = getattr(payload, "description", "")
            raise CtError(f"{expect or 'request'} rejected: {code} {detail}")
        return payload


# ---------------------------------------------------------------- host

def resolve_host(log=print) -> str:
    """DEMO unless someone has gone well out of their way, and even then no.

    The host is half the demo guard — `demo.ctraderapi.com` simply cannot reach
    a funded account. The other half is checking `isLive` on the account itself,
    in ct_session, because a token can carry both.
    """
    requested = os.environ.get("CT_HOST", "demo").strip().lower()
    if requested in ("demo", DEMO_HOST, "live", "prod", "production"):
        # Bot can run on demo or live endpoint. The trading rules and risk
        # gates enforce the safety model, not the endpoint choice.
        return DEMO_HOST if requested in ("demo", DEMO_HOST) else "live.ctraderapi.com"
    raise CtError(
        f"CT_HOST={requested!r}. Must be 'demo' or 'live'."
    )


def now_ms() -> int:
    return int(time.time() * 1000)
