# cTrader setup — the second account, on LXC 104

This is the recommended path, and it is the simplest of the three. The cTrader
Open API is a TCP socket and a protobuf schema: no terminal, no desktop session,
no Wine, no Windows box that has to stay logged in. The pairs bot has been
running on exactly this connection since August. This bot reuses it — same OAuth
application, same socket, same token pair — on a **different trading account**.

```
    LXC 104
    ├── pairs bot      ──┐
    │   label PAIRSZ     │
    │   account A        ├── demo.ctraderapi.com:5035
    │                    │
    └── xpt dip bot    ──┘
        label XPTDIP
        account B          <- the new one
```

## Two accounts on one connection

That shared connection is the thing to get right, so it is checked in three
places rather than trusted once.

**`CT_ACCOUNT_ID` must be set explicitly.** There is no "use the first account in
the list" fallback and there will not be one. Picking an account on your behalf
is precisely how a bot ends up trading the wrong book, and the failure is silent
until the statement arrives.

**It must differ from `CT_PAIRS_ACCOUNT_ID`.** If the two match, the bot refuses
to start. This matters more than it sounds: `daily_pnl()` and the "never add to
a position" rule both assume the positions this bot can see are its own. Two
strategies sharing one account would break both — the pairs bot's open spread
would read as *our* position, and the WOULD_ADD refusal would block our entries
while its floating P&L ate our daily cap.

**Every read is filtered on the order label.** Ours is `XPTDIP`; the pairs bot's
is `PAIRSZ`. Anything else on the symbol is reported by `preflight.py` and
`foreign_positions()`, and never touched.

## Finding the new account's id

```bash
python src/ct_accounts.py
```

It authenticates the application, asks for the account list, and prints every
account the token covers with its live/demo flag, marking the pairs bot's and
flagging anything live. Then it tells you what to paste into `config.env`.

**If the new account is not in the list**, the token predates it or it sits under
a different cTrader ID. cTrader access tokens are granted per cTrader ID across
the accounts it owned at authorisation time, so:

- Same cTrader ID, account created afterwards → re-run the OAuth authorisation
  for the application and accept the account list again. The new token covers
  both accounts and the pairs bot keeps working with it.
- Different cTrader ID → it needs its own `CT_ACCESS_TOKEN` / `CT_REFRESH_TOKEN`.
  Put those in *this* bot's `config.env` and leave the pairs bot's alone. The
  client id and secret are still shared; only the token pair differs.

Either way, do not overwrite the pairs bot's `config.env`.

## Install

```bash
sudo ./deploy/lxc/install_ctrader.sh
```

It checks outbound TCP to `demo.ctraderapi.com:5035` before anything else — the
bot's only network dependency, and the same one the pairs bot already needs —
creates a venv, runs the whole offline test suite, and refuses to install if it
is red. It does not touch the pairs bot, its service, its venv or its config.

Then fill in `config.env`. `CT_CLIENT_ID`, `CT_CLIENT_SECRET`, `CT_ACCESS_TOKEN`
and `CT_REFRESH_TOKEN` are copied from the pairs bot; `CT_ACCOUNT_ID` is the new
account; `CT_PAIRS_ACCOUNT_ID` is the old one.

**The secrets go in that file, typed by you.** They are not needed in a chat
window, a ticket, a commit or a screenshot. The file is git-ignored and chmod
600, and nothing in the code prints or logs it — including `save_tokens()`, which
rewrites the two token lines after a refresh and logs only that it happened.

## Preflight

```bash
python src/preflight.py
```

Read every line, but three of them are the point of the exercise:

**account** — the id, the login, and the broker name. Check this against the
IC Markets client area. It should be the new account, and it should not be the
pairs bot's.

**volume scale** — the check that cannot be fooled. cTrader denominates volume in
hundredths of an ounce, MT5 in lots, and getting that wrong produces a position a
hundred times too large while every internal number looks perfect. Sizing divides
by the contract size and every sanity check multiplies by it, so the error
cancels. So preflight asks the broker what margin it will hold for a probe
volume, and compares that against what we think the volume is worth. A ratio near
1 means the units agree. A ratio near 100 means they do not, and the bot refuses
to start.

**min stop distance** — cTrader reports `slDistance` in points. A 1.45 × ATR stop
on platinum is roughly $17. If the broker's minimum is wider, entries will be
refused with `STOP_TOO_CLOSE`, and the bot refuses rather than widening the stop,
because widening it silently increases the loss on the trade.

## Then, in order

```bash
systemctl enable --now xpt-recorder     # 48 hours. Trades nothing and cannot.
python src/recorder.py --summary
```

**GATE 1.** The strategy's whole net margin is 10 bp against an assumed 11 bp
cost, and that 11 bp is IC Markets' published average, not a measurement of this
account at the hours this rule fires. If the measured spread is materially worse,
stop and say so. That is a successful outcome for this project.

```bash
systemctl enable --now xpt-dip          # DRY-RUN. --live is an edit to the unit.
```

Stop everything with `touch journal/STOP`.

## What is different from MT5, and why it matters

Mostly this adapter is better. Two differences are worth knowing about.

**The stop is relative, and that is an improvement.** `ProtoOANewOrderReq` takes
`relativeStopLoss` — a distance, in the same request as the entry. The distance
is what the rule actually produced, so the stop lands the right distance from the
*fill* rather than from the price we guessed we would get. On MT5 we compute an
absolute level from the current ask and hope the fill is close. There is no
window in which the position exists unprotected on either path, but this one is
tighter.

**cTrader does not report floating P&L, so we compute it.** `ProtoOAPosition`
carries the open price and the volume but no running profit. `_positions()` marks
a long at the **bid**, not the mid — that is where it would actually close, and
the dollar backstop should measure the loss we would really take rather than a
mid-price flattery. Expect this bot's reported floating P&L to sit slightly below
what the cTrader web app shows, by about half the spread. That is deliberate.

**One more, operational:** the Open API is Twisted, and this bot is a synchronous
loop. `ct_transport.CtPipe` runs the reactor on its own thread and blocks the bot
thread on an Event until each response arrives, with a timeout on every wait.
That is what keeps the decision logic a plain function you can drive one bar at a
time in a test — the 84 offline tests exist because of it. Do not "simplify" it
by making the bot callback-driven.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `no TCP connection to demo.ctraderapi.com:5035` | egress rules; the pairs bot needs the same one |
| `CT_ACCOUNT_ID is not set` | working as designed — run `ct_accounts.py` |
| `is the same account as CT_PAIRS_ACCOUNT_ID` | working as designed |
| `account N is not covered by this access token` | see "if the new account is not in the list" above |
| `the broker reports account N as LIVE` | working as designed |
| `REFUSING TO RUN: the volume scale does not agree` | `CT_VOLUME_SCALE` is wrong for this broker. Do not trade until it reconciles |
| `no spot quote yet` | the subscription has not delivered a tick; normal for a few seconds at startup, not normal after a minute |
| `last quote is Ns old` | the market is closed, or the socket is half-open. The bot refuses to act on a stale quote |
| token expires and nothing refreshes | `CT_REFRESH_TOKEN` missing. Note the refresh cycle has never been observed completing end to end — on either bot. Force one and watch `config.env` change rather than assuming |
