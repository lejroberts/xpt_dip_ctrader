# Windows setup — IC Markets MT5 demo

> **Not the default path any more.** Leon created a second cTrader account, and
> `docs/CTRADER_SETUP.md` is now the recommended route: a TCP socket on LXC 104,
> no terminal and no desktop session. This document is kept because the MT5
> adapter still works and is still tested on every run — use it if you
> specifically want MT5 (`XPT_BROKER=mt5`).

Fifteen minutes, in this order. Stop at the first thing that does not do what it says here.

## 1. Python

Python 3.10 or newer, 64-bit, from python.org. Tick **"Add python.exe to PATH"** during install.
The `MetaTrader5` package has no 32-bit wheel worth using; `python -c "import struct;
print(struct.calcsize('P')*8)"` must print `64`.

```powershell
cd $HOME\Documents\Trading          # wherever you cloned this
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 2. Prove the repo before involving a broker

None of this needs credentials, a terminal, or a network connection.

```powershell
python -m unittest discover -s tests -v
python src\xpt_dip.py data\pl_hourly.csv
python tools\simulate_offline.py
```

Expected:

- **84 tests, OK**
- **`30 signals over 651 bars (4.6% of hours)`** — if this number is different, something in
  `src/xpt_dip.py` or `data/pl_hourly.csv` has been changed. Find out what. Do not adjust the
  expected number.
- the wiring check reporting **`without a stop 0`** and **`sell-to-open 0`**.

## 3. MetaTrader 5, logged into the demo

Install the IC Markets MT5 terminal and log in with the **demo** credentials from their email.

The Python package does not talk to IC Markets. It talks to **your running terminal**, which talks to
IC Markets. So the terminal must be open and logged in whenever the bot runs. If you close it, the
bot loses its connection and reconnects when it comes back.

While you are in there, write down two things from Market Watch:

- the **exact symbol name** for platinum. If it is not literally `XPTUSD`, put the real name in
  `XPT_SYMBOL`. Right-click → Symbols to see the full list.
- the **trading server** string: right-click the account in Navigator → it is shown as something like
  `ICMarketsSC-Demo`. It must match `MT5_SERVER` character for character.

Also enable **Tools → Options → Expert Advisors → Allow Algo Trading**. Without it `order_send`
returns `TRADE_RETCODE_TRADE_DISABLED` and every entry silently fails.

## 4. Credentials

```powershell
Copy-Item config.env.template config.env
notepad config.env
```

Fill in `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER`, and set `MT5_EXPECTED_LOGIN` to the same number as
`MT5_LOGIN`.

**Type the password yourself, into this file, on this machine.** It does not belong in a chat window,
a commit, a ticket, or a screenshot. `config.env` is in `.gitignore` and nothing in the code prints
it. If it has already been shared somewhere, change it in the IC Markets client area first.

## 5. Preflight

```powershell
python src\preflight.py
```

Every line is either OK or a reason not to proceed. The ones that matter most:

- **DEMO guard.** If the terminal is logged into a funded account, the bot refuses to start. That is
  the intended behaviour, not a bug to work around.
- **contract size / step / minimum.** Whatever the broker says here is what the bot uses. Nothing is
  hardcoded. Write the numbers down.
- **minimum stop distance.** A 1.45 × ATR stop on platinum is roughly $17. If the broker's minimum is
  wider than that, entries will be refused with `STOP_TOO_CLOSE` — better to know now.
- **spread right now.** One sample, not a measurement. The strategy's whole net margin is 10 bp
  against an assumed 11 bp cost, so this number decides whether the project is worth running. Get 48
  hours of it from the recorder before believing anything.

## 6. Recorder first, bot second

```powershell
python src\recorder.py --backfill
```

Leave it running. It trades nothing and has no code path that could. After two days:

```powershell
python src\recorder.py --summary
```

Only then start the bot, and start it in DRY-RUN (which is the default — `--live` is a deliberate
act):

```powershell
python src\xpt_dip_bot.py
```

## 7. Running unattended

```powershell
# elevated PowerShell
Set-ExecutionPolicy -Scope Process Bypass
.\deploy\install_tasks.ps1
```

That registers `XPTDIP-Recorder` and `XPTDIP-Bot` to start at logon and restart within a minute if
they exit. The bot goes in **DRY-RUN**; `-Live` is a separate run of the same script and asks you to
type `LIVE` to confirm.

Two consequences worth being explicit about:

- **Scheduled Task at logon, not a Windows service.** MT5 is a desktop application in an interactive
  session; a session-0 service cannot see it. So the machine has to be logged in, either by a person
  or by auto-logon.
- **If the machine is off, the bot is not trading.** Gaps in the record are the machine, not the
  market. Note them in the weekly report rather than letting them read as "no signals".

## Stopping it

```powershell
New-Item journal\STOP -ItemType File     # closes our positions, halts
Remove-Item journal\STOP                 # resume
```

`journal/heartbeat.txt` is written every pass. Stale for more than ten minutes during market hours
means something is wrong.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `mt5.initialize failed` | terminal not running, or a 32-bit Python |
| `TRADE_RETCODE_TRADE_DISABLED` (10017) | Algo Trading not enabled in the terminal |
| `unsupported filling mode` (10030) | shouldn't happen — `_filling_mode()` asks the symbol. If it does, report it |
| `invalid stops` (10016) | broker minimum stop distance; preflight reports it |
| `symbol XPTUSD could not be selected` | wrong name for this server — set `XPT_SYMBOL` |
| `REFUSING TO RUN: ... not a DEMO account` | working as designed |
| `FATAL CONFIG: XPT_MAX_POSITION_LOSS ...` | the caps are smaller than one stop-out; see the kickoff |
