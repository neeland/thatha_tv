#!/usr/bin/env bash
# Run on the Pi with sudo: installs the Wi-Fi watchdog and keeps the system log across reboots.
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

systemctl daemon-reload
systemctl enable wifi-watchdog.timer
systemctl restart wifi-watchdog.timer
systemctl start wifi-watchdog.service                 # one check now, so a mistake shows up here
echo "Wi-Fi watchdog: $(systemctl is-active wifi-watchdog.timer)"

if [ "${1:-}" = "--test" ]; then
    systemd-run --quiet --on-active=5 nmcli device disconnect wlan0
    echo "TEST: Wi-Fi disconnects in 5 seconds and should be back within about 5 minutes."
fi
