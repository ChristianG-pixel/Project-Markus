"""
assistant_face.py - simple terminal "face" for the voice assistant.

Works over plain stdout (no curses), so it runs the same way in a WSL2
bash terminal on your desktop or an SSH session on the Pi. No extra
pip installs needed - only uses the Python standard library.

States:
    idle       - resting face
    listening  - wake word detected / capturing audio
    thinking   - sent to STT/LLM, waiting on a response (thought bubble grows)
    speaking   - TTS is playing (mouth animates open/closed)

Basic usage:
    from assistant_face import AssistantFace

    face = AssistantFace()
    face.start()                 # begins the animation in a background thread

    face.set_state("listening")  # call this when wake word fires
    face.set_state("thinking")   # call this once audio goes to STT/LLM
    face.set_state("speaking")   # call this when Piper starts playing audio
    face.set_state("idle")       # call this when Piper finishes playing

    face.stop()                  # stop the thread and clear the line

If you don't have an easy "TTS finished" callback yet, use speak_for()
instead, which just animates for N seconds then goes back to idle:

    speak_for(face, 2.5)
"""

import sys
import time
import threading


class AssistantFace:
    FRAMES = {
        "idle": [
            "( -_- )",
        ],
        "listening": [
            "( o_o )",
            "( O_O )",
        ],
        "thinking": [
            "( -_- )   o",
            "( -_- )   oO",
            "( -_- )   oOo",
            "( -_- )   oOO",
        ],
        "speaking": [
            "( ^_^ )",
            "( ^o^ )",
            "( ^O^ )",
            "( ^o^ )",
        ],
    }

    INTERVAL = {
        "idle": 0.8,
        "listening": 0.3,
        "thinking": 0.35,
        "speaking": 0.15,
    }

    VALID_STATES = tuple(FRAMES.keys())

    def __init__(self):
        self._state = "idle"
        self._frame_index = 0
        self._running = False
        self._thread = None
        self._lock = threading.Lock()

    def set_state(self, state: str):
        if state not in self.FRAMES:
            raise ValueError(f"Unknown state '{state}'. Valid: {self.VALID_STATES}")
        with self._lock:
            self._state = state
            self._frame_index = 0

    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=1)
        sys.stdout.write("\r" + " " * 40 + "\r")
        sys.stdout.flush()

    def _run(self):
        while self._running:
            with self._lock:
                state = self._state
                frames = self.FRAMES[state]
                frame = frames[self._frame_index % len(frames)]
                self._frame_index += 1
                interval = self.INTERVAL[state]
            label = state.upper().ljust(9)
            sys.stdout.write(f"\r[{label}] {frame}      ")
            sys.stdout.flush()
            time.sleep(interval)


def speak_for(face: AssistantFace, duration: float):
    """Animate 'speaking' for a fixed number of seconds, then return to idle."""
    face.set_state("speaking")
    time.sleep(duration)
    face.set_state("idle")


if __name__ == "__main__":
    face = AssistantFace()
    face.start()
    try:
        print("Demo: idle -> listening -> thinking -> speaking -> idle\n")
        time.sleep(2)
        face.set_state("listening")
        time.sleep(2)
        face.set_state("thinking")
        time.sleep(2.5)
        speak_for(face, 3)
        time.sleep(1)
    finally:
        face.stop()
        print("\nDone.")
