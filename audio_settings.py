"""
audio_settings.py - system volume (via PulseAudio's pactl) and screen
brightness (via the Raspberry Pi touchscreen's backlight sysfs entry),
for the Settings page.

Both are best-effort and never raise - every function degrades to
None/False on failure so the UI can show "unavailable" instead of
crashing:

- Volume needs a working pactl + PulseAudio (the same WSLg audio bridge
  already required for TTS playback - see README's audio troubleshooting
  notes) or, on the Pi, PulseAudio/PipeWire running normally.
- Brightness only works on a Pi with the official touchscreen attached -
  that sysfs path doesn't exist on Windows/WSL, so get_brightness()
  returns None and set_brightness() returns False there. That's
  expected: the Settings slider is still there and usable, it just has
  no real effect until this runs on the Pi.
"""

import re
import subprocess

TIMEOUT = 3

BACKLIGHT_BRIGHTNESS_PATH = "/sys/class/backlight/rpi_backlight/brightness"
BACKLIGHT_MAX_PATH = "/sys/class/backlight/rpi_backlight/max_brightness"


def get_volume():
    """Returns 0-100, or None if pactl isn't available/working."""
    try:
        result = subprocess.run(
            ["pactl", "get-sink-volume", "@DEFAULT_SINK@"],
            capture_output=True, text=True, timeout=TIMEOUT, check=True)
        match = re.search(r"(\d+)%", result.stdout)
        return int(match.group(1)) if match else None
    except Exception:
        return None


def set_volume(percent):
    """Returns True/False. percent is clamped to 0-100."""
    percent = max(0, min(100, int(percent)))
    try:
        subprocess.run(
            ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{percent}%"],
            capture_output=True, timeout=TIMEOUT, check=True)
        return True
    except Exception:
        return False


def get_brightness():
    """Returns 0-100, or None if there's no Pi backlight to read (e.g.
    Windows/WSL testing)."""
    try:
        with open(BACKLIGHT_MAX_PATH) as f:
            max_value = int(f.read().strip())
        with open(BACKLIGHT_BRIGHTNESS_PATH) as f:
            current = int(f.read().strip())
        return round(current / max_value * 100) if max_value else None
    except Exception:
        return None


def set_brightness(percent):
    """Returns True/False. percent is clamped to 0-100. Always False on
    Windows/WSL - there's no backlight device to write to there."""
    percent = max(0, min(100, int(percent)))
    try:
        with open(BACKLIGHT_MAX_PATH) as f:
            max_value = int(f.read().strip())
        value = round(percent / 100 * max_value)
        with open(BACKLIGHT_BRIGHTNESS_PATH, "w") as f:
            f.write(str(value))
        return True
    except Exception:
        return False
