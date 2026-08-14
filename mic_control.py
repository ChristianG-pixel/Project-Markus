"""
mic_control.py - lets the Settings page mute/unmute Markus's microphone
without the dashboard needing to reach into assistant.py's pipeline
thread directly. Just a thread-safe flag both sides read/write.

Usage:
    import mic_control
    mic_control.set_muted(True)      # called from the dashboard's mic switch
    mic_control.is_muted()           # checked by assistant.py's listen loop
"""

import threading

_muted = threading.Event()


def set_muted(muted: bool):
    """Safe to call from any thread."""
    if muted:
        _muted.set()
    else:
        _muted.clear()


def is_muted() -> bool:
    """Safe to call from any thread."""
    return _muted.is_set()


def toggle() -> bool:
    """Flips the mute state and returns the new state. Safe to call from
    any thread."""
    if _muted.is_set():
        _muted.clear()
    else:
        _muted.set()
    return _muted.is_set()
