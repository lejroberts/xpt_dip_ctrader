"""
mt5_transport.py — how we reach a MetaTrader 5 terminal, and nothing else.

Split out of mt5_session.py so that recorder.py can import a connection without
importing a single line of order-sending code. The recorder's guarantee is
structural, not a promise in a comment: there is no order API in this module's
import graph.

Two transports:

  native   `import MetaTrader5`. The official package, talking to a terminal on
           this machine over shared memory. Windows only — there is no Linux
           build and there never has been.

  bridge   an RPyC client (mt5linux) talking to a small server that runs inside
           a Wine prefix next to the terminal. The bot stays native Linux; only
           the terminal is under Wine. This is what makes LXC 104 possible.

Which one is in use is invisible above this file. The rule, the risk gate and
every test are unaware either exists.
"""
from __future__ import annotations

import os
from typing import Optional



def load_config(path: Optional[str] = None) -> None:
    """Load KEY=VALUE lines from config.env into os.environ. Missing file is fine
    if the variables are already set in the environment (e.g. by Task Scheduler)."""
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


class Mt5Error(RuntimeError):
    pass


# ---------------------------------------------------------------- transport

def open_terminal(log=print):
    """Return something that behaves like the MetaTrader5 module.

    Two transports, chosen by MT5_TRANSPORT:

      native  (default)  `import MetaTrader5` — the real package, talking to a
                         terminal on this machine. Windows only.

      bridge             an RPyC client (mt5linux) talking to a small server
                         process that runs INSIDE a Wine prefix alongside the
                         terminal. The bot itself stays native Linux; only the
                         terminal is under Wine. This is how it runs on LXC 104.

    Everything above and below this function is transport-agnostic. The rule,
    the risk gate and the tests never learn which one is in use — which is the
    point of having put all the MT5 knowledge in one file.
    """
    transport = os.environ.get("MT5_TRANSPORT", "native").strip().lower()

    if transport == "bridge":
        host = os.environ.get("MT5_BRIDGE_HOST", "127.0.0.1")
        port = int(os.environ.get("MT5_BRIDGE_PORT", "18812"))
        try:
            from mt5linux import MetaTrader5 as RemoteMT5
        except ImportError as e:
            raise Mt5Error(
                "MT5_TRANSPORT=bridge but the mt5linux client is not installed "
                "(pip install mt5linux). It is the Linux half of the Wine "
                "bridge — see docs/LXC_SETUP.md."
            ) from e
        try:
            mt5 = RemoteMT5(host=host, port=port)
        except Exception as e:
            raise Mt5Error(
                f"could not reach the MT5 bridge at {host}:{port}. Is the Wine "
                "side up? `systemctl status xpt-mt5-bridge` — see "
                "docs/LXC_SETUP.md."
            ) from e
        # The client proxies attributes over RPyC, so a dead terminal shows up
        # as an attribute error rather than a clean None. Probe once, here,
        # where the message can say something useful.
        try:
            _ = mt5.TIMEFRAME_H1
        except Exception as e:
            raise Mt5Error(f"bridge answered but is not usable: {e}") from e
        try:
            mt5._xpt_remote = True
        except Exception:
            pass
        log(f"transport: bridge -> {host}:{port} (terminal under Wine)")
        return mt5

    if transport != "native":
        raise Mt5Error(f"MT5_TRANSPORT={transport!r}; expected 'native' or 'bridge'")

    try:
        import MetaTrader5 as mt5
    except ImportError as e:
        raise Mt5Error(
            "the MetaTrader5 package is not installed. The official package is "
            "Windows-only and needs a terminal on the same machine. On Linux, "
            "set MT5_TRANSPORT=bridge and run the terminal under Wine — see "
            "docs/LXC_SETUP.md."
        ) from e
    return mt5


def materialise(value):
    """Bring an RPyC netref across the wire in one round trip.

    Without this, iterating a rates array field-by-field costs one network call
    per attribute — thousands of them per pass, on the hot path. `obtain` copies
    the whole object once. A no-op on the native transport.
    """
    if type(value).__module__.startswith("rpyc"):
        from rpyc.utils.classic import obtain
        return obtain(value)
    return value


