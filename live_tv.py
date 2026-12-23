import asyncio
import bisect
import json
import logging
import sys
import time
from pathlib import Path
import numpy as np
from aiowebostv import WebOsClient
from PIL import Image
from wakeonlan import wake
from screen import Screen, banner_channel, classify, find_tile, home, profiles, tab

TV_IP, TV_MAC = "192.168.10.232", "F4:14:BF:E7:D2:7C"
DSTV_ID = "com.multichoice.tvapp"
log = logging.getLogger("live_tv")
CLIENT_KEY = (Path(__file__).parent / ".lgtv_client_key").read_text().strip()
STATE_FILE = Path(__file__).parent / ".last_tile"      # grid tile last seen playing, for fast switching
UNREAD_BANNER = Path(__file__).parent / "unread_banner.png"  # saved when the banner has digits we can't read yet
LINEUP_FILE = Path(__file__).parent / "lineup.json"    # every channel's tile, built by lineup.py
SEEN_FILE = Path(__file__).parent / "seen_tiles.json"  # channel read off the banner at each tile, learned as we go
LAST_WATCHED = Path(__file__).parent / ".last_watched" # channel last played, for turning the TV back on to it
DEFAULT_CHANNEL = "203"
SHORTCUTS = ["167", "201", "203", "204", "212", "213", "401", "402", "403", "400"]  # number buttons 1-9, then 0
TRIES = 3                  # the quick way, then twice more from a fresh start of DStv

# Live TV > All channels lists every channel in ascending order, 4 tiles to a row, from 101 at
# tile 0. TILES maps each channel to its tile: lineup.json's, overridden by tiles where the
# banner has shown that channel. CONFIDENT are the ones to trust when correcting a wrong landing.
LINEUP = json.loads(LINEUP_FILE.read_text())
TILES = {c["number"]: c["tile"] for c in LINEUP}
CONFIDENT = {c["number"] for c in LINEUP if c["confidence"] != "unsure"}
SEEN = json.loads(SEEN_FILE.read_text()) if SEEN_FILE.exists() else {}

def clashes(number, tile, others):
    """Channels in `others` that can't be where they are if `number` is at `tile`: the list is in
    ascending order, one channel a tile, so tiles must rise with the numbers and by no more."""
    n = int(number)
    return [m for m, t in others.items() if m != number and
            ((int(m) - n) * (t - tile) <= 0 or abs(t - tile) > abs(int(m) - n))]

while True:                                               # drop learned tiles that clash with the rest,
    worst = max(SEEN, key=lambda n: len(clashes(n, SEEN[n], SEEN)), default=None)  # most clashes first
    if worst is None or not clashes(worst, SEEN[worst], SEEN):
        break
    del SEEN[worst]
TILES.update(SEEN); CONFIDENT.update(SEEN)
LAST_TILE = max(TILES.values()) + 20   # room for channels DStv has added since lineup.json was built

def position(number):
    """Where a channel number falls in the list's ascending order."""
    return bisect.bisect_left(sorted(int(n) for n in TILES), int(number))

def tile_of(number):
    """Best guess at a channel's tile: where the banner has shown it, else counted on from the
    nearest channel the banner has shown (the list's order holds even where its tiles are off,
    e.g. 401 sits 3 tiles later than lineup.json says), else lineup.json's."""
    if number in SEEN or not SEEN:
        return TILES.get(number, position(number))
    anchor = min(SEEN, key=lambda n: abs(position(n) - position(number)))
    return max(0, min(SEEN[anchor] + position(number) - position(anchor), LAST_TILE))

def number_at(tile):
    """Channel number at a tile, if we know it well enough to say so."""
    for number, t in SEEN.items():
        if t == tile:
            return number
    return next((n for n, t in TILES.items() if t == tile and n in CONFIDENT), None)

def remember(number, tile):
    """Banner showed `number` playing from `tile`. Channels learned before DStv last changed its list
    can't be right any more if they clash with that, so forget those."""
    old = clashes(number, tile, SEEN)
    if SEEN.get(number) != tile or old:
        for m in old:
            del SEEN[m]
        SEEN[number] = tile; TILES[number] = tile; CONFIDENT.add(number)
        SEEN_FILE.write_text(json.dumps(SEEN, indent=1, sort_keys=True) + "\n")

def neighbour(number, delta):
    """The next channel up or down from `number` in lineup.json, or None at the end."""
    numbers = sorted({int(n) for n in TILES} - {int(number)})
    i = bisect.bisect_left(numbers, int(number)) - (delta < 0)
    return str(numbers[i]) if 0 <= i < len(numbers) else None

def next_hop(channel, seen, tile, cold):
    """Tile to try for `channel` now the banner shows `seen` playing from `tile`, the tile we steered
    to. The highlight's column was checked on the way, so that is where we are, whatever was learned
    before: DStv adds and removes channels, which moves all the later ones. Learn from it only if we
    walked from 101 (`cold`) or it agrees with the rest: else where we started may have been wrong."""
    if cold or not clashes(seen, tile, SEEN):
        remember(seen, tile)
        to = tile_of(channel)
    else:
        to = tile + position(channel) - position(seen)
    if to == tile:                                        # a channel lineup.json doesn't have: one along
        to += 1 if int(channel) > int(seen) else -1
    return to

def power_on():
    """Wake the TV over the network (does nothing if it's already on). Sent a few times as Wi-Fi can drop one.

    macOS can refuse the global broadcast address, so each send is tried on its own.
    """
    for _ in range(3):
        for host in ("255.255.255.255", TV_IP.rsplit(".", 1)[0] + ".255", TV_IP):
            try:
                wake(TV_MAC, host=host)
            except OSError:
                pass
        time.sleep(0.5)

async def toast(tv, message):
    """Pop-up message on the TV, so whoever is watching knows what's happening."""
    try:
        await tv.send_message(message)
    except Exception:
        pass                                              # only a nicety, never worth failing over

async def press(tv, keys, delay=1):
    for key in keys:
        await tv.button(key); await asyncio.sleep(delay)

_tv = None   # the open connection to the TV, kept between changes by the buttons service

async def drop():
    """Close the kept connection: the TV went off, or it may no longer be in a state we know."""
    global _tv
    tv, _tv = _tv, None
    if tv is not None:
        try:
            await tv.disconnect()
        except Exception:
            pass

async def connect(step, wake=True, known_off=False):
    """The kept connection if the TV still answers on it (saves ~1s a change), else a new one,
    waking the TV and waiting for it only if `wake`. Returns (tv, was_off). `known_off`: the caller
    has just found it off, so don't spend another 3s finding out."""
    global _tv
    if _tv is not None:
        try:
            await asyncio.wait_for(_tv.get_power_state(), 2)
            return _tv, False
        except Exception:
            await drop()
    tv = WebOsClient(TV_IP, CLIENT_KEY, connect_timeout=3)
    try:
        if known_off:
            raise ConnectionError("the TV is off")
        await tv.connect()
        _tv = tv
        return tv, False
    except Exception:
        if not wake:
            raise
    step("TV not answering (off, or not on this network), sending wake-up")
    await asyncio.to_thread(power_on)
    for _ in range(20):
        tv = WebOsClient(TV_IP, CLIENT_KEY, connect_timeout=3)
        try:
            await tv.connect()
            _tv = tv
            return tv, True
        except Exception as err:
            last = err
            await asyncio.sleep(1)
    raise RuntimeError(f"Could not reach the TV at {TV_IP} after waking it: {last!r}")

def last_watched():
    return LAST_WATCHED.read_text().strip() if LAST_WATCHED.exists() else DEFAULT_CHANNEL

def channel_label(number):
    """How a channel is named in the pop-ups: 📺 CHANNEL 201. The TV's pop-up font has no bold, and
    fancy digits (keycaps, circled, bold) draw badly or as boxes, so the number stays plain."""
    return f"📺 CHANNEL {number}"

def grid_moves(src, dst):
    """Arrow presses that walk the All-channels highlight from one tile to another."""
    downs, rights = dst // 4 - src // 4, dst % 4 - src % 4
    return (["DOWN" if downs > 0 else "UP"] * abs(downs) +
            ["RIGHT" if rights > 0 else "LEFT"] * abs(rights))

async def move(scr, keys, col):
    """Move the grid highlight, and check it ends in column `col`.

    Only called once the grid is up and highlighting a tile: keys sent while it is still
    opening hang the app. From there a steady pace is fine. The grid keeps the highlighted row
    at the top, so only the column can be checked here; the banner confirms the rest.
    """
    for key in keys:                                      # 0.3s dropped one of 15 DOWNs once
        await scr.tv.button(key); await asyncio.sleep(0.4)
    focus = await scr.settled_grid()
    if focus[1] != col:
        raise RuntimeError(f"Grid highlight ended on {focus}, expected column {col}")

async def walk(scr, keys, tile):
    """Move the grid highlight to a tile and play it."""
    await move(scr, keys, tile % 4)
    await scr.tv.button("ENTER")

async def play_recent(scr, focus, spot, step):
    """In Recently watched channels, go from the highlighted tile to the one at `spot` and play it."""
    step(f"found it in Recently watched, at {spot}")
    await move(scr, grid_moves(focus[0] * 4 + focus[1], spot[0] * 4 + spot[1]), spot[1])
    await scr.tv.button("ENTER")

async def to_all_channels(scr, step):
    """From the Recently watched tab's label to All Channels, with 101 highlighted."""
    await press(scr.tv, ["RIGHT"], delay=0.8)
    await scr.tv.button("DOWN")                           # > 101
    focus, frame = await scr.wait_for("grid", 6)
    if focus != (0, 0) or tab(frame) == "recent":
        raise RuntimeError(f"Grid opened with tile {focus} highlighted, expected 101 at the top left")
    step("grid ready")

DO_NOT_TOUCH = "⏳ DO NOT TOUCH ANYTHING ⏳"

def text_width(text):
    """Rough width in screenshot pixels of capitals in the toast's font, measured on this TV."""
    return sum(4.1 if c in " ·" else 18 if ord(c) > 0x2000 else 4.5 if c == "I" else 12 if c in "MW"
               else 8.4 if c.isdigit() else 9.2 for c in text)

def two_lines(first, second):
    """Toast text as two centred lines. Toasts are a fixed-width box with left-aligned text that
    ignores line breaks (and HTML), and the font has no bold. So each line is joined with
    non-breaking spaces, too long to share a line with the other so the box wraps between them,
    and pushed right with non-breaking spaces (4.1px each) to centre it in the box's 394px."""
    nb = "\u00a0"
    lines = []
    for line in (first, second):
        pad = max(0, round((197 - text_width(line) / 2) / 4.1))
        lines.append(nb * pad + nb.join(line.split()))
    return " ".join(lines)

class Countdown:
    """'Please wait' toasts while the channel changes. The TV shows one toast at a time for about
    3 seconds and queues the rest, so a new one goes in every 3 seconds, and only while it will
    still be true when it appears. Toasts are LG's grey box (no colours, icons or bold on this TV,
    and anything full-screen would take DStv out of the foreground), so capitals, the colour
    hourglass and centring are what make it stand out."""
    SHOWN_FOR = 3

    def __init__(self, tv, what, seconds, opening=None):
        self.task = asyncio.ensure_future(self.run(tv, what, seconds, opening))

    async def run(self, tv, what, seconds, opening):
        """`opening` replaces the first message's second line."""
        remaining, first = seconds, True
        while remaining > self.SHOWN_FOR:
            text = two_lines(DO_NOT_TOUCH, (opening or f"CHANGING TO {what} · {round(remaining)} SECONDS") if first
                             else f"{what} IN {round(remaining)} SECONDS")
            try:
                await tv.request("system.notifications/createToast", {"message": text})
            except Exception:
                return                                    # a message is a nicety, never a reason to fail
            first = False
            await asyncio.sleep(self.SHOWN_FOR); remaining -= self.SHOWN_FOR

    def stop(self):
        self.task.cancel()

async def open_grid(scr, playing, step):
    """DStv is playing a known tile: BACK reopens the grid with that tile highlighted."""
    for _ in range(100):                                  # BACK is ignored while the stream is starting,
        kind, _ = classify(await scr.grab())              # and untested with the banner up: wait both out
        if kind not in ("player", "loading"):
            break
        await asyncio.sleep(0.1)
    await scr.tv.button("BACK")
    try:
        focus, scr.frame = await scr.wait_for("grid", 8)  # slow for a minute or two after the TV turns on:
                                                          # a second BACK then would leave the grid
    except TimeoutError:
        kind, _ = classify(await scr.grab())
        if kind not in ("dark", "player", "loading"):
            raise                                         # BACK did something else: don't press again blind
        await scr.tv.button("BACK")                       # still on the picture: a stream that was still
        focus, scr.frame = await scr.wait_for("grid", 8)  # starting ignored the first BACK
    if tab(scr.frame) == "recent":
        return focus                                      # it was played from Recently watched
    if focus[1] != playing % 4:
        raise RuntimeError(f"Grid opened on column {focus[1]}, but tile {playing} is in column {playing % 4}")
    step("grid ready")
    return None

async def leave_recent(scr, focus, step):
    """From a tile in Recently watched channels to 101 in All Channels."""
    await press(scr.tv, ["UP"] * (focus[0] + 1), delay=0.6)
    if not await scr.wait_until(lambda a: classify(a)[0] != "grid" and tab(a) == "recent", 3):
        raise RuntimeError("Couldn't get back up to the Recently watched label")
    await to_all_channels(scr, step)

async def switch(scr, playing, tile, step, channel=None):
    """Go to `tile` from the one playing; or, if Recently watched is what opens and has `channel` in
    it, play it from there. Returns how it went: 'grid', 'recent', or 'top' (walked from 101)."""
    focus = await open_grid(scr, playing, step)
    if focus is None:
        await walk(scr, grid_moves(playing, tile), tile)
        return "grid"
    if channel:
        focus = await scr.settled_grid()                  # sets scr.frame
        spot = find_tile(scr.frame, channel, focus)
        if spot:
            await play_recent(scr, focus, spot, step)
            return "recent"
    await leave_recent(scr, focus, step)
    await walk(scr, grid_moves(0, tile), tile)
    return "top"

async def step_tile(scr, playing, delta, step):
    """CH+/CH-: play the next or previous tile, or None at either end of the list (the same
    channel plays on). No channel list needed: the end shows on screen, as a RIGHT that doesn't
    move the highlight or a DOWN that doesn't scroll the grid."""
    focus = await open_grid(scr, playing, step)
    if focus is not None:                                 # find the channel in All Channels first
        await leave_recent(scr, focus, step)
        await move(scr, grid_moves(0, playing), playing % 4)
    col, tile = playing % 4, playing + delta
    if tile < 0:
        end = True                                        # 101 is the first; UP from it leaves the grid
    elif tile // 4 == playing // 4:                       # same row: one step sideways
        await scr.tv.button("RIGHT" if delta > 0 else "LEFT")
        focus = await scr.settled_grid()
        end = focus[1] == col
        if not end and focus[1] != tile % 4:
            raise RuntimeError(f"Grid highlight ended on {focus}, expected column {tile % 4}")
    else:                                                 # next or previous row, then to its far end
        await scr.settled_grid()
        before = scr.frame
        await scr.tv.button("DOWN" if delta > 0 else "UP")
        await scr.settled_grid()
        end = np.abs(scr.frame - before).mean() < 3
        if not end:
            await walk(scr, ["LEFT" if delta > 0 else "RIGHT"] * 3, tile)
            return tile
    await scr.tv.button("ENTER")                          # plays the highlighted tile
    return None if end else tile

async def cold_start(tv, scr, tile, step, channel=None):
    """Restart DStv so we always walk from the same screen, whatever state the app was in. Live TV
    opens on Recently watched channels: if `channel` is there it's played from there ('recent'),
    else from All Channels, walking from 101 ('top'). Each wait ends when the next screen is up, or
    after the time that has always been enough."""
    try:
        await tv.close_app(DSTV_ID); await asyncio.sleep(1.5)
    except Exception:
        pass                                              # wasn't running
    await tv.launch_app(DSTV_ID)
    for _ in range(60):                                   # wait only as long as DStv takes to come up
        await asyncio.sleep(0.25)
        if tv.tv_state.current_app_id == DSTV_ID:
            break
    step("DStv in foreground")
    await scr.wait_until(profiles, 5)                     # splash screen > profile screen
    await asyncio.sleep(0.5)
    await tv.button("ENTER")                              # the first profile
    await asyncio.sleep(0.3)
    await scr.wait_until(home, 4)
    await asyncio.sleep(0.3)
    step("profile chosen")
    await press(tv, ["LEFT", "DOWN", "DOWN"], delay=0.6)
    await tv.button("ENTER")                              # Live TV
    spot = None
    def loaded(a):
        nonlocal spot
        if tab(a) != "recent" or classify(a)[0] != "other" or (a[225:245, 95:290].mean(axis=2) > 120).sum() < 60:
            return False
        spot = find_tile(a, channel) if channel else None
        return True
    ready = await scr.wait_until(loaded, 6)
    if ready and channel and spot is None:                # the numbers may still have been fading in
        await scr.wait_until(loaded, 0.5)
    if spot:
        await tv.button("DOWN")
        focus, _ = await scr.wait_for("grid", 6)
        await play_recent(scr, focus, spot, step)
        return "recent"
    await to_all_channels(scr, step)
    await walk(scr, grid_moves(0, tile), tile)
    return "top"

async def landed(scr, step):
    """Wait for the player banner and read the channel number off it; None if it can't be read."""
    _, frame = await scr.wait_for("player", 20)
    number = banner_channel(frame)
    for _ in range(10):                                   # the banner stays up a few seconds: try more frames
        if number is not None:
            break
        a = await scr.grab()
        if classify(a)[0] == "player":
            frame, number = a, banner_channel(a)
    if number is None:
        Image.fromarray(frame.astype("uint8")).save(UNREAD_BANNER)
        step(f"banner has digits we can't read yet, saved {UNREAD_BANNER.name}")
    return number

class Landed(RuntimeError):
    """Ended on the wrong channel, but one whose tile we know, so the next go can start from it."""
    def __init__(self, message, tile):
        super().__init__(message); self.tile = tile

async def attempt(tv, playing, tile, channel, delta, what, step, opening=None, recent=True):
    """One go at playing `tile`: from the grid if `playing` (the tile DStv is on) is known, else by
    restarting DStv. Returns the tile playing at the end. CH+/CH- (no `channel`) may stay put at
    either end of the list."""
    if playing is None:
        moves = tile // 4 + tile % 4
    elif channel:
        moves = len(grid_moves(playing, tile))
    else:
        moves = 1 if tile // 4 == playing // 4 else 4
    scr = Screen(tv)
    # Measured: the grid opens in ~3s, moves take 0.4s each, the stream starts ~6.5s after ENTER
    if playing is None and channel == last_watched():     # it'll be in Recently watched
        moves = 0
    countdown = Countdown(tv, what, (4 if playing is not None else 19) + 0.4 * moves + 7, opening)
    try:
        if playing is None:
            via = await cold_start(tv, scr, tile, step, channel if recent else None)
        elif channel:
            via = await switch(scr, playing, tile, step, channel if recent else None)
        else:
            was, beside = last_watched(), neighbour(last_watched(), delta)
            via, tile = "grid", await step_tile(scr, playing, delta, step)
            if tile is None:
                tile = playing
                step("end of the list")
                countdown.stop()
                await toast(tv, two_lines("⏳ NO MORE CHANNELS THIS WAY ⏳", "STAYING ON THIS CHANNEL"))
        step("ENTER, waiting for the picture")
        seen = await landed(scr, step)
        if via == "recent" and seen:                      # says nothing about where it is in All Channels
            tile = tile_of(seen)
        if not channel and seen and beside and not (      # CH+/CH- set off from the wrong tile, as DStv's
                min(int(was), int(beside)) <= int(seen) <= max(int(was), int(beside))):  # list has changed
            channel = beside
        low, high = -1, LAST_TILE + 1                     # tiles known to be before and after the channel
        for _ in range(8):                                # landed on the wrong channel: hop to the right one
            if not channel or seen in (channel, None):
                break
            if via == "recent":                           # misread a tile: go by All Channels instead
                step(f"landed on {seen}, going to All Channels")
                tile = tile_of(channel)
                via = await switch(scr, tile_of(seen), tile, step)
                seen = await landed(scr, step)
                continue
            to = next_hop(channel, seen, tile, via == "top")
            if int(seen) < int(channel):
                low = tile
            else:
                high = tile
            to = max(low + 1, min(to, high - 1))
            if to >= high:
                break                                     # nothing left between them: it isn't in the list
            step(f"landed on {seen}, going on to tile {to}")
            if await switch(scr, tile, to, step) == "top":
                via = "top"
            tile, seen = to, await landed(scr, step)
        if seen and via != "recent" and (via == "top" or not clashes(seen, tile, SEEN)):
            remember(seen, tile)
        if channel and seen is None:
            raise RuntimeError(f"Couldn't read the banner to check it's {channel}")  # never assume: go again
        if channel and seen != channel:
            raise Landed(f"Wanted {channel} but the TV is showing {seen}", tile)
        if seen is None:                                  # CH+/CH-: playing, but where is unknown, so the
            STATE_FILE.unlink(missing_ok=True)            # next change starts from a fresh start of DStv
            step(f"playing tile {tile}, but couldn't read the banner to check which channel")
            return tile
        STATE_FILE.write_text(f"{tile}\n")
        LAST_WATCHED.write_text(f"{seen}\n")
        step(f"playing tile {tile}: {seen}, checked on the banner")
        return tile
    except Landed as err:
        STATE_FILE.write_text(f"{err.tile}\n")
        raise
    except BaseException:
        STATE_FILE.unlink(missing_ok=True)                # state unknown, the next go starts fresh
        raise
    finally:
        countdown.stop()
        await scr.close()

async def main(channel=None, delta=0, resuming=False):
    """Play `channel`, or with delta +1/-1 the next/previous channel in the list (CH+/CH-).
    `resuming`: it's the channel last watched, being put back on by the on/off button.

    If a go fails it tries again from a fresh start of DStv, which works from any state the app
    is in, so a failure only shows if all TRIES fail."""
    t0 = time.monotonic()
    def step(msg): log.info(f"[{time.monotonic() - t0:5.1f}s] {msg}")
    tv, was_off = await connect(step, known_off=resuming)
    step("connected")
    playing = int(STATE_FILE.read_text()) if STATE_FILE.exists() else None
    if was_off and playing is not None:                   # DStv usually stays in memory while the TV is
        for _ in range(20):                               # off and comes back on the same channel: much
            if tv.tv_state.current_app_id:                # quicker than starting it again. Anything else
                break                                     # up (an input with no signal): start DStv now
            await asyncio.sleep(0.25)
    if tv.tv_state.current_app_id != DSTV_ID:
        playing = None
    if delta and playing is None:
        channel = DEFAULT_CHANNEL                         # nothing known to step from: start at the usual one
        step(f"not sure what's playing, going to {channel}")
    if channel:
        tile = tile_of(channel)
        if playing == tile and not was_off and last_watched() == channel:
            step(f"already on {channel}")
            return
        what = channel_label(channel)
    else:
        tile = playing + delta
        what = channel_label(number_at(tile)) if number_at(tile) else ("THE NEXT CHANNEL" if delta > 0 else "THE PREVIOUS CHANNEL")
    opening = "🌅 WAKING UP · NEXT TIME IS QUICKER" if playing is None else None
    if resuming:
        what = f"YOUR LAST WATCHED CHANNEL {channel}"
        opening = f"CHANGING TO {what}"
    if was_off:
        await toast(tv, two_lines("👋 HELLO B.A. 👋", f"SWITCHING TO THE CHANNEL YOU LAST USED: {channel}" if resuming
                                  else "YOUR TV IS TURNING ON"))
    for go in range(1, TRIES + 1):
        try:
            return await attempt(tv, playing, tile, channel, delta, what, step, opening, recent=go == 1)
        except Exception as err:
            await drop()
            if go == TRIES:
                raise
            tv, _ = await connect(step)
            if isinstance(err, Landed) and channel and tv.tv_state.current_app_id == DSTV_ID:
                step(f"{err}, going on from there")       # the quick way again, from where it is
                playing, tile = err.tile, tile_of(channel)
            else:
                step(f"that didn't work ({err!r}), trying again from a fresh start of DStv")
                playing, tile = None, max(0, min(tile, LAST_TILE))
            opening = "ALMOST THERE · JUST A LITTLE LONGER"
        except BaseException:
            await drop()
            raise

async def once(**target):
    """main() from the command line: don't leave the connection open at exit."""
    try:
        await main(**target)
    finally:
        await drop()

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    arg = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_CHANNEL
    if arg == "on":
        sys.exit(power_on())
    if arg not in TILES and arg not in ("up", "down"):
        sys.exit(f"Unknown channel {arg!r}: use a DStv channel number (see lineup.json), up, down or on")
    try:
        asyncio.run(once(delta=1) if arg == "up" else once(delta=-1) if arg == "down" else once(channel=arg))
    except RuntimeError as err:
        sys.exit(str(err))
