#!/usr/bin/env bash
# Restart the remote service on the Pi (sudo password from .env, else asks).
set -euo pipefail
source "$(dirname "$0")/_pi.sh"
pi_sudo 'systemctl restart thatha-tv'
sleep 5
ssh "$PI" 'systemctl is-active thatha-tv'
