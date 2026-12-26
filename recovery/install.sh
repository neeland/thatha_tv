#!/usr/bin/env bash
# Run on the Pi with sudo: installs the Wi-Fi watchdog, keeps the system log across reboots, and turns on
# the watchdogs that reboot a locked-up Pi and restart a hung remote service.
# With --test, also disconnects Wi-Fi shortly afterwards, to check that it comes back by itself.
set -euo pipefail
cd "$(dirname "$0")"

install -m 755 wifi_watchdog.sh /usr/local/sbin/wifi-watchdog

cat > /etc/systemd/system/wifi-watchdog.service <<UNIT
[Unit]
Description=Bring Wi-Fi back if it has dropped

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/wifi-watchdog
TimeoutStartSec=90
UNIT

cat > /etc/systemd/system/wifi-watchdog.timer <<UNIT
[Unit]
Description=Check the Wi-Fi every minute

[Timer]
OnBootSec=2min
OnActiveSec=1min
OnUnitInactiveSec=1min
AccuracySec=5s

[Install]
WantedBy=timers.target
UNIT

# Raspberry Pi OS keeps the log in memory only (40-rpi-volatile-storage.conf); a later name wins.
mkdir -p /etc/systemd/journald.conf.d /var/log/journal
printf '[Journal]\nStorage=persistent\nSystemMaxUse=100M\n' > /etc/systemd/journald.conf.d/50-keep-log.conf
systemctl restart systemd-journald
journalctl --flush

# The Pi's hardware watchdog: if the whole system locks up, it reboots by itself within 14s (the chip's
# limit is about 15s). daemon-reexec makes systemd, which feeds it, pick this up now.
mkdir -p /etc/systemd/system.conf.d
printf '[Manager]\nRuntimeWatchdogSec=14\n' > /etc/systemd/system.conf.d/50-watchdog.conf
systemctl daemon-reexec

# The remote service tells systemd it's alive every 5s (buttons.py heartbeat) and stops if it has hung;
# 60s without it and systemd restarts it. Only with code that sends it, or it would restart every minute.
SERVICE_DIR="$(systemctl show -p WorkingDirectory --value thatha-tv 2>/dev/null || true)"
if [ -n "$SERVICE_DIR" ] && grep -q 'WATCHDOG=1' "$SERVICE_DIR/buttons.py" 2>/dev/null; then
    mkdir -p /etc/systemd/system/thatha-tv.service.d
    printf '[Service]\nWatchdogSec=60\nNotifyAccess=main\n' > /etc/systemd/system/thatha-tv.service.d/50-watchdog.conf
    echo "Remote service watchdog: on (restart the service for it to take effect)"
else
    rm -f /etc/systemd/system/thatha-tv.service.d/50-watchdog.conf
    echo "Remote service watchdog: off (the code on the Pi doesn't send a heartbeat yet)"
fi

systemctl daemon-reload
systemctl enable wifi-watchdog.timer
systemctl restart wifi-watchdog.timer
systemctl start wifi-watchdog.service                 # one check now, so a mistake shows up here
echo "Wi-Fi watchdog: $(systemctl is-active wifi-watchdog.timer)"

if [ "${1:-}" = "--test" ]; then
    systemd-run --quiet --on-active=5 nmcli device disconnect wlan0
    echo "TEST: Wi-Fi disconnects in 5 seconds and should be back within about 5 minutes."
fi
