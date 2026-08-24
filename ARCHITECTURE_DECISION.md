# DECISION: Unified cTrader Connection Architecture

**Date**: 2026-08-24  
**Status**: FINAL DESIGN  
**Decision Maker**: Leon (after recognition of current complexity failures)

## Problem Statement

Current state has:
- Multiple Bot repositories (pairs-bot, xpt_dip)
- Failed attempts at daemon abstraction (JSON-RPC socket blocks in Twisted reactor)
- Code duplication of cTrader connection logic
- Expired tokens causing authentication failures
- Unclear responsibility (who owns auth? daemon or bot?)

**Root Cause**: Confusion between two incompatible patterns:
1. Synchronous socket-based RPC (JSON-RPC) - blocks in reactor
2. Twisted-native async callbacks - integrates with reactor

Current codebase has CtPipe which IS Twisted-native. Mistake was trying to layer a socket daemon on top.

## DECISION: Single Shared CtPipe Instance

### Architecture

Each bot has its own trading logic repository. But they share ONE infrastructure module: `ct_transport.py`

**NOT** a network daemon. **A simple Python module with global singleton CtPipe.**

```
/opt/xpt_dip/src/ct_transport.py   ← SOURCE OF TRUTH (already working)
  ├─ CtPipe class (Twisted-native connection)
  ├─ load_config() (reads config.env)
  ├─ save_tokens() (persists refreshed tokens)
  └─ resolve_host() (resolves demo.ctraderapi.com vs live.ctraderapi.com)

/opt/pairs-bot/src/ct_transport.py   ← SYMLINK (or copy of xpt_dip version)
  └─ Identical to xpt_dip version

Each bot's ctrader_api.py:
  from ct_transport import CtPipe, load_config
  
  _pipe = None
  def build_client(host_env):
      global _pipe
      if _pipe is None:
          load_config()
          host = resolve_host()
          _pipe = CtPipe(host).open()
      return _pipe
```

### How It Works

1. **At startup**: `pairs_ctrader.py` calls `build_client()`, which creates a global CtPipe
2. **CtPipe.open()**: 
   - Starts Twisted reactor in background thread
   - Creates ctrader_open_api.Client
   - Registers Twisted callbacks for connection/messages/disconnect
3. **Bot calls**: `pipe.send(message)` → blocking call (Python thread blocks, reactor thread handles async)
4. **Token refresh**: Automatic in CtPipe (calls save_tokens() to persist)
5. **Multiple bots**: If they run in same container, they share the same `_pipe` singleton

### Why This Works

- **CtPipe already exists** in xpt_dip/src/ct_transport.py (no need to invent new daemon)
- **It's Twisted-native** (setConnectedCallback, message routing already integrated)
- **Thread-safe** (CtPipe owns reactor thread, bots call from main thread)
- **Simple** (no socket protocol, no JSON serialization, no network complexity)
- **Token refresh is built-in** (save_tokens() persists new tokens automatically)

### Files to Update

#### Step 1: Verify xpt_dip ct_transport.py is canonical
- Check it has load_config(), save_tokens(), CtPipe class
- Commit with message: "ARCH: ct_transport.py is canonical shared connection module"

#### Step 2: Copy ct_transport.py to pairs-bot
```bash
cp /opt/xpt_dip/src/ct_transport.py /opt/pairs-bot/src/
cd /opt/pairs-bot && git add src/ct_transport.py && git commit -m "ARCH: Import canonical ct_transport from xpt_dip"
```

#### Step 3: Update pairs-bot/src/ctrader_api.py
- Import CtPipe, load_config from ct_transport
- Rewrite build_client() to use CtPipe singleton
- Commit: "ARCH: Use canonical CtPipe instead of direct Client"

#### Step 4: Test pairs-bot startup
- Verify pairs_ctrader.py can import and start
- Verify it connects to cTrader
- Commit: "TEST: Verified pairs-bot uses shared CtPipe connection"

#### Step 5: Document in each repo
- ARCHITECTURE.md explaining the design
- Commit: "DOC: Architecture decision - shared ct_transport singleton"

## What Gets Deleted

- `/opt/pairs-bot/ct_client.py` (sync socket client - won't work)
- `/opt/xpt_dip/src/ct_daemon.py` (socket daemon - not needed)
- `/opt/xpt_dip/src/ct_daemon_client.py` (socket client - not needed)
- `ctrader_api.py` lines that created CtClient or direct Client
- All git commits related to daemon (rebase if necessary)

## What Stays / Grows

- `ct_transport.py` (CtPipe + infrastructure)
- Each bot's trading logic (pairs_ctrader.py, xpt_dip_bot.py, etc)
- Each bot's config.env (with valid credentials)
- Git history showing the decision and migration

## Rollback Plan

If this fails:
1. Revert to direct ctrader_open_api.Client (what xpt_dip currently uses)
2. Each bot maintains its own CtPipe singleton
3. Token refresh is manual (user runs refresh_token.py script)

But this won't fail because **CtPipe is already proven to work in xpt_dip**.

## Decision Records to Commit

```
commit 1: "ARCH: Establish ct_transport.py as canonical shared module"
commit 2: "ARCH: Remove failed daemon/socket experiments"
commit 3: "MIGRATION: pairs-bot uses shared CtPipe singleton via ct_transport"
commit 4: "DOC: Architecture decision - single CtPipe instance, no daemon"
```

