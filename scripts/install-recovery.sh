#!/usr/bin/env bash
# Install the Wi-Fi watchdog on the Pi (asks for the Pi's password). Doesn't restart the remote service.
# scripts/install-recovery.sh --test also drops the Pi's Wi-Fi, to check that it comes back by itself.
set -euo pipefail
source "$(dirname "$0")/_pi.sh"
DEST="$(ssh "$PI" 'mktemp -d')"
scp -q "$(dirname "$0")"/../recovery/*.sh "$PI:$DEST/"
ssh -t "$PI" "sudo bash $DEST/install.sh ${1:-}; status=\$?; rm -rf $DEST; exit \$status"
