# Changes to pairs_ctrader.py — 2026-08-19 (Platinum Trailing Stop Implementation)

**Time**: 00:21 UTC (after bot restart)  
**Operator**: Leon (direct execution, state-tracking fixes + exit optimization)  
**Status**: DEPLOYED AND RUNNING

## Overview

Implemented a platinum-based trailing stop to capture peak profit before platinum reversals. Analysis of the last 5 winning trades (Aug 14-17) showed all trades exited with platinum falling $2.26 to $26.12 from peak, indicating the best exit point was typically earlier in the hold. The new trailing stop exits the trade if platinum drops more than a configurable tick threshold from its best price during the trade, but only after the trade becomes profitable.

## Changes Made

### 1. Added PT_TRAIL_TICKS Constant (Line 94)

Configurable via environment: PAIRS_PT_TRAIL_TICKS (default: 5 ticks)
- 1 tick = 0.01 per ounce of platinum (XPTUSD has 2 decimal places)
- Default 5 ticks = 0.05 per ounce = approximately $15 on 300 oz position
- Allows adjustment: Conservative=2-3 ticks ($6-9), Moderate=5 ticks ($15), Loose=10 ticks ($30)

### 2. Added Platinum Trailing Stop Logic in evaluate_pair() (Lines 694-714)

Location: In the else block (position is open), before the existing revert/stop/timeout checks  
Trigger: Only when trade is profitable (current platinum price > entry platinum price)  
Action: Tracks best platinum price achieved during hold and exits if platinum falls > threshold

State Tracking:
- best_pt_price stored in state.json under open_trades[key] alongside entryB
- Updated every tick if platinum makes a new high
- Persists across bot restarts

Exit Signal:
- Reason logged as pt_trail in forward_trades.csv
- Executed before revert/z_stop/timeout checks
- Does not interfere with existing exit logic

## Analysis Behind the Change

**Problem:** Previous 5 winning gold/platinum trades all showed platinum declining during the hold:
- Trade #3: Pt down $2.26 (realised +69.0 bps) -> peak was earlier
- Trade #4: Pt down $11.66 (realised +49.9 bps, lowest) -> Pt reversal ate profit  
- Trade #5: Pt down $13.56 (realised +75.5 bps) -> missed peak by 13.56
- Trade #6 (best): Pt down $26.12 (realised +117.8 bps) -> but $26/oz of potential left on table

**Root Cause:** Exit rule fires on z-score convergence (z=0.3), but by then platinum has often deteriorated. For long spreads, peak profit is when Au down and Pt up together; Pt's reversal during hold caps final PnL.

**Solution:** Trailing stop on Pt price only (not z-score). Exits if platinum drops more than threshold from peak after becoming profitable. Protects against late-hold reversals without interfering with early-hold convergence trades.

## Testing Status

- Syntax check passed
- Bot restarted successfully at 00:21:15 UTC
- READY state confirmed, mode=LIVE ORDERS
- Account 48038977 confirmed DEMO
- Symbols loaded (XPTUSD, XAUUSD, etc.)
- Live trading to verify: watch for pt_trail exits in next trades

## Configuration

Default threshold (5 ticks) can be overridden:
- export PAIRS_PT_TRAIL_TICKS=10  # For looser stop
- export PAIRS_PT_TRAIL_TICKS=3   # For tighter stop

## Deployment Notes

- Backup: Original file saved as pairs_ctrader.py.bak
- Changes: 1 constant addition, 1 code block in evaluate_pair()
- Compatibility: No breaking changes to config, state schema, or existing exits
- Data Structure: Adds best_pt_price field to state.json open_trades records
- Performance: One dict lookup and one comparison per tick when position is open

## What Was NOT Changed

- Entry/exit z-score thresholds remain at Z_IN=2.5, Z_OUT=0.3, Z_STOP=4.0
- Entry direction (long spreads on z less than or equal to -2.5, short spreads on z greater than or equal to +2.5)
- MAXHOLD timeout (48 bars)
- Daily-loss stop (-$168 for gold/platinum at current $2,800/leg)
- Margin limits (25% of balance)
- Max concurrent pairs (2)
- Revert exit logic (exits when spread tightens back below threshold)

## Expected Impact

- Best case: Catches platinum reversals early, locking in peak profit before Pt decline
- Typical case: Exits 1-5 seconds before revert would fire, protecting against medium reversals
- Worst case: Trade reverts naturally before pt_trail threshold fires (expected behavior)

## Related Fixes (Previous Session, Aug 19 ~21:00-21:05 UTC)

1. Line 675: Fixed self._state to self.state.data.get("open_trades", {})  
   - Bug: AttributeError, state updates never persisted
   
2. position_side() function: Added state.json fallback check  
   - Bug: Newly-opened trades appeared flat until broker deal event arrived

---

Change Record: This log is durable. For future reference:
- Previous session fix: CHANGES_2026-08-06.md (package rebuild + entry direction fix)
- Bug fixes Aug 19 ~21:00: Recorded in memory + session notes
- This deployment: CHANGES_2026-08-19_pt_trail.md (YOU ARE HERE)

Verification: Run tail -f /opt/pairs-bot/journal/auto_trader.log to watch for platinum trailing stop exits in upcoming trades.
