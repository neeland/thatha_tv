#!/usr/bin/env bash
# Pull the latest code on the Pi and restart the remote service on it (asks for the Pi's password for sudo).
set -euo pipefail
source "$(dirname "$0")/_pi.sh"
ssh -t "$PI" 'cd ~/thatha_tv && git pull && sudo systemctl restart thatha-tv && systemctl is-active thatha-tv && git log --oneline -1'

# Offer to put every number button's channel in Recently watched, where changing to them is quickest.
if [ -t 0 ]; then
    read -r -p "Get all the number buttons' channels ready now? Uses the TV for about 3 minutes. [y/N, Enter skips] " answer
    case "$answer" in
        [yY]*) "$(dirname "$0")/prepare-channels.sh" ;;
        *) echo "Skipped. Run scripts/prepare-channels.sh any time." ;;
    esac
fi
