"""Live check of the auto-DJ through the real tools, wired like main.py (Appy's player,
Riff, the watcher). Appy itself must not be running. Skips songs to their last seconds so
the radio moves on without waiting minutes. Plays music for ~2 minutes, then pauses, deletes
Appy Radio (Appy makes it again when he next needs it) and puts Riff back as it was.

    .venv/bin/python dev/autodj_check.py
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from dj import DJ  # noqa: E402
from player import BackgroundPlayer  # noqa: E402
from riff import ActivePlayer, Riff, RiffError, SpotifydPlayer  # noqa: E402
from spotify import Spotify  # noqa: E402
from spotify_auth import TokenStore  # noqa: E402
from taste.autodj import AutoDJ  # noqa: E402
from taste.history import History  # noqa: E402
from taste.library import Library  # noqa: E402
from taste.match import Matcher  # noqa: E402
from taste.picker import Picker  # noqa: E402
from taste.radio import NAME as RADIO_NAME, AppyRadio  # noqa: E402
from taste.tags import ArtistTags  # noqa: E402

failures = []


def check(label, ok, detail=""):
    print(f"[{'ok' if ok else 'FAIL'}]   {label}{': ' + str(detail) if detail else ''}", flush=True)
    if not ok:
        failures.append(label)
    return ok


def wait_for(fn, timeout=20.0, step=1.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = fn()
        if got:
            return got
        time.sleep(step)
    return None


def main():
    sp = Spotify(TokenStore())
    library = Library(spotify=sp)
    library.load()
    tags = ArtistTags(library=library)
    history = History()
    riff = Riff()
    try:
        riff_was_playing = riff.is_playing()
    except RiffError:
        riff_was_playing = False
    background = BackgroundPlayer()
    if not check("background player started", background.start(), background.problem or ""):
        return 1
    appy = SpotifydPlayer(pid=background.pid)
    music = ActivePlayer([appy, riff])

    def pause_riff():
        try:
            if riff.is_playing():
                riff.pause()
        except RiffError:
            pass

    def own_repeating():
        try:
            return appy.loop() == "Track"
        except RiffError:
            return False

    radio = AppyRadio(sp, library)
    auto_dj = AutoDJ(Picker(library, tags), radio, sp, history, tags=tags, library=library,
                     repeating=own_repeating)
    dj = DJ(music, sp, player_running=background.running, pause_others=pause_riff,
            own_player=appy, start_player=lambda: False, matcher=Matcher(library),
            auto_dj=auto_dj)
    cards = []

    def on_track_change(player, now):
        if player is appy and (moved := auto_dj.on_track_change(now)):
            cards.append(moved)

    music.watch(on_track_change=on_track_change,
                on_tick=lambda: auto_dj.tick(own_playing=appy.is_playing(), riff_playing=riff.is_playing()))

    def player_state():
        """GET /me/player once it reports a song (right after a play it can be empty)."""
        return wait_for(lambda: (lambda b: b if b and b.get("item") else None)(
            sp._request("GET", "/me/player")), timeout=10) or {}

    def radio_songs():
        return [f"{t['title']} - {(t.get('artists') or [''])[0] if isinstance(t.get('artists'), list) else ''}"
                for t in sp.playlist_tracks(radio.ensure()["id"])]

    def to_the_end():
        """Seek to 3 s before the end of the song playing, and wait for the next one."""
        state = player_state()
        item = state.get("item") or {}
        uri = item.get("uri")
        sp._request("PUT", "/me/player/seek", params={"position_ms": max(0, item.get("duration_ms", 0) - 3000)})
        return wait_for(lambda: (lambda c: c if c and c.get("uri") not in (None, uri) else None)(
            sp.currently_playing()), timeout=25)

    def say(label, raw):
        data = json.loads(raw)
        check(label, "error" not in data, data)
        return data

    try:
        if riff_was_playing:
            riff.pause()
        say("play Karma Police", dj.play_music("Karma Police", "track"))
        check("auto-DJ on after one song", auto_dj.active)
        state = player_state()
        time.sleep(2)
        state = player_state()
        print(f"       player: context={(state.get('context') or {}).get('uri')} shuffle={state.get('shuffle_state')} "
              f"device={(state.get('device') or {}).get('name')}", flush=True)
        check("plays from Appy Radio", (state.get("context") or {}).get("uri") == radio.context_uri,
              (state.get("context") or {}).get("uri"))
        check("shuffle off", state.get("shuffle_state") is False, state.get("shuffle_state"))
        first = radio_songs()
        check("radio = seed + 2", len(first) == 3, first)

        now = to_the_end()
        check("moved on to the radio's 2nd song", bool(now), now and f"{now['title']} - {now['artist']}")
        wait_for(lambda: len(sp.playlist_tracks(radio.ensure()["id"])) >= 4, timeout=15)
        songs = radio_songs()
        check("topped up: 2 still ahead", len(songs) == 4, songs)
        wait_for(lambda: cards, timeout=10)
        check("card for the radio's next song", bool(cards), cards[-1:] or "")

        # a song Tudor queues: auto-DJ stays on, no top-up while it plays
        say("queue Paranoid Android", dj.play_music("Paranoid Android", "track", queue=True))
        now = to_the_end()
        state = player_state()
        print(f"       queued song playing: {now and now['title']}, context reported: "
              f"{(state.get('context') or {}).get('uri')}", flush=True)
        time.sleep(5)
        check("auto-DJ still on during a queued song", auto_dj.active)

        # repeat on: no top-ups
        say("repeat song", dj.music_control("repeat_song"))
        before = len(sp.playlist_tracks(radio.ensure()["id"]))
        time.sleep(8)
        check("no top-up while repeating", len(sp.playlist_tracks(radio.ensure()["id"])) == before)
        say("repeat off", dj.music_control("repeat_off"))

        # a vibe
        say("play something chill", dj.play_music("chill", "vibe"))
        check("auto-DJ on for a vibe", auto_dj.active)
        songs = radio_songs()
        check("radio = 3 chill picks", len(songs) == 3, songs)
        now = to_the_end()
        wait_for(lambda: len(sp.playlist_tracks(radio.ensure()["id"])) >= 4, timeout=15)
        check("vibe topped up", len(sp.playlist_tracks(radio.ensure()["id"])) == 4, radio_songs())

        # a playlist of his stops it
        mine = [p for p in sp.my_playlists_full() if "gym" in p.get("name", "").lower()]
        name = mine[0]["name"] if mine else "Metallica"
        say(f"play {name}", dj.play_music(name, "playlist" if mine else "artist"))
        check("auto-DJ off after a playlist", not auto_dj.active)
        print(f"       history this run: {len(history.tracks())} songs", flush=True)
    finally:
        try:
            appy.pause()
        except Exception:
            pass
        try:
            for p in sp.my_playlists_full():
                if p.get("name") == RADIO_NAME and p.get("id"):
                    sp._request("DELETE", f"/playlists/{p['id']}/followers")
        except Exception as e:
            print(f"[FAIL]   cleanup: {e}")
        background.stop()
        if riff_was_playing:
            try:
                riff.play()
            except RiffError:
                pass
    print(f"\n{'ALL OK' if not failures else 'FAILED: ' + ', '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
