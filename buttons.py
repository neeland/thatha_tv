"""Changes channel, volume, mute and power from the One For All remote.

The remote's IR is picked up by a Flirc USB receiver plugged into the Pi, which
turns each button into a key press. The Flirc is programmed (Full Keyboard) so:

    1-9, 0          a-j            number buttons: live_tv.SHORTCUTS, in that order
    CH+ / CH-       = / -          next / previous channel in DStv's list, any channel
    up / down       Up / Down      volume (Volume Up / Volume Down work too)
    on/off          P              TV off if on, on if off (Home or Power work too)
    mute            M              mute on/off (Mute works too)

While the TV is changing channel, channel and power buttons are ignored and the
TV says "📵 not accepting remote input 📵"; volume and mute still work.
"""
import asyncio
import logging
import os
import socket
from logging.handlers import RotatingFileHandler
import time
from pathlib import Path
import evdev
from evdev import ecodes
import live_tv

NUMBER_KEYS = [ecodes.ecodes[f"KEY_{c}"] for c in "ABCDEFGHIJ"]   # remote buttons 1-9, 0
CHANNEL_KEYS = dict(zip(NUMBER_KEYS, live_tv.SHORTCUTS))
STEP_KEYS = {k: +1 for k in (ecodes.KEY_EQUAL, ecodes.KEY_KPPLUS, ecodes.KEY_PAGEUP, ecodes.KEY_CHANNELUP)}
STEP_KEYS.update({k: -1 for k in (ecodes.KEY_MINUS, ecodes.KEY_KPMINUS, ecodes.KEY_PAGEDOWN, ecodes.KEY_CHANNELDOWN)})
MUTE_KEYS = {ecodes.KEY_M, ecodes.KEY_MUTE}
VOLUME_KEYS = {ecodes.KEY_VOLUMEUP: "volume_up", ecodes.KEY_UP: "volume_up",     # the remote's up and down
               ecodes.KEY_VOLUMEDOWN: "volume_down", ecodes.KEY_DOWN: "volume_down"}  # arrows, as either key
POWER_KEYS = {ecodes.KEY_P, ecodes.KEY_HOME, ecodes.KEY_HOMEPAGE, ecodes.KEY_POWER, ecodes.KEY_SLEEP}
CHANGE_TIMEOUT = 300              # seconds before giving up on a stuck channel change, retries included
WAIT_MESSAGE_EVERY = 5            # seconds between "please wait" pop-ups, so they don't pile up
RETRY_AFTER_FAILURE = 120         # seconds after a change failed in which on/off tries it again rather than going off
POWER_TIMEOUT = CHANGE_TIMEOUT + 30   # on/off as a whole, turning on to a channel included
STUCK_AFTER = CHANGE_TIMEOUT + 120    # busy this long means something hung: stop telling systemd all is
                                      # well, so it restarts the service (WatchdogSec in its unit)
POWER_SETTLE = 5                  # seconds after on/off has finished before any channel or power press is taken:
                                  # a second press while the TV is still going off or on restarted DStv in a loop

log = logging.getLogger("buttons")
PREPARE = Path(__file__).parent / ".prepare"         # scripts/prepare-channels.sh asks for prepare() with this
LOG_FILE = Path(__file__).parent / "thatha_tv.log"   # kept across reboots

def key_name(code):
    name = ecodes.KEY.get(code, str(code))
    return name if isinstance(name, str) else name[-1]  # some codes have several names

def is_remote(device):
    """The Flirc shows up as several devices (keyboard, media keys, system keys such as power),
    so take every one of them, plus any other keyboard; this skips mice and things like the
    Pi 5's power button."""
    keys = device.capabilities().get(ecodes.EV_KEY, [])
    return "flirc" in device.name.lower() or ecodes.KEY_A in keys or ecodes.KEY_VOLUMEUP in keys

async def say(message):
    """Pop-up on the TV (does nothing if the TV is off)."""
    try:
        tv, _ = await live_tv.connect(log.info, wake=False)
        await live_tv.toast(tv, message)
    except Exception:
        pass

class Remote:
    def __init__(self):
        self._busy, self.busy_since = None, None
        self.busy = None          # what's being changed to ("CHANNEL 203", "THE NEXT CHANNEL"), or "power"
        self.adjusting = False    # a volume step is on its way to the TV
        self.last_message = 0
        self.preparing = False    # going through the number buttons' channels
        self.waiting = None       # a button pressed meanwhile, for when the current channel is up
        self.failed_at = None     # when the last channel change failed, so on/off can try it again
        self.failed = None        # and what it was changing to
        self.tasks = set()        # keeps pop-ups and changes alive until they finish

    @property
    def busy(self):
        return self._busy

    @busy.setter
    def busy(self, value):
        if value and not self._busy:
            self.busy_since = time.monotonic()
        self._busy = value

    async def heartbeat(self):
        """Tell systemd every few seconds that buttons are still being handled. If the program locks up, or
        stays busy far longer than anything takes, the heartbeat stops and systemd restarts it."""
        address = os.environ.get("NOTIFY_SOCKET")
        if not address:
            return                                            # not run by systemd with a watchdog
        if address.startswith("@"):
            address = "\0" + address[1:]                     # abstract socket
        stuck_logged = False
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            while True:
                stuck = self.busy and time.monotonic() - self.busy_since > STUCK_AFTER
                if not stuck:
                    try:
                        sock.sendto(b"WATCHDOG=1", address)
                    except OSError:
                        log.exception("Heartbeat to systemd failed")
                elif not stuck_logged:
                    stuck_logged = True
                    log.error("Stuck on %s for %ds: letting systemd restart the service", self.busy, STUCK_AFTER)
                await asyncio.sleep(5)

    def spawn(self, coro):
        task = asyncio.ensure_future(coro)
        self.tasks.add(task); task.add_done_callback(self.tasks.discard)

    def message(self, text):
        """Pop-up, at most one every few seconds so a held or mashed button doesn't flood the TV."""
        now = time.monotonic()
        if now - self.last_message > WAIT_MESSAGE_EVERY:
            self.last_message = now
            self.spawn(say(text))

    def press(self, code, held=False):
        if not held:
            log.info("Pressed %s", key_name(code))
        if code in MUTE_KEYS:
            if not held and not self.adjusting:
                self.adjusting = True
                self.spawn(self.mute())
        elif code in VOLUME_KEYS:
            if not self.adjusting:                            # drop repeats while one is still being sent
                self.adjusting = True
                self.spawn(self.volume(VOLUME_KEYS[code]))
        elif held:
            pass                                              # only volume repeats while a button is held
        elif self.preparing:
            self.waiting = code
            self.message(live_tv.two_lines(live_tv.DO_NOT_TOUCH, "ONE MOMENT PLEASE"))
        elif self.busy == "power" and live_tv.RESTING.exists():
            pass                                              # going off: no pop-up, it would show on turning on
        elif self.busy:
            self.message(live_tv.two_lines(live_tv.DO_NOT_TOUCH, "THE TV IS TURNING ON OR OFF" if self.busy == "power"
                                           else f"STILL CHANGING TO {self.busy}"))
        elif code in POWER_KEYS:
            self.busy = "power"
            self.spawn(self.power())
        elif code in CHANNEL_KEYS:
            channel = CHANNEL_KEYS[code]
            self.busy = live_tv.channel_label(channel)
            self.spawn(self.change(self.busy, channel=channel))
        elif code in STEP_KEYS:
            delta = STEP_KEYS[code]
            self.busy = "THE NEXT CHANNEL" if delta > 0 else "THE PREVIOUS CHANNEL"
            self.spawn(self.change(self.busy, delta=delta))
        else:
            log.info("Button %s is not set up", key_name(code))
            self.message("That button is not set up")

    async def prepare(self):
        """Play each number button's channel once, so they're all in Recently watched, where changing to
        them is quickest. Ends on the channel it began on, and stops early if a button is pressed."""
        try:
            tv, _ = await live_tv.connect(log.info, wake=False)
        except Exception:
            log.info("Prepare: the TV is off, not doing it")
            self.busy = None
            return
        self.preparing, resting, first = True, live_tv.RESTING.exists(), live_tv.last_watched()
        channels = [c for c in reversed(live_tv.SHORTCUTS) if c != first] + [first]
        done = 0
        try:
            for channel in channels:
                if self.waiting is not None:
                    break
                self.busy = live_tv.channel_label(channel)
                done += await self.change(self.busy, channel=channel)
            log.info("Prepare: finished, %d of %d channels", done, len(channels))
            if resting and self.waiting is None:
                tv, _ = await live_tv.connect(log.info, wake=False)
                await live_tv.rest(tv)
        except Exception:
            log.exception("Prepare: stopped")
        finally:
            code, self.waiting, self.preparing, self.busy = self.waiting, None, False, None
            if code is not None:
                self.press(code)

    async def rouse(self):
        """A channel button while the picture is off: bring it back first."""
        if live_tv.RESTING.exists():
            try:
                tv, _ = await live_tv.connect(log.info, wake=False)
            except Exception:
                return                                        # really off: main() wakes it
            if not await live_tv.wake_up(tv):
                live_tv.STATE_FILE.unlink(missing_ok=True)

    async def mind_sound(self):
        """If the picture was brought back some other way (the LG remote, or the TV went off and on),
        put the sound back too. Never stops: a surprise is logged and it carries on."""
        while True:
            try:
                await self.mind_sound_once()
            except Exception:
                log.exception("Checking the sound failed")
                await asyncio.sleep(10)

    async def mind_sound_once(self):
        while True:
            await asyncio.sleep(2)
            if PREPARE.exists() and not self.busy:
                PREPARE.unlink(missing_ok=True)
                self.busy = "prepare"
                self.spawn(self.prepare())
                continue
            if self.busy or self.adjusting or not live_tv.RESTING.exists():
                continue
            try:
                async with asyncio.timeout(30):               # a TV that stops answering can't stop this for good
                    tv, _ = await live_tv.connect(log.info, wake=False)
                    if not self.busy and not await live_tv.screen_off(tv):
                        await tv.set_mute(False)
                        live_tv.RESTING.unlink(missing_ok=True)
                        log.info("Picture was turned back on without the Pi: sound back on")
            except Exception:
                await asyncio.sleep(5)                        # really off

    async def volume(self, step):
        if live_tv.RESTING.exists():
            self.adjusting = False
            return
        try:
            tv, _ = await live_tv.connect(log.info, wake=False)
            await getattr(tv, step)()
        except Exception:
            pass                                              # TV off: nothing to turn up
        finally:
            self.adjusting = False

    async def mute(self):
        if live_tv.RESTING.exists():
            self.adjusting = False
            return
        try:
            tv, _ = await live_tv.connect(log.info, wake=False)
            await tv.set_mute(not await tv.get_muted())
        except Exception:
            log.exception("Mute failed")
        finally:
            self.adjusting = False

    async def power(self):
        """on_off(), given up on if it takes too long, so the buttons can never stay ignored."""
        try:
            async with asyncio.timeout(POWER_TIMEOUT):
                await self.on_off()
        except TimeoutError:
            log.error("On/off took over %ds, given up", POWER_TIMEOUT)
        finally:
            self.busy = None

    async def on_off(self):
        """On/off: blank the picture and sound (DStv plays on), or bring them back. If the TV is really
        off, turn it on straight to the last channel watched."""
        try:
            try:
                tv, _ = await live_tv.connect(log.info, wake=False)
                if await live_tv.standby(tv):             # looks off, answers anyway: it can't be blanked,
                    log.info("The TV is in standby")      # only woken (mind_sound unmutes it after)
                    raise ConnectionError("standby")
            except Exception:
                channel = live_tv.last_watched()
                log.info("Turning the TV on, to %s", channel)
                self.busy = live_tv.channel_label(channel)
                await self.change(self.busy, channel=channel, resuming=True)  # wakes the TV, then starts DStv on it
                return
            if live_tv.RESTING.exists() or await live_tv.screen_off(tv):
                playing = await live_tv.wake_up(tv)
                log.info("Picture and sound back on, DStv %s", "still playing" if playing else "had stopped")
                channel = live_tv.last_watched()
                if playing:
                    await live_tv.toast(tv, live_tv.two_lines("👋 HELLO B.A. 👋", f"YOU ARE WATCHING CHANNEL {channel}"))
                else:
                    live_tv.STATE_FILE.unlink(missing_ok=True)    # start DStv afresh
                    self.busy = live_tv.channel_label(channel)
                    await self.change(self.busy, channel=channel)
                return
            if self.failed_at and time.monotonic() - self.failed_at < RETRY_AFTER_FAILURE:
                target = self.failed                      # "press the button again" was just on screen: do
                log.info("The last change failed: trying %s again", target)  # that, don't blank it
                self.busy = live_tv.channel_label(target["channel"]) if target.get("channel") else "THE NEXT CHANNEL"
                await self.change(self.busy, **target)
                return
            log.info("Picture and sound off, DStv plays on")
            await live_tv.rest(tv)
        except Exception:
            log.exception("On/off failed")
        finally:
            # finish off (or on) first: ignore presses until the TV has settled, whichever way it went
            self.busy = "power"
            await asyncio.sleep(POWER_SETTLE)
            self.busy = None

    async def change(self, what, **target):
        log.info("Changing to %s", target)
        try:
            async with asyncio.timeout(CHANGE_TIMEOUT):
                await self.rouse()
                await live_tv.main(**target)
            log.info("Done: %s", target)
            self.failed_at = None
            return True
        except Exception:
            log.exception("Changing to %s failed", target)
            self.failed_at, self.failed = time.monotonic(), target
            await say(live_tv.two_lines("⏳ SORRY, THAT DIDN'T WORK ⏳", "PLEASE PRESS THE BUTTON AGAIN"))
            return False
        finally:
            self.busy = None

async def listen(device, remote):
    log.info("Using %s (%s)", device.name, device.path)
    try:
        device.grab()                                         # keep key presses away from the Pi's own console
    except OSError:
        pass
    try:
        async for event in device.async_read_loop():
            if event.type == ecodes.EV_KEY and event.value:   # 1 pressed, 2 repeating while held
                remote.press(event.code, held=event.value == 2)
    except OSError:
        log.info("Lost %s", device.name)                      # unplugged, or receiver reset

async def main():
    remote = Remote()
    remote.spawn(remote.mind_sound())
    remote.spawn(remote.heartbeat())
    listening = {}
    while True:                                               # pick up the receiver whenever it's plugged in
        for path in evdev.list_devices():
            if path in listening:
                continue
            try:
                device = evdev.InputDevice(path)
            except OSError:
                continue
            if not is_remote(device):
                device.close()
                continue
            task = asyncio.ensure_future(listen(device, remote))
            task.add_done_callback(lambda _, p=path: listening.pop(p, None))
            listening[path] = task
        await asyncio.sleep(3)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", handlers=[
        logging.StreamHandler(),                              # the journal, which a reboot clears
        RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=2)])
    for key, channel in CHANNEL_KEYS.items():
        log.info("Button %s (%s): channel %s", "1234567890"[NUMBER_KEYS.index(key)], key_name(key), channel)
    log.info("CH+ = and CH- -, volume Up/Down, on/off P (or Home), mute M")
    asyncio.run(main())
