"""
Voice assistant pipeline: wake word -> record question -> local Whisper
speech-to-text -> Claude API -> Piper text-to-speech playback -> loop.

Run this on the Raspberry Pi for real use (that's where the mic/speaker
live). It also runs fine under WSL2 Ubuntu on Windows for testing, as long
as WSL2 audio (PulseAudio/WSLg) is working for both input and output.

Before running:
  export ANTHROPIC_API_KEY="sk-ant-..."
  export WAKE_MODEL_PATH="/path/to/your_wake_word.onnx"

See README.md for full install instructions (Piper voice download,
dependency install, etc).
"""

import os
import sys
import json
import time
import wave
import tempfile
import subprocess

import numpy as np
import pyaudio
from openwakeword.model import Model as WakeWordModel
from faster_whisper import WhisperModel
import anthropic

from assistant_dashboard import Dashboard
import spotify_widget
import weather_widget
import lights_widget
import mic_control
import tasks as task_store

# ---------------- Config (override via environment variables) ----------------

WAKE_MODEL_PATH = os.environ.get("WAKE_MODEL_PATH", "hey_Markus.onnx")
WHISPER_MODEL_SIZE = os.environ.get("WHISPER_MODEL_SIZE", "base")  # tiny/base/small
SAMPLE_RATE = 16000
CHUNK = 1280  # openWakeWord expects ~80ms frames at 16kHz
RECORD_SECONDS_MAX = 8
SILENCE_THRESHOLD = int(os.environ.get("SILENCE_THRESHOLD", "500"))  # tune per mic/room
SILENCE_CHUNKS_TO_STOP = 18  # ~1.6s of quiet ends the recording
WAKE_SCORE_THRESHOLD = 0.8

PIPER_BIN = os.environ.get("PIPER_BIN", "piper")
PIPER_VOICE = os.environ.get("PIPER_VOICE", "en_US-lessac-medium.onnx")

CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5")
SYSTEM_PROMPT = (
    "You are Markus, a helpful, concise voice assistant. If asked your name, "
    "say Markus. Keep answers short and blunt, reaching the main idea as fast "
    "as possible (a sentence or two) since they will be read aloud. You may be "
    "given recent past exchanges for context - use them naturally, but don't "
    "explicitly narrate that you're 'remembering' unless asked. "
    "You can also track a to-do list with the add_task, list_tasks, and "
    "complete_task tools. Whenever the user mentions something they need to "
    "do, remind themselves of, or shouldn't forget, call add_task - don't ask "
    "for permission first, just save it and briefly confirm. add_task takes a "
    "category: 'today' (the default) for short, immediate things, or "
    "'project' for anything bigger/multi-step or without a near deadline "
    "(e.g. 'redo the garage', 'learn Spanish') - pick whichever fits, don't "
    "ask the user to choose. When they ask what they need to do, what's on "
    "their list, or similar, call list_tasks and summarize it conversationally "
    "(not a robotic recitation, since it's read aloud) - mention today's items "
    "and longer-term projects separately if both exist. When they say they "
    "finished or did something, call complete_task. If they ask you to clear, "
    "reset, or forget the conversation, call clear_transcript. "
    "You can also read and control Spotify: get_current_song to say what's "
    "playing, play_music to resume or (given a query) search and play "
    "something specific, pause_music, skip_track for the next song, and "
    "previous_track to go back - use these whenever the user talks about "
    "the song, music, or wants to change/pause/skip/play something, even "
    "if they don't say 'Spotify'. Note playback control needs Spotify "
    "Premium; if a tool result says it doesn't, tell the user why instead "
    "of just failing silently. For weather, call get_weather - don't guess. "
    "You can also control smart lights: get_lights to check what's on and "
    "how bright, lights_on/lights_off to switch them (optionally a specific "
    "one by name, e.g. 'bedroom' - omit name for all lights), set_brightness "
    "for a percentage, and set_light_color for color-capable bulbs - convert "
    "a color the user names (like 'blue' or 'warm white') to the nearest hue "
    "0-360 (red=0, yellow=60, green=120, cyan=180, blue=240, magenta=300). "
    "A light command can take a few seconds the first time while it's "
    "discovered on the network - that's normal, not a failure."
)

# How many past question/answer pairs to keep and send back to Claude for
# context. Persisted to disk so Markus still remembers recent exchanges
# after you close and reopen the assistant. Override with the MEMORY_TURNS
# environment variable.
MEMORY_PATH = os.path.expanduser("~/.markus_memory.json")
MEMORY_TURNS = int(os.environ.get("MEMORY_TURNS", "6"))

TOOLS = [
    {
        "name": "add_task",
        "description": "Save something the user needs to do, so it can be recalled later.",
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string",
                          "description": "The task in a few words, e.g. 'pick up dry cleaning'."},
                "category": {"type": "string", "enum": ["today", "project"],
                             "description": "'today' (default) for short/immediate things, "
                                            "'project' for bigger multi-step or long-term things."}
            },
            "required": ["text"],
        },
    },
    {
        "name": "list_tasks",
        "description": "Get the user's current open (not-yet-done) tasks.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "complete_task",
        "description": "Mark a task done, e.g. when the user says they finished or handled something.",
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string",
                          "description": "Words identifying which open task to mark done."}
            },
            "required": ["text"],
        },
    },
    {
        "name": "clear_transcript",
        "description": ("Forget recent conversation history, when the user asks to clear, "
                         "reset, or forget the conversation."),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_current_song",
        "description": "Get the song currently playing on Spotify, and whether it's playing or paused.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "play_music",
        "description": ("Resume Spotify playback, or - if a query is given - search for and "
                         "play that song/artist/album instead. Use this when the user wants "
                         "to change the song to something specific too."),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string",
                           "description": "Optional song, artist, or album to search for and "
                                          "play. Omit to just resume the current track."}
            },
        },
    },
    {
        "name": "pause_music",
        "description": "Pause Spotify playback.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "skip_track",
        "description": "Skip to the next track on Spotify.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "previous_track",
        "description": "Go back to the previous track on Spotify.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_weather",
        "description": "Get the current weather conditions for the configured location.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_lights",
        "description": "Get every smart light's name, on/off state, and brightness percentage.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "lights_on",
        "description": "Turn on a smart light (or all of them if no name is given).",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string",
                          "description": "Optional light name/fragment, e.g. 'bedroom'. Omit for all lights."}
            },
        },
    },
    {
        "name": "lights_off",
        "description": "Turn off a smart light (or all of them if no name is given).",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string",
                          "description": "Optional light name/fragment, e.g. 'bedroom'. Omit for all lights."}
            },
        },
    },
    {
        "name": "set_brightness",
        "description": "Set a smart light's brightness (or all lights if no name is given).",
        "input_schema": {
            "type": "object",
            "properties": {
                "percent": {"type": "integer", "description": "Brightness from 0-100."},
                "name": {"type": "string",
                          "description": "Optional light name/fragment, e.g. 'bedroom'. Omit for all lights."}
            },
            "required": ["percent"],
        },
    },
    {
        "name": "set_light_color",
        "description": ("Set a smart light's color (or all color-capable lights if no name "
                         "is given). Only affects bulbs that support color - plain dimmable "
                         "ones are skipped."),
        "input_schema": {
            "type": "object",
            "properties": {
                "hue": {"type": "integer",
                         "description": "Color as a hue 0-360 (red=0, yellow=60, green=120, "
                                        "cyan=180, blue=240, magenta=300)."},
                "name": {"type": "string",
                          "description": "Optional light name/fragment, e.g. 'bedroom'. Omit for all lights."}
            },
            "required": ["hue"],
        },
    },
]

# ---------------- Setup ----------------

if "ANTHROPIC_API_KEY" not in os.environ:
    sys.exit("Set ANTHROPIC_API_KEY before running (export ANTHROPIC_API_KEY=sk-ant-...)")

client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from env automatically
try:
    # openwakeword >= 0.6.0
    wake_model = WakeWordModel(wakeword_models=[WAKE_MODEL_PATH])
except TypeError:
    # openwakeword 0.4.x used a different keyword for the same argument
    wake_model = WakeWordModel(wakeword_model_paths=[WAKE_MODEL_PATH])
whisper_model = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8")
pa = pyaudio.PyAudio()


# ---------------- Pipeline stages ----------------

def listen_for_wake_word():
    """Blocks until the wake word is heard, then returns. Pauses whenever
    Settings' mic mute switch is on - the mic stream is closed (not just
    ignored) while muted, so it doesn't sit there listening either way."""
    while True:
        while mic_control.is_muted():
            time.sleep(0.5)

        stream = pa.open(format=pyaudio.paInt16, channels=1, rate=SAMPLE_RATE,
                          input=True, frames_per_buffer=CHUNK)
        print("Listening for wake word...")
        try:
            while True:
                if mic_control.is_muted():
                    print("Microphone muted - pausing.")
                    break
                chunk = stream.read(CHUNK, exception_on_overflow=False)
                audio = np.frombuffer(chunk, dtype=np.int16)
                prediction = wake_model.predict(audio)
                for name, score in prediction.items():
                    if score > WAKE_SCORE_THRESHOLD:
                        print(f"Wake word '{name}' detected ({score:.2f})")
                        return
        finally:
            stream.stop_stream()
            stream.close()


def record_command():
    """Records until the user stops talking (or hits the max duration).
    Returns the path to a temp WAV file."""
    stream = pa.open(format=pyaudio.paInt16, channels=1, rate=SAMPLE_RATE,
                      input=True, frames_per_buffer=CHUNK)
    print("Listening for your question...")
    frames = []
    silent_chunks = 0
    max_chunks = int(RECORD_SECONDS_MAX * SAMPLE_RATE / CHUNK)

    try:
        for _ in range(max_chunks):
            data = stream.read(CHUNK, exception_on_overflow=False)
            frames.append(data)
            volume = np.abs(np.frombuffer(data, dtype=np.int16)).mean()
            if volume < SILENCE_THRESHOLD:
                silent_chunks += 1
                if silent_chunks > SILENCE_CHUNKS_TO_STOP and len(frames) > 10:
                    break
            else:
                silent_chunks = 0
    finally:
        stream.stop_stream()
        stream.close()

    tmp_path = tempfile.mktemp(suffix=".wav")
    with wave.open(tmp_path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(pa.get_sample_size(pyaudio.paInt16))
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(b"".join(frames))
    return tmp_path


def transcribe(wav_path):
    segments, _ = whisper_model.transcribe(wav_path)
    return " ".join(seg.text for seg in segments).strip()


def load_history():
    """Loads recent past question/answer pairs from disk. Returns [] on
    first run or if the file is missing/corrupt."""
    try:
        with open(MEMORY_PATH, "r") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def save_history(history):
    """Trims to the last MEMORY_TURNS pairs and writes to disk. Returns the
    trimmed list so callers can keep using it in memory too."""
    trimmed = history[-MEMORY_TURNS:]
    with open(MEMORY_PATH, "w") as f:
        json.dump(trimmed, f)
    return trimmed


def _run_task_tool(name, tool_input, history, dashboard):
    """Executes one of TOOLS locally and returns a short text result
    for Claude to read back to itself (not spoken directly). history and
    dashboard are only needed by clear_transcript."""
    if name == "add_task":
        category = tool_input.get("category", "today")
        tasks = task_store.add_task(tool_input["text"], category=category)
        open_texts = [t["text"] for t in tasks if not t["done"] and t["category"] == category]
        return f"Added '{tool_input['text']}' to {category}. Open in {category}: {open_texts}"
    if name == "list_tasks":
        today = [t["text"] for t in task_store.today_tasks()]
        projects = [t["text"] for t in task_store.project_tasks()]
        if not today and not projects:
            return "No open tasks."
        return f"Today: {today or 'none'}. Long-term projects: {projects or 'none'}."
    if name == "complete_task":
        tasks, matched = task_store.complete_task(tool_input["text"])
        if matched:
            return f"Marked '{matched}' done."
        return f"No open task matching '{tool_input['text']}' was found."
    if name == "clear_transcript":
        history.clear()  # mutates in place - pipeline_loop holds this same list
        save_history(history)
        dashboard.clear_transcript()
        return "Forgot recent conversation history."
    if name == "get_current_song":
        track = spotify_widget.get_current_track()
        if track is None:
            return "Nothing is currently playing on Spotify."
        state = "playing" if track["is_playing"] else "paused"
        return f"Currently {state}: '{track['name']}' by {track['artist']}."
    if name == "play_music":
        ok, result = spotify_widget.play(tool_input.get("query"))
        if not ok:
            return f"Couldn't play that: {result}."
        return f"Now playing {result}." if tool_input.get("query") else "Resumed playback."
    if name == "pause_music":
        ok, err = spotify_widget.pause()
        return "Paused." if ok else f"Couldn't pause: {err}."
    if name == "skip_track":
        ok, err = spotify_widget.next_track()
        return "Skipped to the next track." if ok else f"Couldn't skip: {err}."
    if name == "previous_track":
        ok, err = spotify_widget.previous_track()
        return "Went back to the previous track." if ok else f"Couldn't go back: {err}."
    if name == "get_weather":
        w = weather_widget.get_current_weather()
        if w is None:
            return "Couldn't fetch the weather right now."
        return (f"{weather_widget.LOCATION_NAME}: {w['temp_f']} degrees F, {w['description']}, "
                f"humidity {w['humidity']}%, wind {w['wind_mph']} mph.")
    if name == "get_lights":
        lights = lights_widget.get_lights()
        if lights is None:
            return "Couldn't reach the lights right now."
        if not lights:
            return "No lights found."
        return "; ".join(f"{l['name']}: {'on' if l['on'] else 'off'}, {l['brightness']}%"
                          for l in lights)
    if name == "lights_on":
        ok, result = lights_widget.turn_on(tool_input.get("name"))
        return f"Turned on: {result}." if ok else f"Couldn't turn the light(s) on: {result}."
    if name == "lights_off":
        ok, result = lights_widget.turn_off(tool_input.get("name"))
        return f"Turned off: {result}." if ok else f"Couldn't turn the light(s) off: {result}."
    if name == "set_brightness":
        ok, result = lights_widget.set_brightness(tool_input["percent"], tool_input.get("name"))
        return f"Set brightness for: {result}." if ok else f"Couldn't set brightness: {result}."
    if name == "set_light_color":
        ok, result = lights_widget.set_color(tool_input["hue"], tool_input.get("name"))
        return f"Set color for: {result}." if ok else f"Couldn't set color: {result}."
    return "Unknown tool."


def ask_claude(question, history, dashboard):
    """history is a list of {"question": ..., "answer": ...} dicts, oldest
    first - it gets replayed as prior turns so Markus has context. dashboard
    is only used if a tool call needs it (currently just clear_transcript)."""
    messages = []
    for turn in history:
        messages.append({"role": "user", "content": turn["question"]})
        messages.append({"role": "assistant", "content": turn["answer"]})
    messages.append({"role": "user", "content": question})

    # Up to a few round-trips in case Claude chains tool calls (e.g. add a
    # task, then confirm by listing them).
    for _ in range(4):
        response = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=300,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=messages,
        )

        if response.stop_reason != "tool_use":
            for block in response.content:
                if block.type == "text":
                    return block.text
            return ""

        messages.append({"role": "assistant", "content": response.content})
        tool_results = []
        for block in response.content:
            if block.type == "tool_use":
                result_text = _run_task_tool(block.name, block.input, history, dashboard)
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": result_text,
                })
        messages.append({"role": "user", "content": tool_results})

    return "Sorry, I got stuck on that one."


def speak(text):
    """Pipes Piper's raw audio output straight into aplay for playback.
    Linux/Pi only (aplay). See README.md for the Windows-side alternative
    if you're testing this stage before deploying to the Pi."""
    piper = subprocess.Popen(
        [PIPER_BIN, "--model", PIPER_VOICE, "--output-raw"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )
    aplay = subprocess.Popen(
        ["aplay", "-r", "22050", "-f", "S16_LE", "-t", "raw", "-"],
        stdin=piper.stdout,
    )
    piper.stdout.close()  # aplay is now the only reader of piper's audio output

    piper.stdin.write(text.encode("utf-8"))
    piper.stdin.close()

    piper.wait()
    aplay.wait()


# ---------------- Main loop ----------------

import threading

# Set by the dashboard's Clear button (via dashboard.on_clear_requested,
# wired up in main()). pipeline_loop checks this right before each answer
# so a click takes effect on the very next turn, even though the button is
# clicked on a different thread than the audio pipeline runs on.
clear_requested = threading.Event()


def pipeline_loop(dashboard):
    """Runs the blocking audio pipeline on a background thread, since
    Tkinter's mainloop needs to own the main thread."""
    history = load_history()
    for turn in history:
        dashboard.add_transcript("you", turn["question"])
        dashboard.add_transcript("markus", turn["answer"])
    dashboard.set_tasks(task_store.load_tasks())
    try:
        while True:
            dashboard.set_state("idle")
            listen_for_wake_word()

            dashboard.set_state("listening")
            wav_path = record_command()

            dashboard.set_state("thinking")
            question = transcribe(wav_path)
            os.remove(wav_path)

            if not question:
                print("Didn't catch anything, back to listening.")
                continue

            if clear_requested.is_set():
                history = []
                history = save_history(history)
                clear_requested.clear()
                print("Transcript and recent memory cleared.")

            print(f"You said: {question}")
            dashboard.add_transcript("you", question)

            answer = ask_claude(question, history, dashboard)
            print(f"Assistant: {answer}")
            dashboard.add_transcript("markus", answer)
            dashboard.set_tasks(task_store.load_tasks())

            history.append({"question": question, "answer": answer})
            history = save_history(history)

            dashboard.set_state("speaking")
            speak(answer)

            time.sleep(1.5)  # let TTS echo decay before re-arming wake word
    except KeyboardInterrupt:
        pass
    finally:
        dashboard.close()
        pa.terminate()


def main():
    print("Voice assistant ready. Close the window to quit.")
    dashboard = Dashboard()
    dashboard.on_clear_requested = clear_requested.set
    dashboard.on_clear_today_requested = lambda: dashboard.set_tasks(task_store.clear_today_tasks())
    worker = threading.Thread(target=pipeline_loop, args=(dashboard,), daemon=True)
    worker.start()
    threading.Thread(target=spotify_widget.spotify_poll_loop, args=(dashboard,), daemon=True).start()
    threading.Thread(target=weather_widget.weather_poll_loop, args=(dashboard,), daemon=True).start()
    lights_widget.start_lights_loop()
    threading.Thread(target=lights_widget.lights_poll_loop, args=(dashboard,), daemon=True).start()
    dashboard.run()  # blocks on the main thread until the window closes


if __name__ == "__main__":
    main()
