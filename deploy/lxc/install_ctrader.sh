#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# install_ctrader.sh — put the XPT dip bot on LXC 104, alongside the pairs bot.
#
#   sudo ./deploy/lxc/install_ctrader.sh
#
# No Wine, no Xvfb, no terminal. The cTrader Open API is a TCP socket and this
# is an ordinary Python service. If you were looking at setup_wine_mt5.sh, you
# only need that for the MetaTrader path — see docs/LXC_SETUP.md.
#
# It does NOT touch the pairs bot, its service, its venv or its config.
# ---------------------------------------------------------------------------
set -euo pipefail

RUNAS="${XPT_USER:-xpt}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VENV="${XPT_VENV:-/opt/xpt/venv}"

log() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
die() { printf '\n\033[1;31m!!! %s\033[0m\n' "$*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "run as root"

log "checking outbound TCP to demo.ctraderapi.com:5035"
timeout 10 bash -c 'cat < /dev/null > /dev/tcp/demo.ctraderapi.com/5035' 2>/dev/null \
  || die "cannot reach demo.ctraderapi.com:5035 from this container.
    That is the only network dependency this bot has, and the pairs bot needs
    the same one — if the pairs bot works here, check the egress rules changed."
echo "    reachable"

log "user and venv"
id -u "$RUNAS" >/dev/null 2>&1 || useradd --system --create-home --home-dir /opt/xpt --shell /bin/bash "$RUNAS"
mkdir -p /opt/xpt "$REPO/journal"
chown -R "$RUNAS":"$RUNAS" /opt/xpt "$REPO/journal"
sudo -u "$RUNAS" python3 -m venv "$VENV"
sudo -u "$RUNAS" "$VENV/bin/pip" install -q --upgrade pip
sudo -u "$RUNAS" "$VENV/bin/pip" install -q -r "$REPO/requirements.txt"

log "offline checks (no broker, no credentials)"
sudo -u "$RUNAS" "$VENV/bin/python" -m unittest discover -s "$REPO/tests" -q \
  || die "the test suite is red. Do not deploy this."
sudo -u "$RUNAS" "$VENV/bin/python" "$REPO/src/xpt_dip.py" "$REPO/data/pl_hourly.csv" | tail -1
echo "    ^ must read: 30 signals over 651 bars (4.6% of hours)"

[[ -f "$REPO/config.env" ]] || {
  cp "$REPO/config.env.template" "$REPO/config.env"
  chown "$RUNAS":"$RUNAS" "$REPO/config.env"
  chmod 600 "$REPO/config.env"
  die "config.env created from the template. Fill it in — CT_CLIENT_ID,
    CT_CLIENT_SECRET, CT_ACCESS_TOKEN and CT_REFRESH_TOKEN are the SAME values
    the pairs bot already uses; CT_ACCOUNT_ID is the NEW account. Then run:
        $VENV/bin/python $REPO/src/ct_accounts.py
    and re-run this script."
}
chmod 600 "$REPO/config.env"

log "systemd units"
for unit in xpt-dip xpt-recorder; do
  sed -e "s#@REPO@#${REPO}#g" -e "s#@USER@#${RUNAS}#g" -e "s#@VENV@#${VENV}#g" \
      "$(dirname "${BASH_SOURCE[0]}")/${unit}.service" > "/etc/systemd/system/${unit}.service"
  echo "    /etc/systemd/system/${unit}.service"
done
systemctl daemon-reload

cat <<NEXT

Installed. Nothing is running yet. Next, in order:

  1. Confirm which account you are pointed at, and that it is not the pairs bot's:
         $VENV/bin/python $REPO/src/preflight.py

  2. Recorder first, for 48 hours. It trades nothing and cannot:
         systemctl enable --now xpt-recorder
         $VENV/bin/python $REPO/src/recorder.py --summary

  3. GATE 1: if the measured spread is materially worse than 11 bp, stop and
     tell Leon. That is a useful result, not a failure.

  4. The bot, in DRY-RUN (the default — --live is an edit to the unit file):
         systemctl enable --now xpt-dip

  Stop everything:   touch $REPO/journal/STOP
NEXT
