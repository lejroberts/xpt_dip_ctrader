# Hermes Deployment Plan — XPT Dip Bot (full-time, DEMO)

**Audience:** the Hermes agent (Claude backend) running Leon's LXC container. Execute phase by phase.
Each phase has a **Goal**, **Steps**, and a **Checkpoint** you must pass before moving on. Do not skip
checkpoints. Stop and alert Leon at any **GATE**.

**What "done" looks like:** `xpt_dip_ctrader.py` runs as a persistent service on the existing
container, trading one long-only platinum setup on the IC Markets **cTrader DEMO** account 24/5,
auto-restarting on failure, attaching a stop to every order it sends, logging every decision and every
observed spread, and producing a weekly scorecard that compares live results honestly against the
backtest — without human babysitting, and never touching real funds.

**Read `XPT_DIP_KICKOFF.md` first.** Its ground rules are a constitution and override anything here
that appears to conflict with them.

---

## GROUND RULES (non-negotiable)

Restated from the kickoff because agents drift and this is the file you will re-read:

1. **DEMO ONLY.** `CT_HOST=demo`, enforced in code, asserted at startup.
2. **LONG ONLY.** No sell-to-open on XPTUSD, ever.
3. **NO ORDER WITHOUT A STOP** in the same request.
4. **NEVER ADD TO A POSITION.**
5. **NO PARAMETER TUNING.**
6. **NO RISK INCREASES.**
7. **SECRETS STAY IN `config.env`.**
8. **FAIL SAFE** — when unsure, DRY-RUN and escalate.

---

## Phase 0 — Recover and secure what is already running

**Goal:** you are working from the code that is actually on the box, not the stale backup.

**Steps**
1. Copy `/opt/pairs` off the container. The backup Leon holds (`pairs-bot-full-backup.tar.gz`,
   5 Aug 2026) **predates the working execution layer** — both `pairs_ctrader.py` and
   `pairs_ctrader_phase2.py` in it still carry `TODO Phase 3` where the orders go, yet real fills
   reached the broker on 6–8 August. The shipped order code exists only on the container.
2. Put it in git (exclude `.venv`, `journal/`, `config.env`) and tag that commit as the known-good
   baseline before you change a line.
3. Answer two questions from the recovered code and report both:
   - How does `volume_for()` actually compute size? It must read `lotSize` / `minVolume` / `stepVolume`
     from `ProtoOASymbolById`. The hardcoded table in `pairs_size.py` says gold 100 oz and silver
     5,000; **the broker reports 10 and 500**. If the live code uses the hardcoded table anywhere,
     that is a defect — report it, do not silently fix it.
   - Does `open_spread()` attach a stop when it sends? (Expected answer: no. The pairs bot never
     carried stops. You will not copy that behaviour.)
4. Confirm one token-refresh cycle has actually completed. The mechanism is written and looks right but
   has not been proven over 20 days. Force one and watch `config.env` change.

**Checkpoint:** git repo exists with the running code, both questions answered in writing, one refresh
observed.

**GATE 0 — tell Leon what you found before building anything.**

---

## Phase 1 — The recorder (trades nothing, and cannot)

**Goal:** start accumulating the data that makes everything after this measurable — especially the
real spread.

**Steps**
1. Lift the session layer out of the recovered `pairs_ctrader.py` into `ct_session.py`, unchanged:
   `build_client()`, application auth → account auth → `ProtoOASymbolsListReq`, the token refresh
   timer and `save_tokens()`, the disconnect handler. Do not rewrite it. It works.
2. Write `recorder.py`. It subscribes to and appends:
   - **H1 and M5 trendbars** for `XPTUSD` — decode with `close = (low + deltaClose) / 100000`, the same
     arithmetic already in `_fetch_trendbars`.
   - **Spot ticks** for `XPTUSD`, from which you write the **observed bid/ask spread** once a minute.
     This is the single most valuable field in the file. Nothing currently captures it, and the entire
     net margin of the strategy is 10 bp against an assumed 11 bp cost.
   - Also record H1 for `XAUUSD`, `XAGUSD`, `XPDUSD`. Cheap, and it keeps a cross-metal question open
     for later. **Do not trade them.**
3. Backfill on first run: request historical H1 trendbars in chunks as far back as the broker will
   serve. Do this on day one — history depth only shrinks.
4. Integrity: dedupe on bar timestamp, log any gap longer than one bar, assert the expected row count
   at end of day and write the result to the journal. A recorder that quietly stops is worse than none.
5. **`recorder.py` must not import the order API.** Not behind a flag, not behind a config switch. It
   has no code path to placing an order.

**Checkpoint:** 48 hours of continuous H1, M5 and spread data for XPTUSD with zero unexplained gaps;
end-of-day row-count assertion passing; report the **measured mean and median spread in basis points**
against the assumed 11 bp.

**GATE 1 — if the measured spread is materially worse than 11 bp, stop and tell Leon. The strategy's
margin may not exist. That is a legitimate and useful outcome; do not proceed hoping it averages out.**

---

## Phase 2 — Wire the rule in DRY-RUN

**Goal:** the bot decides correctly and proves it, without sending anything.

**Steps**
1. Drop `xpt_dip.py` in unchanged (it is in the project `src/`). It is pure functions — no broker
   dependency, no clock, no I/O. Do not edit it. If you believe it contains a bug, report the bug;
   do not patch and continue.
2. Verify it against the shipped fixture first, offline:
   `python xpt_dip.py data/pl_hourly.csv`
   **Expected: 30 signals over 651 bars (4.6% of hours).** If you get a materially different count, the
   module or the fixture has been altered — STOP and alert Leon.
3. Write `xpt_dip_ctrader.py` on top of `ct_session.py`:
   - Maintain a rolling buffer of **at least 130 H1 bars** (warm-up is 106: 72 for the trend SMA, 24 for
     the slope comparison, 24 for the dip range and ATR, plus margin).
   - Wake shortly after each **H1 close** — reuse the existing bar-alignment logic, change the period.
   - Call `evaluate(bars)`. On `BUY`, log the decision with every input: close, the 72 h SMA now and
     24 h ago, the 24 h return, the range position, the ATR, and the resulting stop.
   - One position at a time. If a position is open, evaluate only the exit.
   - Reconcile position state from `ProtoOAReconcileRes` filtered on your own label (use a new label,
     e.g. `XPTDIP` — do not reuse `PAIRSZ`).
4. Run for a week in DRY-RUN. Log every signal and shadow-track what it would have made.

**Checkpoint:** a week of DRY-RUN logs; every `BUY` decision reproducible by hand from the logged
inputs; shadow trade count roughly in line with ~67 signals/year (about one a week — a quiet week is
normal, several a day is a bug).

**GATE 2 — show Leon the DRY-RUN log and the computed volumes before going further.**

---

## Phase 3 — The risk wrapper

**Goal:** it becomes structurally impossible to send an order that breaks a rule.

**Steps**
1. Write `risk.py`. Every order — from this bot or anything else later — passes through it. It
   **refuses**, it does not warn:
   - **No stop, no order.** The `relativeStopLoss` field must be populated on the entry request itself.
   - **Size from the stop:** `lots = equity × risk_frac ÷ (stop_distance × contract_oz)`, floored to
     `stepVolume`, rejected below `minVolume`. `contract_oz` comes from `ProtoOASymbolById` **every
     time** — never from a table in a file.
   - **Hard per-position maximum loss** in dollars, independent of the stop, checked every tick against
     floating P&L. If the stop is missed, gapped or removed, this still closes the position.
   - **Refuse any order that increases a position with negative floating P&L.** No override.
   - **Refuse any sell-to-open on XPTUSD.**
2. Keep the existing daily loss cap unchanged. It fired at −$305.94 on 7 August and stopped the pairs
   bot at −4.4% instead of something worse. It is the only control in this account that has ever
   worked as designed.
3. Keep `journal/STOP`, the heartbeat file, and the systemd unit with `Restart=always`. Same filenames
   — muscle memory matters when something is going wrong.

**Checkpoint:** unit tests proving each of the five refusals fires. Demonstrate them; do not assert
them.

**GATE 3 — Leon reviews the refusal tests before `--live`.**

---

## Phase 4 — Live on DEMO

**Goal:** real fills, real spreads, honest measurement.

**Steps**
1. Start with the risk fraction Leon sets. Do not raise it. Ever.
2. Run `--live` on the **demo** account under systemd. Assert `CT_HOST=demo` and the account ID at
   startup and refuse to start otherwise.
3. Log for every trade: entry time and price, stop at entry, every stop modification with its
   timestamp, exit time, price and reason, and the **observed spread at entry and exit**.
4. Weekly scorecard (`xpt_dip_report.py`): trade count, gross bp, net bp using the *measured* spread,
   win rate, current drawdown, median hold, and the count of trades where the stop was attached at
   entry (must be 100%).

**Checkpoint:** first live trade completes with a stop attached at entry, correct size, and a clean
journal entry.

---

## What "working" and "broken" look like

Know these before you see them, so you do not misread noise as failure or failure as noise.

**Expected and normal — do not investigate, do not change anything:**
- A losing month. Nine of twenty-four backtest months lost money.
- A week with no trades. The rule fires on about 5% of hours, roughly once a week.
- A run of losses. The win rate is 38%; four losers in a row is unremarkable.
- Live results differing from the backtest. Different instrument (spot CFD vs futures), different fills.

**Genuinely broken — halt and escalate:**
- Any order sent without a stop attached.
- Any position that was added to.
- Any short on XPTUSD.
- Bot position state disagreeing with broker reconcile.
- More than ~3 signals a day for several days running (the filter is not filtering).
- Heartbeat stale more than 10 minutes.
- Measured spread persistently above ~15 bp (the edge is gone; say so).

**Ambiguous — log, keep running, report weekly:**
- Drawdown beyond −1,075 bp, the backtest maximum. Worth flagging, not worth stopping over on its own.
- Live net bp materially below backtest after 30+ trades. Report the number plainly; the decision is
  Leon's.

---

## Things you will be tempted to do. Don't.

Written down because these are the specific ways this project goes wrong, not generic caution.

1. **Tuning a parameter because a nearby value backtests better.** The whole argument for this rule is
   that it is *flat* across the parameter grid. Optimising to a peak destroys the only evidence we have.
2. **Adding a short side "for symmetry."** Tested three ways, no edge, real money lost. It is not an
   omission.
3. **Trading gold, silver or palladium because the data is right there.** Everything here is scoped to
   platinum because that is where the evidence is. Add instruments after a year of live record, not
   before.
4. **Using Yahoo or any external feed for live decisions.** The backtest used PL=F futures because that
   was all the research environment could reach. The bot uses **cTrader XPTUSD**, the instrument it
   actually trades. Never mix them in a live decision path.
5. **Copying `volume_for()` from the pairs bot without checking it.** See Phase 0.
6. **"Improving" the exit.** The trailing stop is frozen. It reproduces the observed hold time and
   payoff, and on its own — with no entry filter — it *loses* 10.9 bp a trade. It is not the edge and
   making it cleverer is untested change.
7. **Restarting into a fresh state while a position is open.** Always reconcile from the broker first.
8. **Reporting the backtest numbers as though they were live results.** They are a hypothesis. Report
   what actually happened.

---

## File map

```
ct_session.py            cTrader connection, auth, token refresh, symbol metadata  (lifted, unchanged)
recorder.py              H1/M5 bars + observed spread → disk. No order API import.
xpt_dip.py               the rule. Pure functions. FROZEN — do not edit.
risk.py                  the five refusals. Every order passes through.
xpt_dip_ctrader.py       the bot: H1 loop, one position, entry with stop, ratchet, exit.
xpt_dip_report.py        weekly scorecard against measured costs.
data/pl_hourly.csv       verification fixture — 30 signals over 651 bars.
journal/                 logs, heartbeat, STOP switch, trade CSV, spread log.
deploy/xpt-dip.service   systemd, Restart=always  (copy of pairs-bot.service, new ExecStart)
```

---

## One last thing

The honest expected value of this project is **information**, not profit. It is 67 trades a year with a
net t-statistic of 0.70 on a demo account. A year of clean live record with measured spreads either
turns this into something Leon can size properly, or kills it with evidence. Both are worth having.
Neither happens if you tune it.
