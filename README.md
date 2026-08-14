# AI Assistant — Master Guide

This one folder is used for **both** phases: test it here on Windows first,
then this exact same folder becomes the "kit" you copy onto the Pi later.
Nothing gets rebuilt between phases — you're just moving the same files.

```
AI-Assistant/
  README.md              <- you are here
  assistant.py           the actual pipeline script
  assistant_dashboard.py the customtkinter UI - sidebar + 4 pages (Home, Productivity,
                          Lights, Settings), Magic Mirror-styled (black bg, minimal text)
  spotify_widget.py      polls/controls Spotify for the Home page's Now Playing widget
  weather_widget.py      polls the free NWS API for your local current weather + 7-day forecast (no key needed)
  lights_widget.py       Aidot smart light control + status for the Lights page
  mic_control.py         thread-safe mute flag - Settings page mic switch <-> the pipeline
  audio_settings.py      volume (pactl) + Pi screen brightness (backlight sysfs), best-effort
  tasks.py                persistent to-do list (today/project categories) for Productivity
  requirements.txt       python dependencies
  .env.example           copy to .env, put your API key in it
  install.sh             one-command Pi installer (Phase 2 only)
  wake_word/             put your trained .onnx wake word model here
  voices/                put your Piper voice files here
```

---

## Phase 1 — Test on Windows (via WSL2/PyCharm)

### 1. Move your wake word model into this folder

You already have `Hey_Markus_64x3_160000_20260808_232840.onnx` sitting in
your Downloads folder. Drag it into:
```
Downloads\AI-Assistant\wake_word\
```

### 2. Get a Piper voice (text-to-speech)

Download a voice from https://github.com/rhasspy/piper — grab both files
for something like `en_US-lessac-medium`:
- `en_US-lessac-medium.onnx`
- `en_US-lessac-medium.onnx.json`

Drag both into `Downloads\AI-Assistant\voices\`.

Also download the Piper program itself (the `piper` executable, not to be
confused with the voice files) — Linux build if you're testing through
WSL2, from the same Releases page. Unzip it anywhere convenient inside
WSL, e.g. `~/piper/`.

### 3. Open this folder in PyCharm

File → Open → select `Downloads\AI-Assistant`.

### 4. Set the interpreter to WSL

Settings → Project → Python Interpreter → Add Interpreter → On WSL →
your Ubuntu distro → create a new venv (e.g. `~/assistant-env`).

### 5. Install dependencies

In PyCharm's terminal (now a WSL shell):
```bash
pip install -r requirements.txt
```

### 6. Set your environment variables

This folder lives on the Windows drive, which WSL sees at
`/mnt/c/Users/<your-username>/Downloads/AI-Assistant`. Add these to `~/.bashrc` so
every terminal picks them up:

```bash
echo 'export ANTHROPIC_API_KEY="sk-ant-your-real-key"' >> ~/.bashrc
echo 'export WAKE_MODEL_PATH="/mnt/c/Users/<your-username>/Downloads/AI-Assistant/wake_word/Hey_Markus_64x3_160000_20260808_232840.onnx"' >> ~/.bashrc
echo 'export PIPER_BIN="$HOME/piper/piper"' >> ~/.bashrc
echo 'export PIPER_VOICE="/mnt/c/Users/<your-username>/Downloads/AI-Assistant/voices/en_US-lessac-medium.onnx"' >> ~/.bashrc
source ~/.bashrc
```

(Don't put your real key in `.env.example` — that file is just a
template. If you'd rather use a `.env` file rather than `.bashrc`, copy
`.env.example` to `.env` and fill it in — `assistant.py` doesn't
auto-load `.env` yet though, so `.bashrc` is the simpler path for now.)

### 7. Confirm the mic works in WSL

```bash
arecord -f S16_LE -r 16000 -c 1 -d 3 /tmp/test.wav && aplay /tmp/test.wav
```
If you don't hear yourself played back, fix this before touching Python —
it means WSL isn't seeing your mic yet (see the WSL audio troubleshooting
notes from earlier in this conversation).

### 8. Run it

In PyCharm, right-click `assistant.py` → Run. Say "Hey Markus," wait for
"Listening for your question...", ask something, and it should
transcribe, think, and reply out loud.

The dashboard window opens on the **Home** page - an animated status
orb (pulses/changes color with idle/listening/thinking/speaking),
current weather, a visual-only calendar, and Now Playing. Four buttons
down the left sidebar switch pages:

- **Home** - the orb, weather, calendar, Spotify
- **Productivity** (✅) - today's tasks and long-term projects side by
  side, plus placeholder spots for email and schoolwork (not wired up
  to anything yet)
- **Lights** (💡) - the full Aidot light list, same controls as before
  just given a full page
- **Settings** (⚙) - volume, screen brightness, a microphone mute
  switch, and "Clear conversation memory"

There's no live transcript on screen anymore - Markus still speaks
every answer aloud, it's just not echoed as text. A small dot + label
at the bottom of the sidebar always shows the current state
(idle/listening/thinking/speaking) no matter which page you're on.
Press F11 or the ⛶ icon for fullscreen.

### 9. Tune it

If it cuts you off mid-sentence or never stops recording, adjust
`SILENCE_THRESHOLD` near the top of `assistant.py`. If it triggers on
background noise, raise `WAKE_SCORE_THRESHOLD`; if it's not hearing you
say "Hey Markus," lower it.

### 10. (Optional) Set up the Spotify widget

The dashboard's Now Playing panel needs its own credentials, separate
from your Claude API key. One-time setup:

1. Go to https://developer.spotify.com/dashboard and log in with your
   Spotify account (free account is fine).
2. Click **Create app**. Give it any name/description.
3. In **Redirect URIs**, add exactly:
   ```
   http://127.0.0.1:8888/callback
   ```
   (must match exactly, including `http://` and no trailing slash.)
4. Check the **Web API** box, agree to the terms, and click **Save**.
5. Open the app you just created → **Settings** → you'll see your
   **Client ID**, and a **View client secret** link for the **Client
   Secret**.
6. Add both to `~/.bashrc`, same as your other keys:
   ```bash
   echo 'export SPOTIFY_CLIENT_ID="paste-your-client-id"' >> ~/.bashrc
   echo 'export SPOTIFY_CLIENT_SECRET="paste-your-client-secret"' >> ~/.bashrc
   echo 'export SPOTIFY_REDIRECT_URI="http://127.0.0.1:8888/callback"' >> ~/.bashrc
   source ~/.bashrc
   ```
7. Run `assistant.py` once. The console will print a long Spotify
   login URL — copy it into a browser, log in, and click **Agree**.
   You'll land on a page that fails to load (`127.0.0.1 refused to
   connect`) — that's expected, nothing is listening on that port.
   **Copy the full URL from your browser's address bar anyway** (it
   contains a `code=...` part) and paste it back into the console
   when it asks "Enter the URL you were redirected to:".
8. That's it — it caches the login, so you won't have to repeat this
   unless you revoke access or the token expires. Play something on
   any of your Spotify devices and the dashboard should pick it up
   within a few seconds.

If you skip this section entirely, the assistant still runs fine —
the widget just prints one line ("Spotify widget disabled...") and
stays idle.

**Voice control:** ask Markus what's playing, to pause, skip, go back,
or play something specific ("play some Fleetwood Mac") and he'll do it
via Spotify's API — no extra setup beyond the steps above. One
exception: pause/skip/play require Spotify **Premium** (Spotify's API
blocks those calls for free accounts, though reading what's playing
works on any account) — Markus will tell you why if it fails instead
of just going silent.

If you set up Spotify *before* this voice-control update, one extra
step: the login needs a wider permission scope now, so the old cached
token won't cover play/pause/skip. Re-run the login once:
```bash
rm -f ~/.cache-spotify-assistant
python spotify_setup.py
```

### Memory

Markus remembers the last few exchanges (6 by default) and carries
them into new questions for context — including across restarts,
since they're saved to `~/.markus_memory.json`. Change how much it
remembers with `MEMORY_TURNS` (add to `~/.bashrc` like your other
settings). It's plain unencrypted text on disk, so don't rely on it
for anything sensitive.

### Lights (Aidot)

Controls [Aidot](https://www.aidot.com/) smart bulbs — "turn on the
lights," "turn off the bedroom lamp," "dim the lights to 30%," "make the
lamp blue." The Lights page also gives you hands-on controls: each bulb
gets an icon (lit up in its current color if it supports color), an
ON/OFF toggle, a brightness slider, and — for color-capable bulbs — a
color slider. An "ALL LIGHTS" row at the top controls everything at
once. Any change from the dashboard (or by voice) reflects back to the
page within a second or two, without waiting for the regular refresh.

Setup:

1. Make sure your bulbs are already added in the official **AiDot** app
   (this integration logs in with that same account, it doesn't set up
   bulbs itself).
2. Add your login to `~/.bashrc`:
   ```bash
   echo 'export AIDOT_USERNAME="your-aidot-email"' >> ~/.bashrc
   echo 'export AIDOT_PASSWORD="your-aidot-password"' >> ~/.bashrc
   echo 'export AIDOT_COUNTRY="US"' >> ~/.bashrc
   source ~/.bashrc
   ```
3. `pip install -r requirements.txt` to pull in the `python-aidot`
   package (it installs as a module named `aidot` — that's expected).

Three things worth knowing:

- Aidot bulbs are found via **local network discovery**, not a plain
  cloud API call — so the machine running Markus needs to be on the
  **same Wi-Fi/LAN as the bulbs**. The first command after starting
  the assistant can take a few seconds while a bulb is discovered;
  that's normal.
- Only bulbs present when the assistant starts are picked up — if you
  add a new bulb in the AiDot app, restart the assistant to see it.
- The color slider only shows up for bulbs that actually support
  color (RGBW models) — plain dimmable bulbs just get the brightness
  slider. The "ALL LIGHTS" color slider skips any dimmable-only bulbs
  in the group rather than erroring.

This one's built directly from Aidot's published `python-aidot`
library's source, since there's no public REST API docs to work from
— I've verified the code against the library's actual source but
haven't been able to test it against real Aidot hardware, so if a
command doesn't behave right, tell me the exact error text from the
console and I'll adjust.

### Weather

Ask Markus for the weather and he'll fetch a fresh reading from the
National Weather Service (US locations only, no API key needed) and read
it back (temperature, conditions, humidity, wind). The Home page also
shows a 7-day forecast strip (day, high temp, short conditions) below
the weather/calendar/Spotify row, refreshed on the same poll as current
conditions.

By default this points at NYC. Set your own location in `~/.bashrc`:
```bash
echo 'export WEATHER_LOCATION_NAME="Austin, TX"' >> ~/.bashrc
echo 'export WEATHER_STATION_ID="KAUS"' >> ~/.bashrc
echo 'export WEATHER_LATITUDE="30.2672"' >> ~/.bashrc
echo 'export WEATHER_LONGITUDE="-97.7431"' >> ~/.bashrc
echo 'export WEATHER_CONTACT_EMAIL="you@example.com"' >> ~/.bashrc
source ~/.bashrc
```
Find your station ID at https://www.weather.gov/ — search your city, and
the station is listed on the local forecast page. `WEATHER_CONTACT_EMAIL`
is required by the NWS API's usage policy to be a real contact address
for your requests.

### Tasks

No setup needed. Just talk to Markus naturally — "remind me to call
the landlord," "I need to finish the lab report" — and he'll save it
without asking permission first. Tasks land in one of two lists on the
Productivity page: **Today** for short/immediate things, or
**Long-Term Projects** for bigger multi-step things without a near
deadline ("redo the garage," "learn Spanish") — Markus picks whichever
fits based on what you said, you don't have to specify. Ask "what do I
need to do?" and he'll read back both lists conversationally. Say you
finished something and he'll check it off. Everything's stored at
`~/.markus_tasks.json`.

### Settings

The Settings page has three controls and one action:

- **Volume** - adjusts system output volume via `pactl`/PulseAudio
  (the same audio bridge already needed for Markus's own voice). Works
  wherever `pactl` works, including WSLg on Windows.
- **Screen Brightness** - only does anything on the Pi, where it
  writes to the official touchscreen's backlight (`/sys/class/backlight/
  rpi_backlight/brightness`). On Windows/WSL there's no such device, so
  the slider is there but has no real effect — that's expected, not a
  bug.
- **Microphone mute switch** - pauses wake-word listening entirely
  (the mic stream is closed while muted, not just ignored). Flip it
  back to resume.
- **Clear conversation memory** - what used to be the transcript
  card's Clear button; drops Markus's recent-conversation memory
  immediately.

**Once Phase 1 works reliably, move to Phase 2 — don't skip straight
there, since it's much easier to debug audio/model issues here than on
the Pi.**

---

## Phase 2 — Package onto a flash drive for the Pi

### 1. Flash the OS

Use Raspberry Pi Imager (raspberrypi.com/software) to write Raspberry Pi
OS (64-bit) onto a microSD card (or USB stick if you're on a Pi 4/5).
Before writing, click the gear icon and set: hostname, username/password,
Wi-Fi, and **enable SSH**.

### 2. Copy this whole folder onto the boot partition

After Imager finishes, the drive shows up in Windows as a small drive
(labeled `bootfs`). Copy the entire `AI-Assistant` folder onto it —
everything: `assistant.py`, `requirements.txt`, `install.sh`,
`wake_word/`, `voices/`, and a real `.env` (copy `.env.example` to `.env`
and fill in your key now, while it's easy from Windows).

### 3. Boot the Pi and run one command

Insert the drive, power on the Pi, wait a minute, then SSH in from your
WSL2 terminal:
```bash
ssh youruser@pi-assistant.local
bash /boot/firmware/AI-Assistant/install.sh
```

That single command installs system packages, creates a venv, installs
Python dependencies, downloads the correct Piper binary for the Pi's ARM
chip automatically, finds your wake word model and voice files, and
registers a systemd service — so the assistant starts immediately and on
every future boot, with no manual steps.

### 4. Confirm it's running

```bash
sudo systemctl status assistant.service
sudo journalctl -u assistant.service -f
```

Say "Hey Markus" near the Pi and you should see it detected, transcribed,
and answered out loud.

---

## Quick troubleshooting

- **Nothing in `wake_word/` or `voices/`** → `install.sh` will refuse to
  run and tell you exactly which folder is empty.
- **`.env not found`** → rename `.env.example` to `.env` and put your real
  key in it.
- **No sound on the Pi** → `aplay -l` to confirm it sees a speaker,
  `alsamixer` to check it isn't muted.
- **Wake word never fires** → `arecord -l` to confirm the Pi sees a mic.
