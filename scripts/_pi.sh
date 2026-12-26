# Shared by the scripts here: which Pi to talk to, and how.
# - Goes by name (thatha-tv.local), or by PI_IP when the name doesn't resolve, checking the Pi's key
#   as the one already known for the name. Override with PI=thatha@<ip>.
# - pi_sudo runs a command as root on the Pi with the password from .env (RASBERRY_PI_PASSWORD, or
#   RASPBERRY_PI_PASSWORD), sent to sudo on its input so it never shows on screen or in a command line.
#   Without it, sudo asks as usual.
PI="${PI:-thatha@thatha-tv.local}"
PI_IP="${PI_IP:-192.168.10.203}"
PI_SSH_OPTS=(-o ConnectTimeout=8)

if [[ "$PI" == *@*.local ]] && ! command ssh "${PI_SSH_OPTS[@]}" -o BatchMode=yes "$PI" true 2>/dev/null; then
    echo "(${PI#*@} isn't answering by name, trying $PI_IP)" >&2
    PI_SSH_OPTS+=(-o "HostKeyAlias=${PI#*@}")
    PI="${PI%@*}@$PI_IP"
fi

ssh() { command ssh "${PI_SSH_OPTS[@]}" "$@"; }
scp() { command scp "${PI_SSH_OPTS[@]}" "$@"; }

pi_password() {
    local env_file
    env_file="$(dirname "${BASH_SOURCE[0]}")/../.env"
    [ -f "$env_file" ] || return 1
    grep -E '^RASP?BERRY_PI_PASSWORD=' "$env_file" | head -1 | cut -d= -f2- | sed -e 's/^["'\'']//' -e 's/["'\'']$//'
}

pi_sudo() {   # pi_sudo 'command run as root on the Pi'
    local password
    if password="$(pi_password)" && [ -n "$password" ]; then
        printf '%s\n' "$password" | ssh "$PI" "sudo -S -p '' bash -c $(printf '%q' "$1")"
    else
        ssh -t "$PI" "sudo bash -c $(printf '%q' "$1")"
    fi
}
