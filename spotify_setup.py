"""
spotify_setup.py - one-time interactive Spotify login.

Run this BEFORE launching the full assistant, so the URL-paste prompt
and any errors show up cleanly instead of getting buried under the
assistant's other background threads. Once this finishes successfully,
the login is cached at ~/.cache-spotify-assistant and the dashboard's
Spotify widget will just work without asking again.

Usage:
    python spotify_setup.py
"""

from spotify_widget import _make_client

sp = _make_client()
if sp is None:
    raise SystemExit(
        "SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET aren't set - see README.md step 10, "
        "then re-run this script."
    )

print("Requesting your current playback (this triggers the login prompt if needed)...")
playback = sp.current_playback()

if playback and playback.get("item"):
    track = playback["item"]
    artists = ", ".join(a["name"] for a in track["artists"])
    print(f"Success! Currently playing: {track['name']} - {artists}")
else:
    print("Success! Logged in, but nothing is playing on Spotify right now - that's fine.")
