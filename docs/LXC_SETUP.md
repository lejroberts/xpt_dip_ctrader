# Running MT5 on LXC 104, under Wine

> **Probably not what you want now.** This describes running *MetaTrader 5* on
> the container by putting the terminal under Wine. It works, and the honest
> account of what it costs is below. But Leon has since created a second
> **cTrader** account, and the cTrader Open API needs none of this — it is a
> plain socket. See `docs/CTRADER_SETUP.md`. Keep this only if you specifically
> want MT5 on Linux.

Yes, it can run on the container. I said it couldn't, and that was wrong — or
rather, it was true of the *package* and I let it stand as though it were true of
the *problem*. Worth separating the two before anything else.

## What is actually Windows-only, and what isn't

The `MetaTrader5` pip package is a thin client that talks to a running MT5
terminal over shared memory on the same machine. There is no Linux build of the
package and no Linux build of the terminal. That part is not a licensing quibble
or a missing feature request; it is simply how MetaQuotes ships.

What *is* possible, and what a lot of people do:

- The terminal runs perfectly well under **Wine**. MetaQuotes ships an official
  Wine installer for Linux and macOS and supports the platform's own services
  there. It is a normal, widely used configuration.
- The `MetaTrader5` package runs under Wine too, as long as it runs in the *same*
  Wine prefix as the terminal.
- **[mt5linux](https://github.com/lucas-campagna/mt5linux)** closes the last gap:
  a small server runs inside the Wine prefix and exposes the whole MT5 API over
  RPyC, so *native Linux* Python can call it. Recent versions ship
  `mt5server.exe` as a self-contained binary with its own embedded Python, which
  removes what used to be the worst part of this setup — installing Windows
  Python inside a Wine prefix and fighting `ucrtbase.dll`.

So the shape is:

```
    LXC 104
    ├── native Linux python  ── xpt_dip_bot.py, risk.py, xpt_dip.py, the tests
    │                                        │
    │                                    RPyC :18812
    │                                        │
    └── Wine prefix ── mt5server.exe ── terminal64.exe ── IC Markets demo
                          (Xvfb :99)
```

Everything above the RPyC line is ordinary Linux Python under systemd. The rule,
the risk gate and all 84 tests are unaware Wine exists. Only `mt5_transport.py`
knows, and it is 60 lines.

## What the code change was

One environment variable:

```
MT5_TRANSPORT=bridge
```

`mt5_transport.open_terminal()` returns either the real `MetaTrader5` module or
an `mt5linux` client, which is API-compatible. `mt5_session.py` and
`recorder.py` call it and neither is aware of the difference. The only other
addition is `materialise()`, which pulls an RPyC proxy across the wire in one
round trip instead of one network call per attribute — without it, decoding 260
hourly bars field by field would be thousands of round trips on the hot path.

`tests/test_transport.py` covers the selection logic, the error messages, and —
in a clean subprocess — that importing `recorder.py` still does not pull in a
single line of order-sending code.

## Install

```bash
sudo ./deploy/lxc/setup_wine_mt5.sh
```

It installs Wine, Xvfb and x11vnc; creates an `xpt` service user and a 64-bit
Wine prefix at `/opt/xpt/wine`; runs the MT5 installer under a virtual display;
sets up a native Linux venv with `mt5linux`; and writes three systemd units. It
checks the container has ≥2 GB RAM and ≥4 GB free on `/opt` first, and stops if
not.

It deliberately does **not** download `mt5server.exe` for you. That is a
third-party binary that will sit next to a trading account; fetch it from the
project's releases page yourself, record its SHA256, and put it at
`/opt/xpt/bin/mt5server.exe`.

Then, once, over VNC:

```bash
systemctl start xpt-mt5-bridge
sudo -u xpt x11vnc -display :99 -localhost -nopw -forever &
ssh -L 5900:localhost:5900 root@lxc104        # from your desktop
```

Point a VNC client at `localhost:5900`, log the terminal into the **demo**
account, tick "save password", and enable **Tools → Options → Expert Advisors →
Allow Algo Trading**. Close the VNC session; the terminal keeps running.

The password goes into the terminal by hand, and into `config.env` by hand. It
does not go into the setup script, a systemd unit, a commit, or a chat window.

Then the usual order — prove it, record, dry-run, live:

```bash
/opt/xpt/venv/bin/python src/preflight.py
systemctl enable --now xpt-recorder      # 48 hours, trades nothing
systemctl enable --now xpt-dip           # DRY-RUN; --live is an edit to the unit
```

## What you are trading away

This is the part worth reading twice, because the Windows path and this one are
not equivalent and the difference is not "convenience".

**A new silent failure mode, in the worst possible place.** On Windows, if the
terminal dies you notice: the app is gone. Here, three things can fail
independently — Xvfb, the terminal, the RPyC server — and two of them fail
*quietly*. A terminal that has dropped its broker connection does not raise; it
returns the last bars it had. Stale bars look exactly like a quiet market, and a
quiet market is the *expected* state of this strategy 95% of the time. That is
why `preflight.py` now reads `terminal_info().connected` rather than treating "the
bridge answered" as "the terminal is alive", and why the bridge unit carries
`OOMScoreAdjust=-500`.

**Wine is community-supported for this, not vendor-supported.** MetaQuotes
supports the terminal under Wine. Nobody supports *headless terminal + RPyC
bridge + LXC* as a configuration. When it breaks after a terminal auto-update —
and it will, eventually — there is no support channel, only a GitHub issue
tracker.

**A third-party binary in the trading path.** `mt5server.exe` is a compiled
artifact from a small open-source project, running inside the same prefix as an
account. On a demo that is an acceptable risk. It would need a different
conversation before anything funded.

**Resource contention.** The terminal wants roughly 500 MB–1 GB resident, plus
Xvfb, on a container that already runs the pairs bot. If 104 is sized for a
headless Python process, it is not sized for this. The setup script refuses
below 2 GB, which is a floor, not a recommendation.

**Complexity where the safety argument lives.** The whole case for this project
is that a small, boring, testable system either finds an edge or kills it with
evidence. Four moving parts under an emulation layer is not obviously the right
place to spend the complexity budget for a strategy whose honest t-statistic is
0.70.

## The three options, plainly

| | Windows box | LXC 104 via Wine | Stay on cTrader |
|---|---|---|---|
| Runs the code in this repo | yes, unchanged | yes, one env var | no — different adapter |
| Vendor-supported | yes | terminal only | yes |
| Headless / container-native | no | with Wine + Xvfb | yes, it is a plain socket |
| New failure modes | none | Xvfb, Wine, bridge, stale bars | none |
| Needs the machine switched on | yes, and logged in | no | no |
| Extra third-party code in the path | none | mt5server.exe | none |

There is a fourth option worth naming so it is a decision rather than an
oversight: **MetaApi.cloud** and similar services offer REST/WebSocket access to
MT5 accounts with no terminal at all. They work by holding your account
credentials on their infrastructure. For a demo account that is a smaller
decision than it sounds, but it is still handing credentials to a third party,
and it is not a dependency I would want sitting in the path if this ever became
funded. Your call, not mine to make quietly.

My honest read: **the Wine bridge is the right answer if the constraint is "the
Windows box can't be relied on to stay logged in".** That is a real constraint
and it beats a bot that silently stops trading whenever the desktop reboots.
If the Windows box *is* reliable, the extra machinery is buying very little.

And the thing that has not changed either way: whichever host it runs on, the
recorder should run for 48 hours first. The measured spread decides whether any
of this is worth deploying at all, and that answer is the same on Linux.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `nothing listening on 127.0.0.1:18812` | bridge unit down — `systemctl status xpt-mt5-bridge`, then `/opt/xpt/log/bridge.log` |
| bridge up, `no account_info` | terminal not logged in — reattach VNC |
| `terminal link connected=False` | terminal is running but not talking to the broker; usually network or a server-side disconnect |
| `trade_allowed=False` | Allow Algo Trading is off in the terminal |
| bars stop advancing but nothing errors | the classic one. Check `terminal_info().connected` before assuming a quiet market |
| terminal vanishes after a few days | OOM. `dmesg | grep -i kill`, then raise the container's memory limit |
| everything breaks after an MT5 update | a terminal auto-update changed something under Wine. Pin the version or roll the prefix back from a snapshot |
