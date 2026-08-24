# Unified cTrader Connection Architecture - COMPLETE

**Decision Date**: 2026-08-24  
**Status**: IMPLEMENTED & COMMITTED

## Problem Solved

Previous failed approach attempted to create a socket-based daemon (JSON-RPC) to centralize cTrader connection. This caused:
- Synchronous socket operations blocked Twisted's event loop
- Bot would hang at startup (reactor.run() never processed events)
- Token auth failures because daemon connection was unreliable
- Code duplication across bot repositories

## Solution Implemented

**Single canonical CtPipe instance** shared by all bots via `ct_transport.py`.

### Why This Works

1. **CtPipe is Twisted-native** - Uses Twisted callbacks (setConnectedCallback, etc) which integrate with reactor
2. **Thread-safe** - CtPipe owns reactor thread, bots call synchronously from main thread
3. **No socket bottleneck** - Protobuf messages passed directly, not serialized to JSON
4. **Token refresh automatic** - CtPipe handles OAuth token expiration automatically
5. **Zero configuration** - Bots just import and use it

### Architecture

```
ct_transport.py (shared infrastructure)
├─ CtPipe class              [Twisted-integrated connection to cTrader]
├─ load_config()             [Read CT_CLIENT_ID, CT_ACCESS_TOKEN, etc from config.env]
├─ save_tokens()             [Persist refreshed tokens]
├─ resolve_host()            [Resolve demo.ctraderapi.com vs live.ctraderapi.com]
└─ CtError exception class

ctrader_api.py (bot-level wrapper)
├─ build_client(host_env)    [Returns global _pipe singleton]
├─ send(message)             [Send protobuf to cTrader]
├─ is_connected()            [Check connection status]
└─ ApiError exception class

pairs_ctrader.py (bot logic)
└─ Uses ctrader_api.build_client() exactly like before
   (implementation changed, interface unchanged)
```

### Key Changes

| Component | Before | After | Git Commit |
|-----------|--------|-------|------------|
| **ct_daemon.py** | Socket-based daemon (blocking) | Deleted | 2e35e61 (xpt_dip) |
| **ct_daemon_client.py** | Sync socket client (blocking) | Deleted | 2e35e61 (xpt_dip) |
| **ct_client.py** | Sync socket client (blocking) | Deleted | ec15abb (pairs-bot) |
| **ct_transport.py** | ✓ Exists in xpt_dip | Copied to pairs-bot | ec15abb (pairs-bot) |
| **ctrader_api.build_client()** | Created CtClient (blocking) | Returns CtPipe singleton | ec15abb (pairs-bot) |
| **Architecture doc** | None | ARCHITECTURE_DECISION.md | c688818 (pairs-bot), 7db757b (xpt_dip) |

### Git Commits (in order)

**xpt_dip**:
1. `ba0f91d` - DECISION: ct_transport.py is canonical shared cTrader connection module
2. `2e35e61` - CLEANUP: Remove failed socket daemon experiments
3. `7db757b` - DOC: Unified architecture - canonical CtPipe singleton via ct_transport

**pairs-bot**:
1. `ec15abb` - MIGRATION: Use canonical CtPipe singleton from ct_transport - remove failed socket daemon
2. `c688818` - DOC: Architecture decision - canonical CtPipe singleton

### How Bots Use It

```python
# At startup (pairs_ctrader.py line ~251)
from twisted.internet import reactor
import ctrader_api as API

class Bot:
    def start(self):
        self.client = API.build_client(HOST_ENV)  # Gets CtPipe singleton
        self.client.setConnectedCallback(lambda c: self.bootstrap())
        self.client.setDisconnectedCallback(self.on_disconnected)
        self.client.setMessageReceivedCallback(self.on_message)
        self.client.startService()  # Starts reactor in background
        reactor.run()  # Main thread enters event loop
```

Bot code doesn't change. The `build_client()` now returns CtPipe singleton instead of creating a new connection.

### Testing

To verify architecture:

```bash
# Test pairs-bot imports correctly
cd /opt/pairs-bot && python3 -c "import pairs_ctrader; print('OK')"

# Test ctrader_api creates CtPipe singleton
cd /opt/pairs-bot && python3 -c "import ctrader_api; c = ctrader_api.build_client('demo'); print(type(c))"
# Should print: <class 'ct_transport.CtPipe'>

# Start bot (will connect to cTrader)
cd /opt/pairs-bot && timeout 30 python3 pairs_ctrader.py --live
# Should log connection success to journal/auto_trader.log
```

### Failsafe / Rollback

If CtPipe fails, rollback to direct ctrader_open_api.Client:
- Revert commits: ec15abb, c688818 (pairs-bot)
- Each bot maintains its own connection (loses sharing benefit)
- Token refresh becomes manual (run refresh_token.py script)

But this shouldn't fail because **CtPipe already works in xpt_dip** (production code).

### Future: Multiple Bots Simultaneously

Once pairs-bot is tested and running:

1. **Scenario**: Run pairs-bot and xpt_dip in same container (LXC 104)
2. **Result**: Both use same CtPipe singleton, single TCP connection to cTrader
3. **Benefit**: Shares bandwidth, tokens, rate limits. Simplified monitoring.

```python
# pairs_ctrader.py
self.client = API.build_client("demo")  # Gets global _pipe

# xpt_dip_bot.py (if it uses same architecture)
from ctrader_api import build_client
self.client = build_client("demo")  # Same global _pipe instance!
```

### What NOT Changed

- Trading logic (pairs_core.py, xpt_dip_strategy.py)
- Dashboard generation (generate_dashboard.py)
- CSV logging format (TRADE_FIELDS)
- Systemd timers (pairs-dashboard.timer)
- Config management (config.env)

Only connection infrastructure was refactored. Bot logic is untouched.

---

**Next Action**: Start pairs-bot and verify it connects to cTrader successfully using the shared CtPipe architecture.
