#!/usr/bin/env bash
# Run every minute by wifi-watchdog.timer: brings the Pi's Wi-Fi back if it has dropped.
# Minutes without reaching the router: 3 = turn Wi-Fi off and on, 6 = reload the Wi-Fi driver,
# 10 = reboot, but only if the Pi has been up an hour, so a router outage can't cause a reboot
# loop. While it stays down, this repeats every 10 minutes.
set -u
STATE="${STATE:-/run/wifi-watchdog.fails}"      # in memory: a reboot starts the count again
UPTIME_FILE="${UPTIME_FILE:-/proc/uptime}"

router="$(ip route show default | awk '{print $3; exit}')"
fails="$(cat "$STATE" 2>/dev/null || echo 0)"

if [ -n "$router" ] && ping -c 3 -W 2 -q "$router" > /dev/null 2>&1; then
    [ "$fails" -gt 0 ] && echo "Network is back after $fails failed checks"
    rm -f "$STATE"
    exit 0
fi

fails=$((fails + 1))
echo "$fails" > "$STATE"
echo "Can't reach the router (${router:-no route}), failed check $fails"

case $((fails % 10)) in
    3)
        nmcli -t -f DEVICE,STATE,CONNECTION device   # what it looked like, for the log
        echo "Turning Wi-Fi off and on"
        nmcli radio wifi off; sleep 3; nmcli radio wifi on ;;
    6)
        echo "Reloading the Wi-Fi driver"
        systemctl stop NetworkManager
        modprobe -r brcmfmac_cyw brcmfmac; sleep 2; modprobe brcmfmac; sleep 3
        systemctl start NetworkManager
        nmcli radio wifi on ;;
    0)
        up="$(cut -d. -f1 "$UPTIME_FILE")"
        if [ "$up" -ge 3600 ]; then
            echo "Still no network: rebooting"
            sync
            systemctl reboot
        else
            echo "Still no network, but only up $((up / 60)) minutes: not rebooting yet"
        fi ;;
esac
exit 0
