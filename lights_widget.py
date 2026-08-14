"""
lights_widget.py - Aidot smart light control and status, for voice
commands and the dashboard's Lights card.

Devices must already be set up in the official AiDot app first - this
logs in with the same account. See README.md "Lights widget setup".

Architecture note: unlike Spotify/weather (simple stateless HTTP calls),
Aidot bulbs are controlled over a persistent local TCP connection per
bulb, found via LAN UDP discovery - the assistant machine has to be on
the same network as the bulbs. So this module runs its own background
asyncio event loop (started once, via start_lights_loop()) that logs
in, discovers devices, and keeps them connected for as long as the
assistant runs - mirroring how Aidot's own Home Assistant integration
is built. The plain functions below (get_lights, turn_on, etc.) submit
work to that loop and block for the result, so they're safe to call
from any thread, same as everything else in this app. The first
command after startup may take a few seconds while a bulb is still
being discovered.

Environment variables (add to ~/.bashrc, same as your other integrations):
    AIDOT_USERNAME
    AIDOT_PASSWORD
    AIDOT_COUNTRY     (2-letter code, e.g. US - defaults to US)

Usage:
    import lights_widget
    lights_widget.start_lights_loop()             # call once, at startup

    lights_widget.get_lights()                      # -> [{"id","name","on","brightness",
                                                     #      "supports_color","color_hex","hue"}] or None
    lights_widget.turn_on(name=None, dev_id=None)    # both None means "all lights"
    lights_widget.turn_off(name=None, dev_id=None)
    lights_widget.set_brightness(50, name=None, dev_id=None)   # percent 0-100
    lights_widget.set_color(280, name=None, dev_id=None)       # hue 0-360, color bulbs only
    threading.Thread(target=lights_widget.lights_poll_loop, args=(dashboard,), daemon=True).start()

Targeting: dev_id (from get_lights()'s "id" field) picks one exact light -
that's what the dashboard's per-light controls use. name does fuzzy
matching on the light's display name - that's what voice commands use.
Leave both unset to affect every light at once.
"""

import asyncio
import colorsys
import json
import os
import threading
import time

import aiohttp
from aidot.client import AidotClient
from aidot.const import CONF_ACCESS_TOKEN, CONF_AES_KEY, CONF_DEVICE_LIST
from aidot.exceptions import AidotAuthFailed, AidotUserOrPassIncorrect

CACHE_PATH = os.path.expanduser("~/.cache-aidot-assistant.json")
CONNECT_TIMEOUT = 8    # seconds to wait for a bulb to be discovered+connected
CALL_TIMEOUT = CONNECT_TIMEOUT + 5
POLL_SECONDS = 20

_loop = None                  # the dedicated background event loop
_lights = {}                  # dev_id -> DeviceClient
_ready = threading.Event()    # set once initial login + device fetch finishes (success or failure)
_setup_error = None


def _load_token():
    try:
        with open(CACHE_PATH, "r") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _save_token(login_info):
    with open(CACHE_PATH, "w") as f:
        json.dump(login_info, f)


def _configured():
    return bool(os.environ.get("AIDOT_USERNAME") and os.environ.get("AIDOT_PASSWORD"))


def _extract_devices(raw):
    """The published aidot library has changed the shape of
    async_get_all_device()'s return value between versions - handle both
    a plain {dev_id: device} dict and one wrapped in CONF_DEVICE_LIST."""
    if isinstance(raw, dict) and CONF_DEVICE_LIST in raw:
        devices = raw[CONF_DEVICE_LIST]
    elif isinstance(raw, dict):
        devices = list(raw.values())
    else:
        devices = list(raw)

    # Only devices with a usable AES key can be controlled over the local
    # TCP protocol - that's the one reliable signal across API versions
    # (an explicit "type" field isn't guaranteed to be present).
    return [
        d for d in devices
        if d.get(CONF_AES_KEY) and d[CONF_AES_KEY][0] is not None
    ]


async def _setup():
    global _lights, _setup_error

    username = os.environ["AIDOT_USERNAME"]
    password = os.environ["AIDOT_PASSWORD"]
    country = os.environ.get("AIDOT_COUNTRY", "US")

    try:
        session = aiohttp.ClientSession()
        client = AidotClient(session=session, country_code=country,
                              username=username, password=password,
                              token=_load_token())
        client.set_token_fresh_cb(lambda: _save_token(client.login_info))

        if client.login_info.get(CONF_ACCESS_TOKEN) is None:
            await client.async_post_login()
            _save_token(client.login_info)

        raw = await client.async_get_all_device()
        lights = {}
        for device in _extract_devices(raw):
            device_client = client.get_device_client(device)  # kicks off discovery + connect
            lights[device_client.info.dev_id] = device_client
        _lights = lights
    except AidotUserOrPassIncorrect:
        _setup_error = "Aidot username/password were rejected - check them in ~/.bashrc."
    except Exception as e:
        _setup_error = f"Aidot setup failed: {e}"
    finally:
        _ready.set()


def _run_loop():
    global _loop
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    _loop = loop
    loop.create_task(_setup())
    loop.run_forever()


def start_lights_loop():
    """Call once at startup. Safe to call even if Aidot isn't configured -
    it just prints one message and does nothing."""
    if not _configured():
        print("Lights widget disabled: set AIDOT_USERNAME / AIDOT_PASSWORD "
              "in ~/.bashrc (see README.md).")
        return
    threading.Thread(target=_run_loop, daemon=True).start()


def _submit(coro):
    """Runs coro on the lights event loop from any thread and blocks for the
    result. Returns (result, error_message_or_None)."""
    if _loop is None:
        return None, "the lights widget isn't running (Aidot isn't set up)"
    if not _ready.wait(timeout=15):
        return None, "still logging into Aidot - try again in a moment"
    if _setup_error:
        return None, _setup_error
    future = asyncio.run_coroutine_threadsafe(coro, _loop)
    try:
        return future.result(timeout=CALL_TIMEOUT), None
    except Exception as e:
        return None, str(e)


async def _wait_connected(device_client, timeout=CONNECT_TIMEOUT):
    waited = 0.0
    while not device_client.connect_and_login and waited < timeout:
        await asyncio.sleep(0.25)
        waited += 0.25
    return device_client.connect_and_login


def _match(name=None, dev_id=None):
    """Picks which lights a command applies to. dev_id (exact) wins if it
    matches anything - that's what the dashboard's per-light controls use,
    since it's unambiguous. Otherwise falls back to fuzzy name matching
    (used by voice commands), and with neither, all lights."""
    lights = list(_lights.values())
    if dev_id:
        matches = [l for l in lights if l.info.dev_id == dev_id]
        if matches:
            return matches
    if not name:
        return lights
    needle = name.lower()
    matches = [l for l in lights if needle in l.info.name.lower()]
    return matches if matches else lights


def get_lights():
    """Returns a list of dicts, or None if Aidot isn't set up or the fetch
    failed:
        id             stable identifier - pass as dev_id to target this
                       exact light from the dashboard
        name           display name
        on             bool
        brightness     0-100
        supports_color bool - whether this bulb accepts async_set_rgbw
        color_hex      "#rrggbb" - current color if supports_color
        hue            0-360 - current color as hue, for a color slider
    """
    async def fn():
        result = []
        for l in _lights.values():
            r, g, b, _w = l.status.rgbw
            hue = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)[0] * 360
            result.append({
                "id": l.info.dev_id,
                "name": l.info.name,
                "on": bool(l.status.on),
                "brightness": round((l.status.dimming or 0) / 255 * 100),
                "supports_color": bool(l.info.enable_rgbw),
                "color_hex": "#{:02x}{:02x}{:02x}".format(r, g, b),
                "hue": round(hue),
            })
        return result

    result, err = _submit(fn())
    if err:
        print(f"Lights widget error: {err}")
        return None
    return result


def turn_on(name=None, dev_id=None):
    """Returns (ok, message). message is a comma-separated list of light
    names that were turned on, or an error reason on failure. Pass dev_id
    to target one exact light (what the dashboard buttons do); pass name
    for fuzzy voice-command matching; pass neither for all lights."""
    async def fn():
        done = []
        for l in _match(name, dev_id):
            if await _wait_connected(l):
                await l.async_turn_on()
                done.append(l.info.name)
        return done

    return _apply(fn())


def turn_off(name=None, dev_id=None):
    async def fn():
        done = []
        for l in _match(name, dev_id):
            if await _wait_connected(l):
                await l.async_turn_off()
                done.append(l.info.name)
        return done

    return _apply(fn())


def set_brightness(percent, name=None, dev_id=None):
    percent = max(0, min(100, percent))
    brightness_255 = round(percent / 100 * 255)

    async def fn():
        done = []
        for l in _match(name, dev_id):
            if await _wait_connected(l):
                await l.async_set_brightness(brightness_255)
                done.append(l.info.name)
        return done

    return _apply(fn())


def set_color(hue, name=None, dev_id=None):
    """hue is 0-360 (a color wheel angle - red=0, green=120, blue=240) at
    full saturation/brightness. Only affects bulbs that support color
    (info.enable_rgbw) - plain dimmable bulbs in the same group are
    silently skipped rather than erroring."""
    hue = float(hue) % 360
    r, g, b = colorsys.hsv_to_rgb(hue / 360, 1.0, 1.0)
    rgbw = (round(r * 255), round(g * 255), round(b * 255), 0)

    async def fn():
        done = []
        for l in _match(name, dev_id):
            if not l.info.enable_rgbw:
                continue
            if await _wait_connected(l):
                await l.async_set_rgbw(rgbw)
                done.append(l.info.name)
        return done

    return _apply(fn())


def _apply(coro):
    result, err = _submit(coro)
    if err:
        return False, err
    if not result:
        return False, "couldn't reach any matching light (still discovering, or it's offline)"
    return True, ", ".join(result)


def lights_poll_loop(dashboard):
    """Runs forever on its own thread, pushing light status to the dashboard.
    Safe to just call even if Aidot isn't set up/running - it'll simply do
    nothing until start_lights_loop() has finished a successful setup."""
    while True:
        if _ready.is_set() and not _setup_error:
            lights = get_lights()
            if lights is not None:
                dashboard.set_lights(lights)
        time.sleep(POLL_SECONDS)
