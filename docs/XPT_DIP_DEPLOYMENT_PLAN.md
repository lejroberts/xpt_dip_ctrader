# Hermes Deployment Plan — XPT Dip Bot on IC Markets cTrader (Shared Master Account)

**Audience:** the Hermes agent, on whichever broker and host Leon picks (see below). Execute phase by phase. Each phase
has a **Goal**, **Steps**, and a **Checkpoint** you must pass before moving on. Do not skip
checkpoints. Stop and alert Leon at any **GATE**.

**What "done" looks like:** `src/xpt_dip_bot.py` runs continuously on LXC 104, trading one
long-only platinum setup on the **shared IC Markets cTrader account (9039242, demo at IC Markets)** 24/5, alongside
the pairs bot on the same connection, restarting on failure,
attaching a stop to every order it sends, logging every decision and every observed spread, and
producing a weekly scorecard that compares live results honestly against the backtest — without
human babysitting, and never touching real funds.

**Read `XPT_DIP_KICKOFF.md` first.** Its ground rules are a constitution and override anything here
that appears to conflict with them.

---

## Where this runs

**cTrader on LXC 104, second account.** That is the plan, and it is the simplest of the options this
project has been through.

The history is worth one paragraph so nobody re-litigates it. The first plan was cTrader. It was
then rewritten for MT5, and I claimed the container could not host MT5 at all — too strong: the
package is Windows-only, but the terminal runs under Wine and `mt5linux` puts the API behind a
socket. Leon then created a **second cTrader account**, which makes all of that moot. The Open API
is a TCP socket and a protobuf schema. There is nothing to emulate.

| | cTrader on LXC 104 | MT5 on Windows | MT5 on LXC via Wine |
|---|---|---|---|
| Config | `XPT_BROKER=ctrader` | `XPT_BROKER=mt5` | `XPT_BROKER=mt5`, `MT5_TRANSPORT=bridge` |
| Process model | two systemd units | Scheduled Task at logon | three systemd units + Xvfb |
| Needs a desktop session | no | yes | no |
| Setup | `docs/CTRADER_SETUP.md` | `docs/WINDOWS_SETUP.md` | `docs/LXC_SETUP.md` |
| New failure modes | none beyond the socket | none | Xvfb, Wine, the bridge, stale bars |
| Shares the pairs bot's connection | yes, different account | no | no |

The MT5 adapters stay in the repo and stay tested — `tests/test_bot_offline.py` drives the whole bot
against a fake MT5 terminal on every run — but **do not switch broker or host on your own
initiative.** The code above `broker.py` is identical either way; there is no branch to maintain.

**The failure mode to hold in your head on cTrader** is not a stale terminal, it is the wrong
account. Two bots, one OAuth application, one socket, one token pair, two books. Read the
"Two accounts on one connection" section of `docs/CTRADER_SETUP.md` before Phase 0.

If the service was not running, say so in the weekly report rather than letting a gap read as
"no signals".

---

## GROUND RULES (non-negotiable)

Restated from the kickoff because agents drift and this is the file you will re-read:

1. **DEMO ONLY.** Demo host *and* the broker's `isLive` flag, in `ct_reader.connect()`. Not a flag.
1b. **NEVER THE PAIRS BOT'S ACCOUNT.** `CT_ACCOUNT_ID` != `CT_PAIRS_ACCOUNT_ID`. Label `XPTDIP`.
2. **LONG ONLY.** No sell-to-open on XPTUSD, ever.
3. **NO ORDER WITHOUT A STOP** — `relativeStopLoss`, in the same `ProtoOANewOrderReq`.
4. **NEVER ADD TO A POSITION.**
5. **NO PARAMETER TUNING.**
6. **NO RISK INCREASES.**
7. **SECRETS STAY IN `config.env`.** You never need to see the password.
8. **FAIL SAFE** — when unsure, DRY-RUN and escalate.

---

## Phase 0 — Prove the box, the connection and *which account*

**Goal:** everything that has to be true before a single line of this repository matters is
demonstrably true, and you have said so out loud.

**Steps**

1. Clone the repo onto LXC 104 and run `sudo ./deploy/lxc/install_ctrader.sh`. It checks outbound
   TCP to `demo.ctraderapi.com:5035` first, builds a venv, runs the whole offline suite, and refuses
   to install if it is red. It does not touch the pairs bot, its service, its venv or its config.
   (For the MT5 paths instead: `docs/WINDOWS_SETUP.md` or `deploy/lxc/setup_wine_mt5.sh`.)
2. Run the **offline** suite before touching a broker. It needs no credentials, no terminal, and no
   network:
   ```
   python -m unittest discover -s tests -v
   python src/xpt_dip.py data/pl_hourly.csv
   python tools/simulate_offline.py
   ```
   Expected, exactly: **84 tests OK**; **30 signals over 651 bars (4.6% of hours)**; and a wiring
   check reporting **entries without a stop: 0** and **sell-to-open: 0**. A different signal count
   means `src/xpt_dip.py` or the fixture was altered — **STOP and alert Leon**. Do not update the
   expected number to match what you got.
3. **Leon** copies `config.env.template` to `config.env` and fills it in. The client id, secret and
   token pair are the SAME values the pairs bot already uses. He types them himself. You do not ask
   for them, you are not told them, and you never echo the file.
4. `python src/ct_accounts.py`. Report the full list: every account the token covers, its login, and
   its demo/live flag. Then confirm with Leon which is the new one **before** setting
   `CT_ACCOUNT_ID`. If the new account is not in the list, stop — see `docs/CTRADER_SETUP.md`,
   "if the new account is not in the list"; it needs a fresh authorisation, which is Leon's to do.
5. `python src/preflight.py`. Report every line of its output verbatim, especially:
   - the **account id and login** it actually connected to, that it is not `CT_PAIRS_ACCOUNT_ID`,
     and that the broker reports `isLive=false`;
   - the **volume scale** line. This is the only check in the system that cannot be fooled by our own
     assumptions: it asks the broker what margin it will hold for a probe volume and compares that
     with what we think the volume is worth. A ratio near 1 means the units agree. Report the number,
     not just "OK";
   - the **contract size, volume step and minimum volume the broker reports for XPTUSD**. Write them
     down. Nothing in this repository is allowed to assume them — the pairs bot shipped a table
     saying gold was 100 oz and silver 5,000 when the broker said 10 and 500, and that table is the
     reason `size_lots` takes contract size as an argument;
   - the exact symbol name. Some IC Markets servers suffix it; if so, set `XPT_SYMBOL`;
   - the minimum stop distance (`slDistance`). If it is larger than a typical 1.45 × ATR stop
     (roughly $17 on platinum), the bot will refuse trades with `STOP_TOO_CLOSE` and you need to
     tell Leon before Phase 4, not after;
   - **any position on XPTUSD that is not ours.** Report it. Never touch it.
6. Confirm it survives a reboot: `systemctl is-enabled` on both units, then reboot the container
   and watch it come back. Confirm the pairs bot came back too, and that neither disturbed the
   other.

**Checkpoint:** offline suite green with the exact expected numbers; preflight clean; broker-reported
symbol metadata recorded in writing.

**GATE 0 — report all of that to Leon before running anything that connects on a schedule.**

---

## Phase 1 — The recorder (trades nothing, and cannot)

**Goal:** start accumulating the data that makes everything after this measurable — especially the
real spread.

**Steps**

1. Start `systemctl enable --now xpt-recorder`. It pulls as much H1 history as the broker will serve
   for XPTUSD, XAUUSD, XAGUSD and XPDUSD, then samples the bid/ask spread every 60 seconds.
   **Do this on day one — broker history depth only ever shrinks.**
2. Confirm by reading the code, not by trusting this document, that `recorder.py` cannot trade. It
   imports `ct_reader`, never `ct_session`, so no order-sending code is in its import graph at all —
   `tests/test_transport.py` proves that in a clean subprocess, and separately walks the parsed AST
   of every read-only module looking for order calls. It is the one process safe to leave running
   before anything else has been reviewed.
   Note it opens one connection per symbol; `--only-traded` records XPTUSD alone if four sockets is
   more than the box should hold. XPTUSD is the one GATE 1 turns on anyway.
3. The metals other than platinum are recorded and **not traded**. They keep a cross-metal question
   open for a year from now. Adding an instrument is a separate, evidence-backed decision.
4. Integrity: the recorder dedupes on bar timestamp and reports gaps. Weekend closes of about 48–50
   hours are expected and are excluded; anything else is named. A recorder that quietly stops is
   worse than none, so check `journal/recorder.log` daily.
5. After 48 hours: `python src/recorder.py --summary`.

**Checkpoint:** 48 hours of continuous H1 and per-minute spread data for XPTUSD with zero unexplained
gaps; report the **measured mean, median and p90 spread in basis points** against the assumed 11 bp,
and separately for the hours the strategy actually trades.

**GATE 1 — if the measured spread is materially worse than 11 bp, stop and tell Leon. The strategy's
entire net margin is 10 bp; it may not exist. That is a legitimate and useful outcome. Do not proceed
hoping it averages out.**

---

## Phase 2 — The bot in DRY-RUN

**Goal:** it decides correctly and proves it, without sending anything.

**Steps**

1. `python src/xpt_dip_bot.py` — no flags. DRY-RUN is the default; `--live` is the deliberate act.
   In DRY-RUN it connects, evaluates, sizes, and logs exactly what it *would* send, and
   `order_send` is never reached. `tests/test_bot_offline.py::test_dry_run_sends_nothing` asserts
   that; verify it in the log too.
2. `src/xpt_dip.py` is unchanged and must stay that way. It is pure functions — no broker,
   no clock, no I/O. If you believe it contains a bug, **report the bug; do not patch and continue.**
3. Run for a week. Every closed H1 bar writes a row to `journal/decisions.csv` with every input:
   close, the 72 h SMA now and 24 h ago, the 24 h return, the range position, the ATR, the resulting
   stop, and the observed spread. **A `BUY` row must be reproducible by hand from that row alone.**
   Pick two at random and do it by hand. Show your arithmetic.
4. Check the size the bot computes against the broker metadata from Phase 0 by hand, once:
   `lots = equity × risk_frac ÷ (stop_distance × contract_size)`, floored to `volume_step`.

**Checkpoint:** a week of DRY-RUN logs; two `BUY` decisions reproduced by hand; one size reproduced
by hand; signal count roughly in line with **~67 signals a year, about one a week**. A quiet week is
normal. Several a day is a bug — the filter is not filtering.

**GATE 2 — show Leon the DRY-RUN log, two hand-checked decisions, and the computed volumes.**

---

## Phase 3 — Demonstrate the refusals

**Goal:** it is structurally impossible to send an order that breaks a rule, and you have watched it
be impossible rather than assumed it.

**Steps**

1. `python -m unittest tests.test_risk -v`. Every refusal has a test that makes it fire:
   `NO_STOP`, `SHORT_FORBIDDEN`, `WOULD_ADD`, `SIZE_BELOW_MIN`, `STOP_TOO_CLOSE`, `DAILY_LOSS_CAP`,
   `NOTIONAL_ABSURD`, `SYMBOL_NOT_ALLOWED`, plus the ratchet and the hard-loss backstop.
   **Demonstrate them to Leon; do not assert them.** Paste the verbose output.
2. `python -m unittest tests.test_bot_ctrader tests.test_bot_offline -v` runs the *whole bot*
   against fake brokers that **raise** if an entry ever arrives without a stop, or if a sell-to-open
   is sent — once per adapter. Green there means those two things cannot happen in this codebase,
   not merely that they did not happen this time. It also means the two adapters behave identically,
   which is why there is no branch to maintain.
3. Confirm the caps are coherent with the risk fraction on the *actual* demo equity. `preflight.py`
   checks it and the bot refuses to start if it fails. If Leon changes `XPT_RISK_FRAC`, both caps
   must move with it — see the kickoff's last table note for why this is not pedantry.
4. Keep the kill switch, the heartbeat file and the restart policy. Same filenames as the pairs bot
   — `journal/STOP`, `journal/heartbeat.txt` — because muscle memory matters when something is going
   wrong at 3 a.m. Test the kill switch: create `journal/STOP`, confirm the bot closes and halts,
   delete it.
5. The units are already installed by `install_ctrader.sh`, in **DRY-RUN**. Confirm with
   `systemctl cat xpt-dip` that `ExecStart` has no `--live` on it.

**Checkpoint:** all 84 tests green with output shown; kill switch demonstrated end to end; both
units surviving a reboot in DRY-RUN, with the pairs bot unaffected.

**GATE 3 — Leon reviews the refusal test output before anything runs with `--live`.**

---

## Phase 4 — Live on DEMO

**Goal:** real fills, real spreads, honest measurement.

**Steps**

1. Add `--live` to `ExecStart` in `/etc/systemd/system/xpt-dip.service`, `daemon-reload`, restart.
   That edit is the deliberate act, and it happens only with Leon's approval at this gate. Start
   with the risk fraction Leon sets. Do not raise it. Ever.
2. Confirm on the first startup log line that it reports `LIVE-DEMO`, the correct `CT_ACCOUNT_ID`,
   and the volume-scale cross-check ratio.
3. Every trade logs to `journal/trades.csv`: entry time and price, the stop at entry and whether it
   was attached at entry, every stop modification with its timestamp, exit time, price and reason,
   and the **observed spread at entry and at exit**.
4. Weekly: `python src/xpt_dip_report.py`. Send the output as-is.

**Checkpoint:** the first live trade completes with a stop attached at entry, correct size, and a
clean journal row. Verify the stop on the broker's own ticket, in the terminal, not only in the log.

---

## What "working" and "broken" look like

Know these before you see them, so you do not misread noise as failure or failure as noise.

**Expected and normal — do not investigate, do not change anything:**

- A losing month. Nine of twenty-four backtest months lost money.
- A week with no trades. The rule fires on about 5% of hours, roughly once a week.
- A run of losses. The win rate is 38%; four losers in a row is unremarkable.
- Live results differing from the backtest. Different instrument (spot CFD vs futures), different
  fills. Note cTrader trendbar timestamps are UTC while MT5's are broker server time; the rule uses
  bar ordering only, so neither affects a decision. Do not "correct" either.

**Genuinely broken — halt and escalate:**

- Any order sent without a stop attached. (Should be impossible. If it happens, halt and find out
  how, because the whole safety argument rests on it.)
- Any position that was added to.
- Any short on XPTUSD.
- Bot position state disagreeing with the broker's reconcile.
- **Any order carrying the label `PAIRSZ`, or any of ours appearing on the pairs bot's account.**
  That is the two books touching, and it is the most expensive thing that can go wrong here.
- More than ~3 signals a day for several days running (the filter is not filtering).
- Heartbeat stale more than 10 minutes while the market is open.
- `no spot quote` or `last quote is Ns old` persisting for more than a couple of minutes during
  market hours — the socket is half-open. The bot refuses to act on a stale quote, which means it
  silently stops trading; that is safe but it is not working.
- Measured spread persistently above ~15 bp (the edge is gone; say so).
- `SIZE_BELOW_MIN` or `STOP_TOO_CLOSE` firing repeatedly — the account is too small for the
  instrument, or the broker's stop distance is incompatible with the strategy. Both are Leon's
  decisions, not yours to work around.

**Ambiguous — log, keep running, report weekly:**

- Drawdown beyond −1,075 bp, the backtest maximum. Worth flagging, not worth stopping over alone.
- Live net bp materially below backtest after 30+ trades. Report the number plainly; the decision is
  Leon's.
- Terminal disconnects and reconnects. The bot reconnects rather than dying; count them and report.

---

## Things you will be tempted to do. Don't.

Written down because these are the specific ways this project goes wrong, not generic caution.

1. **Tuning a parameter because a nearby value backtests better.** The whole argument for this rule
   is that it is *flat* across the parameter grid. Optimising to a peak destroys the only evidence
   we have.
2. **Adding a short side "for symmetry."** Tested three ways, no edge, real money lost. It is not an
   omission.
3. **Trading gold, silver or palladium because the recorder is already collecting them.** Everything
   here is scoped to platinum because that is where the evidence is. Add instruments after a year of
   live record, not before.
4. **Using Yahoo or any external feed for live decisions.** The backtest used PL=F futures because
   that was all the research environment could reach. The bot uses the broker's own XPTUSD, the
   instrument it actually trades. Never mix them in a live decision path.
5. **Hardcoding the contract size or the volume scale** because reading it is one more call. See
   Phase 0, step 5, and note that the broker margin cross-check is the only thing that can catch you.
5b. **Pointing this at the pairs bot's account "just to test".** There is no version of that which
   is safe, and the bot will refuse anyway.
6. **"Improving" the exit.** The trailing stop is frozen. It reproduces the observed hold time and
   payoff, and on its own — with no entry filter — it *loses* 10.9 bp a trade. It is not the edge,
   and making it cleverer is untested change.
7. **Restarting into a fresh state while a position is open.** The bot reconciles from
   `positions_get()` and recovers the entry bar from `position.time` for exactly this reason. Never
   let it act on `state.json` alone.
8. **Lowering `XPT_MAX_POSITION_LOSS` to "be safer".** It is a backstop, not a stop. Below one
   stop-out it silently becomes the strategy's exit. The bot refuses to start if you do this; do not
   route around the refusal.
9. **Reporting the backtest numbers as though they were live results.** They are a hypothesis.
   Report what actually happened.

---

## File map

```
src/xpt_dip.py            the rule. Pure functions. FROZEN — do not edit.
src/risk.py               the refusals. No broker import at all, on purpose.
src/broker.py             the adapter contract and the factory.
src/ct_transport.py       Twisted reactor on a thread, behind a blocking facade.
src/ct_reader.py          cTrader connect, demo + account guards, bars, quotes. Read-only.
src/ct_session.py         cTrader orders. The trading half.
src/ct_accounts.py        list the accounts this token covers. Run before setting CT_ACCOUNT_ID.
src/mt5_transport.py      MT5: native or Wine-bridge.
src/mt5_reader.py         MT5 read-only.
src/mt5_session.py        MT5 orders.
src/xpt_dip_bot.py        the bot: H1 loop, one position, entry with stop, ratchet, exit.
src/recorder.py           H1 bars + observed spread -> disk. No order path, either broker.
src/preflight.py          one screen of GO/NO-GO. Sends nothing.
src/xpt_dip_report.py     weekly scorecard against measured costs.

tests/test_xpt_dip.py     the rule is unedited: 30 signals over 651 bars.
tests/test_risk.py        every refusal fires.
tests/fake_mt5.py         a strict stand-in terminal — raises on a stopless entry.
tests/test_bot_offline.py the whole bot over the fixture against a fake MT5 terminal.
tests/test_bot_ctrader.py the same, against a fake cTrader account. Both must agree.
tests/test_transport.py   transport selection, and the recorder's isolation, proved not promised.
tools/simulate_offline.py the same harness as a one-command wiring check.

data/pl_hourly.csv        verification fixture — 30 signals over 651 bars.
config.env.template       copy to config.env and fill in. Never committed.
deploy/lxc/install_ctrader.sh  LXC 104, cTrader: venv, offline tests, two systemd units.
deploy/lxc/setup_wine_mt5.sh   LXC 104, MT5 under Wine. Only for the MT5 path.
deploy/install_tasks.ps1       Windows, MT5: Scheduled Tasks at logon, DRY-RUN by default.
deploy/run_bot.bat             Windows: manual start.
journal/                  logs, heartbeat, STOP switch, decisions.csv, trades.csv.
```

---

## One last thing

The honest expected value of this project is **information**, not profit. It is roughly 67 trades a
year with a net t-statistic of 0.70, on a demo account, on a machine that has to be switched on. A
year of clean live record with measured spreads either turns this into something Leon can size
properly, or kills it with evidence. Both are worth having. Neither happens if you tune it.
