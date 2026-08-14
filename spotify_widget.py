"""
spotify_widget.py - Spotify integration: polls now-playing for the
dashboard's Now Playing widget, and exposes playback control functions
that assistant.py wires up as Claude tools (read the current song,
play/pause/skip/go back, search-and-play).

Needs a Spotify Developer app (free) - see the "Spotify widget setup"
section in README.md for the one-time steps to create one and get your
first login working.

IMPORTANT: playback control (pause/resume/skip/search-and-play) needs
Spotify Premium - the Web API returns 403 for free accounts on those
endpoints. Reading the currently-playing track works on any account.

If you set this up before voice control was added, delete
~/.cache-spotify-assistant and run `python spotify_setup.py` again -
the scope changed, so the old cached login no longer covers playback
control.

Environment variables (add these to ~/.bashrc, same as ANTHROPIC_API_KEY):
    SPOTIFY_CLIENT_ID
    SPOTIFY_CLIENT_SECRET
    SPOTIFY_REDIRECT_URI   (defaults to http://127.0.0.1:8888/callback)

Usage:
    import spotify_widget
    threading.Thread(target=spotify_widget.spotify_poll_loop, args=(dashboard,), daemon=True).start()

    spotify_widget.get_current_track()      # -> {"name", "artist", "is_playing"} or None
    spotify_widget.play(query=None)         # resume, or search+play if query given
    spotify_widget.pause()
    spotify_widget.next_track()
    spotify_widget.previous_track()
    # each control function returns (ok: bool, message_or_None)
"""

import os
import time

import requests
import spotipy
from spotipy.oauth2 import SpotifyOAuth

SCOPE = "user-read-currently-playing user-read-playback-state user-modify-playback-state"
POLL_SECONDS = 5
CACHE_PATH = os.path.expanduser("~/.cache-spotify-assistant")

_client = None  # lazily-created singleton, shared by the poll loop and the tool functions


def _make_client():
    client_id = os.environ.get("SPOTIFY_CLIENT_ID")
    client_secret = os.environ.get("SPOTIFY_CLIENT_SECRET")
    redirect_uri = os.environ.get("SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8888/callback")

    if not client_id or not client_secret:
        print("Spotify widget disabled: set SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET "
              "in ~/.bashrc (see README.md).")
        return None

    # open_browser=False: on a headless/WSL/Pi session there's often no
    # browser wired to this shell, so spotipy prints a URL to visit
    # manually and prompts you to paste back the URL you land on. This
    # only happens once - after that the token is cached at CACHE_PATH.
    auth_manager = SpotifyOAuth(
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
        scope=SCOPE,
        cache_path=CACHE_PATH,
        open_browser=False,
        requests_timeout=10,  # fail loudly instead of hanging forever on a stuck request
    )
    return spotipy.Spotify(auth_manager=auth_manager, requests_timeout=10)


def get_client():
    """Returns the shared Spotify client, creating it on first use. None if
    Spotify isn't configured."""
    global _client
    if _client is None:
        _client = _make_client()
    return _client


def _try(fn):
    """Runs a playback-control call and turns Spotify's error codes into a
    plain-English reason, since these are the errors people actually hit:
    no Premium, or nothing playing anywhere."""
    try:
        fn()
        return True, None
    except spotipy.exceptions.SpotifyException as e:
        if e.http_status == 403:
            return False, "that needs Spotify Premium"
        if e.http_status == 404:
            return False, "no active Spotify device - open Spotify somewhere and start playing first"
        return False, str(e)
    except Exception as e:
        return False, str(e)


def get_current_track():
    """Returns {"name", "artist", "is_playing"} or None (nothing playing,
    or Spotify isn't set up)."""
    sp = get_client()
    if sp is None:
        return None
    playback = sp.current_playback()
    if not playback or not playback.get("item"):
        return None
    track = playback["item"]
    artists = ", ".join(a["name"] for a in track["artists"])
    return {"name": track["name"], "artist": artists, "is_playing": playback.get("is_playing", False)}


def play(query=None):
    """Resumes playback, or if query is given, searches and plays the first
    matching track. Returns (ok, message) - message is an error reason on
    failure, or the "Song - Artist" that started playing on a search hit."""
    sp = get_client()
    if sp is None:
        return False, "Spotify isn't set up"

    if not query:
        return _try(sp.start_playback)

    try:
        results = sp.search(q=query, type="track", limit=1)
        items = results.get("tracks", {}).get("items", [])
        if not items:
            return False, f"couldn't find anything matching '{query}'"
        track = items[0]
        artists = ", ".join(a["name"] for a in track["artists"])
        sp.start_playback(uris=[track["uri"]])
        return True, f"{track['name']} - {artists}"
    except spotipy.exceptions.SpotifyException as e:
        if e.http_status == 403:
            return False, "that needs Spotify Premium"
        return False, str(e)
    except Exception as e:
        return False, str(e)


def pause():
    sp = get_client()
    if sp is None:
        return False, "Spotify isn't set up"
    return _try(sp.pause_playback)


def next_track():
    sp = get_client()
    if sp is None:
        return False, "Spotify isn't set up"
    return _try(sp.next_track)


def previous_track():
    sp = get_client()
    if sp is None:
        return False, "Spotify isn't set up"
    return _try(sp.previous_track)


def spotify_poll_loop(dashboard):
    """Runs forever on its own thread, pushing now-playing updates to the
    dashboard. Safe to just not call this if Spotify isn't set up yet -
    it prints one message and returns instead of erroring."""
    sp = get_client()
    if sp is None:
        return

    last_track_id = None
    while True:
        try:
            playback = sp.current_playback()
            if playback and playback.get("item"):
                track = playback["item"]
                track_id = track["id"]
                if track_id != last_track_id:
                    last_track_id = track_id
                    name = track["name"]
                    artists = ", ".join(a["name"] for a in track["artists"])
                    images = track["album"]["images"]
                    art_url = images[0]["url"] if images else None
                    art_bytes = requests.get(art_url, timeout=5).content if art_url else None
                    dashboard.set_now_playing(name, artists, art_bytes)
            elif last_track_id is not None:
                last_track_id = None
                dashboard.set_now_playing(None, None, None)
        except Exception as e:
            print(f"Spotify widget error: {e}")
        time.sleep(POLL_SECONDS)
