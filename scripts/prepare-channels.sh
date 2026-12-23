#!/usr/bin/env bash
# Have the Pi play each number button's channel once, so they're all in DStv's Recently watched list, where
# changing to them is quickest. Takes about 3 minutes of the TV; it must be on. Pressing a button stops it.
set -euo pipefail
source "$(dirname "$0")/_pi.sh"
ssh "$PI" 'cd ~/thatha_tv && touch .prepare && sed -u "/Prepare:/q" < <(
    timeout 600 tail -n 0 -F thatha_tv.log 2>/dev/null | grep --line-buffered -E "Changing to|playing tile|failed|Pressed|Prepare" 2>/dev/null)'
