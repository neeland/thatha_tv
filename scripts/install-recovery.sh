#!/usr/bin/env bash
# Install the Wi-Fi watchdog and the watchdogs for a locked-up Pi or a hung remote service (sudo password
# from .env, else asks), then restart the remote service so its watchdog takes effect.
# scripts/install-recovery.sh --test also drops the Pi's Wi-Fi, to check that it comes back by itself.
set -euo pipefail
source "$(dirname "$0")/_pi.sh"
DEST="$(ssh "$PI" 'mktemp -d')"
scp -q "$(dirname "$0")"/../recovery/*.sh "$PI:$DEST/"
status=0
pi_sudo "bash $DEST/install.sh ${1:-}" || status=$?
ssh "$PI" "rm -rf $DEST"
[ "$status" -eq 0 ] || exit "$status"
pi_sudo 'systemctl restart thatha-tv'
sleep 5
ssh "$PI" 'echo "service: $(systemctl is-active thatha-tv)"'
