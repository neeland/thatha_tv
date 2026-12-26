#!/usr/bin/env bash
# Pull the latest code on the Pi and restart the remote service on it (sudo password from .env, else asks).
set -euo pipefail
source "$(dirname "$0")/_pi.sh"
# The pull's own hook would restart with sudo too, which can't ask for a password here: do it after instead
ssh "$PI" 'cd ~/thatha_tv && old=$(git rev-parse HEAD) && git -c core.hooksPath=/dev/null pull -q --ff-only &&
    { git diff --quiet "$old" HEAD -- requirements.txt || .venv/bin/pip install -q -r requirements.txt; } &&
    git log --oneline -1'
pi_sudo 'systemctl restart thatha-tv'
sleep 5
ssh "$PI" 'echo "service: $(systemctl is-active thatha-tv)"'

# Offer to put every number button's channel in Recently watched, where changing to them is quickest.
if [ -t 0 ]; then
    read -r -p "Get all the number buttons' channels ready now? Uses the TV for about 3 minutes. [y/N, Enter skips] " answer
    case "$answer" in
        [yY]*) "$(dirname "$0")/prepare-channels.sh" ;;
        *) echo "Skipped. Run scripts/prepare-channels.sh any time." ;;
    esac
fi
