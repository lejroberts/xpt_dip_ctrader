#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# setup_wine_mt5.sh — put a MetaTrader 5 terminal on a headless Debian/Ubuntu
# LXC container, and expose it to native Linux Python over an RPyC bridge.
#
#   sudo ./deploy/lxc/setup_wine_mt5.sh
#
# What this does NOT do: log the terminal in. That is a GUI step, done once,
# over VNC, by Leon. See docs/LXC_SETUP.md — the credentials never pass through
# this script and are not stored in it.
#
# Read docs/LXC_SETUP.md before running this. It explains what you are trading
# away by taking this path instead of the Windows one, which is not nothing.
# ---------------------------------------------------------------------------
set -euo pipefail

PREFIX="${WINEPREFIX:-/opt/xpt/wine}"
RUNAS="${XPT_USER:-xpt}"
MT5_URL="https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe"

log() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
die() { printf '\n\033[1;31m!!! %s\033[0m\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root"

# --- 0. sanity ------------------------------------------------------------
log "container checks"
if ! grep -qE 'lxc|container' /proc/1/environ 2>/dev/null && [[ ! -f /run/systemd/container ]]; then
  echo "    (not obviously a container — continuing anyway)"
fi
mem_mb=$(( $(grep MemTotal /proc/meminfo | awk '{print $2}') / 1024 ))
echo "    RAM visible to this container: ${mem_mb} MB"
(( mem_mb >= 2048 )) || die "MT5 under Wine wants ~1.5 GB free. This container has ${mem_mb} MB.
    Raise the LXC memory limit before continuing — a terminal that gets OOM-killed
    mid-session is exactly the silent failure this whole project is trying to avoid."

df_mb=$(df -Pm /opt | tail -1 | awk '{print $4}')
echo "    free space on /opt: ${df_mb} MB"
(( df_mb >= 4096 )) || die "need ~4 GB free on /opt (Wine prefix + terminal + history)"

# --- 1. packages ----------------------------------------------------------
log "installing wine, xvfb, x11vnc"
dpkg --add-architecture i386
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
    wine wine64 wine32 winbind xvfb x11vnc xdotool \
    cabextract p7zip-full curl ca-certificates \
    python3 python3-venv python3-pip
wine --version || die "wine did not install"

# --- 2. service user ------------------------------------------------------
log "user ${RUNAS}"
id -u "$RUNAS" >/dev/null 2>&1 || useradd --system --create-home --home-dir /opt/xpt --shell /bin/bash "$RUNAS"
mkdir -p "$PREFIX" /opt/xpt/bin /opt/xpt/log
chown -R "$RUNAS":"$RUNAS" /opt/xpt

# --- 3. wine prefix -------------------------------------------------------
log "wine prefix at ${PREFIX} (64-bit)"
sudo -u "$RUNAS" env WINEPREFIX="$PREFIX" WINEARCH=win64 WINEDLLOVERRIDES="mscoree,mshtml=" \
    wineboot --init
sudo -u "$RUNAS" env WINEPREFIX="$PREFIX" wineserver -w

# --- 4. the terminal ------------------------------------------------------
if [[ ! -f "$PREFIX/drive_c/Program Files/MetaTrader 5/terminal64.exe" ]]; then
  log "downloading the MT5 installer"
  sudo -u "$RUNAS" curl -fsSL "$MT5_URL" -o /opt/xpt/mt5setup.exe
  log "running the installer under a virtual display"
  echo "    This opens a GUI installer on display :99. It usually completes on its"
  echo "    own; if it stalls, attach with VNC (see docs/LXC_SETUP.md) and click"
  echo "    through it. Nothing here needs your account details."
  sudo -u "$RUNAS" env WINEPREFIX="$PREFIX" DISPLAY=:99 \
      xvfb-run -a --server-args="-screen 0 1280x1024x24" \
      wine /opt/xpt/mt5setup.exe /auto || true
  sudo -u "$RUNAS" env WINEPREFIX="$PREFIX" wineserver -w
fi

TERMINAL="$PREFIX/drive_c/Program Files/MetaTrader 5/terminal64.exe"
[[ -f "$TERMINAL" ]] || die "terminal64.exe not found after install.
    Attach over VNC and finish the installer by hand, then re-run this script."
log "terminal present: $TERMINAL"

# --- 5. the bridge server -------------------------------------------------
# mt5server.exe is a self-contained Windows binary: it embeds a Python runtime
# and the MetaTrader5 package, so we do NOT have to install Windows Python
# inside the prefix. That used to be the fiddliest part of this whole setup.
if [[ ! -f /opt/xpt/bin/mt5server.exe ]]; then
  log "fetching the bridge server binary"
  echo "    Download the latest mt5server.exe from"
  echo "      https://github.com/lucas-campagna/mt5linux/releases"
  echo "    and place it at /opt/xpt/bin/mt5server.exe, then re-run this script."
  echo
  echo "    It is deliberately NOT auto-downloaded: it is a third-party binary that"
  echo "    will sit next to a trading account, and it should be fetched, checksummed"
  echo "    and eyeballed by a person. Record the SHA256 you installed:"
  echo "      sha256sum /opt/xpt/bin/mt5server.exe"
  die "mt5server.exe missing"
fi
chown "$RUNAS":"$RUNAS" /opt/xpt/bin/mt5server.exe
sha256sum /opt/xpt/bin/mt5server.exe | tee /opt/xpt/bin/mt5server.exe.sha256

# --- 6. python side -------------------------------------------------------
log "python venv for the bot (native Linux, not Wine)"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
sudo -u "$RUNAS" python3 -m venv /opt/xpt/venv
sudo -u "$RUNAS" /opt/xpt/venv/bin/pip install -q --upgrade pip
sudo -u "$RUNAS" /opt/xpt/venv/bin/pip install -q mt5linux rpyc
echo "    repo: $REPO"

# --- 7. systemd -----------------------------------------------------------
log "installing systemd units"
for unit in xpt-mt5-bridge xpt-dip xpt-recorder; do
  sed -e "s#@REPO@#${REPO}#g" -e "s#@PREFIX@#${PREFIX}#g" -e "s#@USER@#${RUNAS}#g" \
      "$(dirname "${BASH_SOURCE[0]}")/${unit}.service" > "/etc/systemd/system/${unit}.service"
  echo "    /etc/systemd/system/${unit}.service"
done
systemctl daemon-reload

cat <<'NEXT'

Done. Nothing is running yet, and nothing is logged in. Next, in order:

  1. Start the terminal and attach a VNC viewer to log it into the DEMO account:
         systemctl start xpt-mt5-bridge
         sudo -u xpt x11vnc -display :99 -localhost -nopw -forever &
         # then SSH-forward 5900 and point a VNC client at localhost:5900
     Log in, tick "save password", enable Tools > Options > Expert Advisors >
     Allow Algo Trading, then close the VNC session. The terminal keeps running.

  2. Copy config.env.template to config.env and set MT5_TRANSPORT=bridge.
     Type the password into that file yourself. It is git-ignored.

  3. Prove it before trusting it:
         /opt/xpt/venv/bin/python src/preflight.py

  4. Recorder first, for 48 hours. It trades nothing:
         systemctl enable --now xpt-recorder

  5. The bot, in DRY-RUN (the default). --live is a deliberate edit to the unit:
         systemctl enable --now xpt-dip

Read docs/LXC_SETUP.md for what can go wrong here that cannot go wrong on Windows.
NEXT
