"""Live check of music_dislike through the real tools, memory (the Mac) and Appy Radio,
wired like main.py. Appy itself must not be running. Dislikes a song and then an artist
while the auto-DJ plays, checks the skip, the note line, the pickers and the radio, then
undoes both (as the chip's Undo does) and checks they're pickable again. Cleans up Appy
Radio and puts Riff back.

    .venv/bin/python dev/dislike_check.py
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
from memory_client import MemoryClient  # noqa: E402
from player import BackgroundPlayer  # noqa: E402
from riff import ActivePlayer, Riff, RiffError, SpotifydPlayer  # noqa: E402
from spotify import Spotify  # noqa: E402
from spotify_auth import TokenStore  # noqa: E402
from taste.autodj import AutoDJ  # noqa: E402
from taste.history import History  # noqa: E402
from taste.library import Library  # noqa: E402
from taste.match import Matcher, normalize  # noqa: E402
from taste.note import NoteReader  # noqa: E402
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


def say(label, raw):
    data = json.loads(raw)
    check(label, "error" not in data, data)
    return data


def main():
    memory = MemoryClient.from_env("live-check")
    if not check("memory reachable", memory is not None and memory.context() is not None):
        return 1
    sp = Spotify(TokenStore())
    library = Library(spotify=sp)
    library.load()
    tags = ArtistTags(library=library)
    history = History()
    reader = NoteReader(memory, library)
    playlist_picker, radio_picker = (Picker(library, tags, note=reader) for _ in range(2))
    reader.pickers = [playlist_picker, radio_picker]
    reader.refresh()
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

    radio = AppyRadio(sp, library)
    auto_dj = AutoDJ(radio_picker, radio, sp, history, tags=tags, library=library,
                     repeating=lambda: appy.loop() == "Track")
    dj = DJ(music, sp, player_running=background.running, pause_others=pause_riff,
            own_player=appy, start_player=lambda: False, matcher=Matcher(library), auto_dj=auto_dj)
    dj.set_taste(memory, [playlist_picker, radio_picker], refresh=reader.refresh)
    music.watch(on_track_change=lambda p, now: p is appy and auto_dj.on_track_change(now),
                on_tick=lambda: auto_dj.tick(own_playing=appy.is_playing(), riff_playing=riff.is_playing()))

    def pickable(pick_vibes, title=None, artist=None, rounds=40):
        """Whether the picker still chooses the song `title` by `artist` or, with no title,
        any song by `artist`."""
        for _ in range(rounds):
            for t in radio_picker.pick(pick_vibes, 10):
                same_artist = normalize(t.artist) == normalize(artist)
                if same_artist and (title is None or normalize(t.title) == normalize(title)):
                    return True
        return False

    def radio_artists():
        return [(t.get("artists") or [""])[0] for t in sp.playlist_tracks(radio.ensure()["id"])]

    commits = []
    try:
        if riff_was_playing:
            riff.pause()
        if not check("Appy device visible", bool(wait_for(lambda: any(
                d["name"] == "Appy" for d in sp.devices())))):
            return 1
        seed = next(t for t in library.tracks() if t.artist == "Radiohead")
        if "error" in say(f"play {seed.title}", dj.play_music(f"{seed.title} by Radiohead", "track")):
            return 1  # never dislike whatever else happens to be playing
        time.sleep(3)
        check("Appy's own player is the one playing", type(music.current()).__name__ == "SpotifydPlayer")
        before = (sp.currently_playing() or {}).get("uri")
        playing_now = music.now_playing() or {}
        song = json.loads(dj.music_dislike("song"))
        check("disliked the song Appy was playing", playing_now.get("title") == seed.title, playing_now)
        check("dislike song: saved and skipped", song.get("skipped") is True and "line" in song, song)
        commits.append(song.get("commit"))
        moved = wait_for(lambda: (sp.currently_playing() or {}).get("uri") not in (None, before), timeout=15)
        check("song really skipped", bool(moved))
        note = json.loads(memory.read("music")).get("text", "")
        check("line in the note", song.get("line", "@@") in note, song.get("line"))
        check("the song is never picked", not pickable(tags.vibes("Radiohead"), seed.title, "Radiohead"))

        time.sleep(3)
        now = music.now_playing() or {}  # what music_dislike will resolve (the player's MPRIS)
        print(f"       now playing {now.get('title')} by {now.get('artist')}; radio artists {radio_artists()}", flush=True)
        art = json.loads(dj.music_dislike("artist"))
        artist = art.get("line", "").split('"')[1] if art.get("line", "").count('"') >= 2 else ""
        check(f"dislike artist {artist}: saved and skipped", art.get("skipped") is True, art)
        commits.append(art.get("commit"))
        time.sleep(3)
        ahead = radio_artists()
        check("nothing by that artist lined up any more", artist not in ahead[-2:], f"radio {ahead}")
        check("artist never picked", not pickable(tags.vibes(artist) or {"heavy"}, artist=artist))
    finally:
        try:
            appy.pause()
        except Exception:
            pass
        for c in reversed([c for c in commits if c]):
            undone = memory.undo(expect=c)  # what the chip's Undo calls
            print(f"       undo {c}: {undone.get('undone') or undone}", flush=True)
        reader.refresh()
        left = json.loads(memory.read("music")).get("text", "")
        check("Undo took both lines out of the note", "doesn't like" not in left, left)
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
    # (not by picking it: it just played, so the 2 h no-repeat rule keeps it out anyway)
    check("after Undo the song isn't disliked any more",
          not any(p.is_disliked(seed.title, ("Radiohead",)) for p in (playlist_picker, radio_picker)))
    check("...nor the artist", not any(p.is_disliked("Some Song", (artist,)) for p in (playlist_picker, radio_picker)))
    print(f"\n{'ALL OK' if not failures else 'FAILED: ' + ', '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
