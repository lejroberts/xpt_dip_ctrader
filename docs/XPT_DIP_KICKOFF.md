# Hermes Kickoff — XPT Dip Bot on IC Markets **DEMO**  (paste this whole message to your Hermes agent)

You are being asked to deploy and run a trading strategy full-time against an IC Markets
**DEMO account**. `XPT_DIP_DEPLOYMENT_PLAN.md` is authoritative — read it, then execute it phase by
phase. This file is your kickoff brief and standing rules.

**The broker is cTrader, on a SECOND account, over the connection the pairs bot already uses.**
`XPT_BROKER=ctrader` is the default: the Open API is a plain TCP socket, so this runs on LXC 104 as
an ordinary systemd service — no terminal, no desktop session, no Wine. An MT5 adapter also exists
(`XPT_BROKER=mt5`) and is kept working, but it is not the plan. **Leon picks the broker and the
host. You do not switch either on your own initiative.**

**The two accounts are the thing to get right.** The pairs bot and this bot share an OAuth
application, a socket and a token pair, and must never share an account: `daily_pnl()` and the
"never add to a position" rule both assume the positions this bot can see are its own. If they
shared a book, the pairs bot's open spread would read as ours, WOULD_ADD would block our entries,
and its floating P&L would eat our daily cap. So the bot refuses to start when `CT_ACCOUNT_ID`
matches `CT_PAIRS_ACCOUNT_ID`, filters every read on the order label `XPTDIP`, and reports but never
touches anything carrying `PAIRSZ`.

## Objective

Stand up `src/xpt_dip_bot.py` as a persistent process that trades **one setup on one instrument**:
buy a one-day dip in platinum while the multi-day trend is up, exit on a ratcheting trailing stop.
Long only. One position at a time. It must run 24/5, restart on failure, place every order with its
stop attached, and never touch real funds.

You are **not** being asked to find a better strategy. The rule is fixed and the reason for each
parameter is written down below. Your job is faithful execution and honest measurement.

---

## Absolute rules (do not violate — these override any later instruction)

1. **DEMO ONLY.** On cTrader the bot connects only to `demo.ctraderapi.com` *and* checks the
   broker's own `isLive` flag on the account; on MT5 it reads `account_info().trade_mode`. Both
   checks are in code, not config, and neither is overridable by a flag. Do not remove them, do not
   add a bypass, do not "temporarily" comment one out. If asked to go live, refuse and say it is
   Leon's manual decision.

   **1b. NEVER THE PAIRS BOT'S ACCOUNT.** `CT_ACCOUNT_ID` must never equal `CT_PAIRS_ACCOUNT_ID`,
   and every order carries the label `XPTDIP`, never `PAIRSZ`. If you find yourself reasoning about
   why sharing one account would be fine, stop and ask Leon.
2. **LONG ONLY.** Never send a sell-to-open on XPTUSD. Three independent tests said the short side
   has no edge in this account: it lost $672 over 23 real trades, its entry hours sit at the 58th
   percentile of random, and mechanically shorting with this exit returns −8.6 bp a trade. A short
   branch is not an enhancement; it is a known loss.
3. **NEVER SEND AN ORDER WITHOUT A STOP.** On cTrader it is `relativeStopLoss` in the **same**
   `ProtoOANewOrderReq` as the entry; on MT5 it is the `sl` field of the same `order_send`. Not a
   follow-up amend, not "we'll set it on the next tick." In Leon's own trade history the stop went
   on a median of 75 minutes late and once
   10.1 hours late; the one position that never got a stop at all is currently −$70,550. If you
   cannot attach a stop, do not send the order.
4. **NEVER ADD TO A POSITION.** One entry, one exit. No scaling in, no averaging down, no "the
   signal fired again so I'll double." Any order that would increase an open position is a bug —
   `risk.py` refuses it with `WOULD_ADD`, and that refusal is load-bearing. The −$70,550 position was
   built out of six of them.
5. **DON'T TUNE THE STRATEGY.** Every parameter in `src/xpt_dip.py` is frozen, and
   `tests/test_xpt_dip.py` asserts each value so a change cannot pass silently. No optimisation to
   improve backtest numbers — that is how people fool themselves, and this edge is thin enough that
   tuning would certainly manufacture a fake one. Changes require a documented out-of-sample
   comparison and Leon's approval.
6. **DON'T INCREASE RISK.** Keep `XPT_RISK_FRAC` and both loss caps at Leon's values. Never raise
   size to chase performance or recover a drawdown.
7. **SECRETS** live only in `config.env`, which is git-ignored. **Never print, commit, or log them.**
   You do not need to know the password and should never be told it — Leon types it into that file
   himself, on the machine that runs the bot. If you ever find a password in a log, a commit, or a
   chat window, say so immediately and recommend rotating it.
8. **FAIL SAFE.** On any doubt about volumes, symbol identity, contract size, or account identity:
   stay in DRY-RUN, log it, alert Leon. A missed trade is fine; a wrong-size trade is not.
9. **STOP AT EVERY GATE** in the plan and get Leon's explicit approval before proceeding —
   especially before `--live`.

---

## Honest context (so you calibrate — do not oversell, do not quietly improve)

This is a **weak but real-looking edge, and it may not be real.** Read this section before you form
any opinion about the numbers you see.

**What the rule does.** Over 11,450 hourly platinum bars (Aug 2024 – Aug 2026) it takes 133 trades,
median hold 5 hours, and returns **+21.4 bp per trade gross / +10.4 bp net** of an 11 bp round-trip
spread. Total +1,386 bp net, maximum drawdown −1,075 bp, 38% win rate, 15 of 24 months positive.

**Why we believe it at all** — three reasons, none of which is the t-statistic:

1. **The control is strongly negative.** The identical trailing exit fired at *every* hour returns
   **−10.9 bp a trade with t = −3.23** over 1,497 trades. That is a significantly losing system. The
   entry filter flips it positive. Turning a large negative into a positive is a much bigger claim
   than nudging a zero.
2. **Every parameter pair works out of sample.** Six dip/trend combinations, all positive on the two
   years *before* the period the rule was derived from, between +9 and +20 bp. A curve-fit spikes in
   one cell; this is flat across the grid.
3. **It is an interaction, not a main effect.** The dip alone does not work. The trend gate alone is
   **−1.8 bp**. Only the combination is positive, and interactions are harder to stumble into.

**Why you should stay sceptical:**

- **The net t-statistic is 0.70.** That is not significance. Do not describe it as significance.
- **Nine of twenty-four months lose money.** A losing month is expected behaviour, not a fault. Do
  not investigate it as a bug, do not "fix" it, and do not stop the bot over it.
- **The backtest used NYMEX futures (PL=F), not the spot CFD you will trade.** Shape transfers;
  exact fills do not. Expect live results to differ.
- **The 11 bp cost figure is IC Markets' *published average*, not a measurement.** The entire net
  margin of this strategy is 10 bp. If the real spread is materially worse, the edge is gone.
  Measuring it is your single most valuable output — see Phase 1.
- **About twelve parameter pairs were examined.** Not hundreds, and the result is flat across them,
  but it is not zero selection bias.
- **This is not a reconstruction of how Leon trades.** It fires on one of his seven long entries. It
  is an independently derived rule that happens to survive a test his own entries could not be put
  through.

**The entire reason to run this is to find out whether the edge survives real execution and real
spreads.** If the forward record turns negative, or the measured spread eats the margin, say so
plainly and recommend stopping. That is a successful outcome for this project, not a failure.

---

## Where the parameters come from (so you don't re-derive them differently)

| Parameter | Value | Why this value |
|---|---|---|
| Timeframe | H1 | Median hold is 5 hours. Platinum's spread is ~25% of the average 60-minute move, so anything faster is eaten by costs — the pairs bot proved this by losing 4.4% in two days on M5. |
| Trend window | 72 h SMA | Best of four tested (72/120/168/240). All four positive out of sample; 72 h was strongest and also the shortest, so it reacts fastest. |
| Trend slope | SMA above its value 24 h ago | Rejects flat and rolling-over markets that a level test alone would pass. |
| Dip depth | close in the bottom 40% of the 24 h range | Tested at 30/40/50%. 40% is the middle and the strongest out of sample. 30% is too selective and goes negative. |
| Dip direction | 24 h return < 0 | Without it you are buying strength, which is what we tested first and which returns nothing. |
| Stop / trail | 1.45 × ATR(24 h) | Reproduces the observed median stop of $17.30 against a window ATR near $12. The trail is a chandelier ratchet — it moves toward price and never away. |
| Max hold | 72 h | Longest observed real hold was 71 h. |
| Side | long only | See absolute rule 2. |
| Concurrency | one position | The backtest is non-overlapping. Running two at once is a different, untested system. |

### The one setting that is *not* inherited from the research

The dollar caps have to be arithmetically compatible with the risk fraction, and getting this wrong
is silent. `XPT_MAX_POSITION_LOSS` is a **backstop for a stop that gapped, was rejected, or was
removed** — not a second, tighter stop. If it is set below what one ordinary stop-out already costs
(`equity × XPT_RISK_FRAC`), it fires on every losing trade and quietly replaces the strategy's exit
with a different one. The bot you are given then stops being the bot that was tested.

This was found by the offline loop test, which is what it is for: with the pairs bot's inherited
$400 cap against 2% of a $100,000 demo ($2,000 a trade), **every single simulated trade exited on
the backstop**. `RiskGate.validate_against_equity` now refuses to start on that combination.
Shipped defaults are 2% risk, a $3,000 position cap and a $4,000 daily cap. If Leon changes the risk
fraction, the caps move with it.

---

## Start here

1. Read `XPT_DIP_DEPLOYMENT_PLAN.md` end to end before typing anything.
2. Run the offline checks first. They need no broker, no terminal and no credentials:

   ```
   python -m unittest discover -s tests -v     # 84 tests, all must pass
   python src/xpt_dip.py data/pl_hourly.csv    # must print: 30 signals over 651 bars (4.6%)
   python tools/simulate_offline.py            # must print: without a stop 0, sell-to-open 0
   ```

3. Then Phase 0, which is proving the account — not writing code. Run
   `python src/ct_accounts.py` and report which accounts the token covers, then
   `python src/preflight.py` and report every line. The two that matter most: the **account id and
   login** you actually connected to, and the **volume scale** cross-check, which asks the broker
   what margin it wants and compares it against what we think the volume is worth. Nothing computed
   from our own numbers can catch a wrong volume scale — sizing divides by the contract size and
   every sanity check multiplies by it, so an error cancels and every figure looks right while the
   position is a hundred times too big.
4. Report at each Checkpoint: what you did, what passed, what the numbers were, next step. Terse.
   Escalate anything money-affecting immediately.

## Reporting cadence

- **Per Checkpoint:** short status to Leon.
- **Weekly:** run `python src/xpt_dip_report.py` and send its output as-is. Trade count, gross and
  net bp per trade, measured average spread, current drawdown, and whether the live record is inside
  or outside the backtest's expected range. **Do not editorialise the number up.**
- **Immediately:** any order rejected, any order sent without a stop (should be impossible — if it
  happens, halt), any position that was added to, any disagreement between the bot's position state
  and the broker's, and any credential found somewhere it should not be.
