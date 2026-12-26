# thatha_tv (Raspberry Pi + big-button remote)

Turns on the LG TV, opens the DStv app and tunes to a Live TV channel when
Thatha presses a labelled button on a big-button remote.

## What to buy

1. **A big-button universal TV remote** ("big button remote" / "senior
   remote"). Pick one with at least as many large buttons as channels (6 now),
   so each one can carry a label. It must be a **universal/programmable** one
   so it can be set to a brand the LG TV ignores (see below).
2. **A Flirc USB receiver** (flirc.tv). It plugs into the Pi and turns any IR
   remote's buttons into key presses.
3. **Labels**: printed sticker labels or a label maker. Write the channel
   number big (e.g. "203") and the name small under it.

Put the Pi near the TV with the Flirc facing the room. Thatha points the
remote at the TV as usual and the Flirc picks it up.

## Setting up the remote

1. **Stop the remote controlling the LG TV.** Set it, using its manual's
   code-entry steps, to a TV brand the house doesn't have (e.g. Philips).
   If the LG TV still reacts to a button you plan to use, try another brand.
2. **Teach the Flirc the buttons.** Easiest on the Windows PC: install the
   Flirc app, plug in the Flirc, choose *Controllers > Full Keyboard*, then for
   each button you'll use: click a letter (A, B, C...) and press that remote
   button. The Flirc stores this itself, so it keeps working on the Pi.
3. **Label the buttons** with their channel numbers.

## Pi setup

Use Raspberry Pi OS Lite (Bookworm or later, Python 3.11+) on the same network
as the TV. Enable SSH in Raspberry Pi Imager when flashing.

```sh
sudo apt install -y git python3-venv
git clone https://github.com/neeland/thatha_tv.git ~/thatha_tv
cd ~/thatha_tv
git checkout raspberry-pi
./install.sh
```

With the Flirc plugged in, `install.sh`:

1. creates the venv,
2. pairs with the TV (turn it on and accept the prompt on screen),
3. installs a `thatha-tv` service that starts on boot and restarts if it crashes.

`.lgtv_client_key` is git-ignored. After that, a
`git pull` is all an update needs: it restarts the service on the new code
(`hooks/post-merge`). The receiver can be plugged in or out at any time. The TV IP and MAC are at the top of `live_tv.py`,
`remote.py` and `pair.py`.

## The buttons

The Flirc is programmed (Flirc app, *Controllers > Full Keyboard*) so that:

| Remote button | Flirc key | Does |
|---|---|---|
| 1 2 3 4 5 6 7 8 9 0 | A B C D E F G H I J | shortcuts: 1 = 167, 2 = 201, 3 = 203, 4 = 204, 5 = 212, 6 = 213, 7 = 401, 8 = 402, 9 = 403, 0 = 400 |
| CH+ / CH- | = / - | next / previous channel in DStv's list: every channel, not just the shortcuts |
| up / down arrows | Up / Down (or Volume Up / Down) | volume (hold to keep going) |
| on/off | P (or Home / Power) | picture and sound off, or back on in half a second. DStv keeps playing meanwhile, using power and data, because a real start takes half a minute; the LG remote turns the TV off properly |
| mute | M (or Mute) | mute on / off |

The remote is set (SETUP + a code) to a TV brand the LG ignores, so only the
Pi acts on it. Number buttons with no channel yet show "That button is not set
up". The service log lists which button goes to which channel when it starts.

## Using it

- Press a channel's button. The TV turns on if needed and counts down with
  "📵 NOT ACCEPTING REMOTE INPUT 📵" messages, with "CHANNEL 203 IN 9 SECONDS"
  centred on a second line. If DStv is
  already playing a channel the Pi tuned, it takes about 10 seconds; otherwise
  (TV was off, or DStv was used by hand) it restarts DStv first, about 40.
- Channel and on/off buttons pressed while it's changing, or within 5 seconds
  of on/off finishing, are ignored, and the TV says "📵 NOT ACCEPTING REMOTE
  INPUT 📵" (nothing is shown while it's going off). Volume works any time.
- A button that isn't set up shows "That button is not set up".

Every step waits for the TV screen to show what it expects (the TV takes a
screenshot in about 0.1s, see `screen.py`): keys are only sent once the
channel grid has a highlighted tile, because keys sent while it's still
opening can hang the DStv app. The channel number on the player banner is read
back to confirm the change, and a wrong landing is corrected with a second
hop. `.last_channel` holds the channel last seen playing.

## Managing the service

```sh
sudo systemctl status thatha-tv      # is it running?
journalctl -u thatha-tv -f           # live log: receiver found, each button and channel change
```

From another computer on the home Wi-Fi, `scripts/` does the same over SSH
(run `scripts/setup-ssh.sh` once first; use Terminal, not an app without
Local Network access):

| Script | Does |
|---|---|
| `scripts/update.sh` | pull the latest code on the Pi and restart the service |
| `scripts/install-recovery.sh` | install the Wi-Fi watchdog (`recovery/`): if the Pi can't reach the router it resets Wi-Fi after 3 minutes, reloads the driver after 6 and reboots after 10. Also turns on the Pi's hardware watchdog (a locked-up Pi reboots within 14s) and the service's (systemd restarts it if its heartbeat stops for 60s, which it does when a button action has hung for 7 minutes); `--test` drops the Wi-Fi to check it comes back |
| `scripts/prepare-channels.sh` | play each number button's channel once, so they're all in Recently watched and quick to change to (about 3 minutes, TV on) |
| `scripts/restart.sh` | restart the service |
| `scripts/logs.sh` | show the log and follow it; `scripts/logs.sh 500` for more history |
| `scripts/channel.sh 212` | change channel (or `up`, `down`, `on`), showing each step |
| `scripts/status.sh` | running?, which code, what's playing, channels learned |
| `scripts/fetch-pictures.sh` | copy the screenshots saved when something couldn't be read into `pi-pictures/` |

If `thatha-tv.local` doesn't resolve, the scripts try `192.168.10.203` (set `PI_IP` if it has moved), or give the
Pi's address: `PI=thatha@192.168.10.x scripts/status.sh`. Scripts that need sudo read the Pi's password from
`RASBERRY_PI_PASSWORD` in `.env` (git-ignored), else ask for it.
The log is also kept in `~/thatha_tv/thatha_tv.log`, which survives reboots.

## Command line

```sh
.venv/bin/python live_tv.py        # default channel (203)
.venv/bin/python live_tv.py 201    # specific channel
.venv/bin/python live_tv.py on     # just turn the TV on
```

## Channel list

**Recently watched first.** DStv's Live TV opens on *Recently watched channels*. If the wanted channel's
number is on one of its tiles (`find_tile` in `screen.py`, samples in `tile_digits.npz`), it's played from
there; otherwise the Pi walks All Channels. The banner confirms the channel either way. `lineup.json` was
read off the TV itself on 2026-12-23, so don't overwrite it with `lineup.py`, which only guesses the tiles.

`lineup.json` has every DStv channel and its tile in Live TV > All channels
(4 to a row from 101), built by `lineup.py` from DStv's guide and checked
against tiles seen on the TV; see `lineup.py` for how sure each one is. CH+ and
CH- don't depend on it: they move one tile and find the ends of the list on
screen. Each time the banner shows a channel's number the Pi records its tile
in `seen_tiles.json`, so the list corrects itself as channels get watched.
`.venv/bin/python live_tv.py 401` goes to any channel in the list; `up` and
`down` step like CH+ and CH-.

## Changing the shortcuts

Number buttons 1-9 go to the channels in `SHORTCUTS` at the top of
`live_tv.py`, in that order, then button 0. Any channel in `lineup.json` works. Update `channel_card.html` (the
printable button-to-channel card: open it in a browser and print on A4 with
background graphics on) to match.
If a banner has a digit `screen.py` can't read yet, `live_tv.py` saves the
frame to `unread_banner.png`; add the digit's shape to `DIGITS` in `screen.py`.
Until then that channel is trusted from the grid rather than checked.
