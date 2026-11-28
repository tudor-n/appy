"""Live check of music_playlist and Appy Radio against the real Spotify account, wired like
main.py. Needs a finished `appy spotify-login` with the playlist scopes, and the library and
artist-tag caches (~/.cache/appy) built by a normal Appy run. Appy itself must not be
running (this starts its own background player).

It makes two test playlists (one "Made by Appy", one that looks like Tudor's own), adds and
removes the song playing, says yes to a remove, saves a session, plays Appy Radio on Appy's
player for a few seconds, then deletes every playlist it made (Appy Radio included) and puts
Riff back the way it was.

    .venv/bin/python dev/playlists_check.py
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from player import DEVICE_NAME, BackgroundPlayer  # noqa: E402
from riff import Riff, RiffError, SpotifydPlayer  # noqa: E402
from spotify import Spotify  # noqa: E402
from spotify_auth import TokenStore  # noqa: E402
from taste.history import History  # noqa: E402
from taste.library import Library  # noqa: E402
from taste.picker import Picker  # noqa: E402
from taste.playlists import Playlists  # noqa: E402
from taste.radio import NAME as RADIO_NAME, AppyRadio  # noqa: E402
from taste.tags import ArtistTags  # noqa: E402

APPY_LIST = "Appy Live Check Heavy"
OWN_LIST = "Qwerty Bench Test"
SESSION_LIST = "Appy Live Check Session"
failures = []


def check(label, ok, detail=""):
    print(f"[{'ok' if ok else 'FAIL'}]   {label}{': ' + str(detail) if detail else ''}", flush=True)
    if not ok:
        failures.append(label)
    return ok


def find(sp, name):
    me = sp.user_id()
    return [p for p in sp.my_playlists_full() if p.get("name") == name and p.get("owner_id") == me]


def delete(sp, playlist_id):
    sp._request("DELETE", f"/playlists/{playlist_id}/followers")  # unfollowing your own = delete


def wait_for(fn, timeout=15.0, step=1.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = fn()
        if got:
            return got
        time.sleep(step)
    return None


def main():
    sp = Spotify(TokenStore())
    if not check("playlist scopes granted", not sp.missing_scopes(), sp.missing_scopes() or ""):
        return 1
    library = Library(spotify=sp)
    if not library.load():
        print("       building the library (no cache)...", flush=True)
        library.build()
    tags = ArtistTags(library=library)
    check("library + tags ready", library.ready and tags.ready,
          f"{len(library.tracks())} tracks")
    history = History()
    playlists = Playlists(sp, library, Picker(library, tags), history)

    riff = Riff()
    try:
        riff_was_playing = riff.is_playing()
    except RiffError:
        riff_was_playing = False
    background = BackgroundPlayer()
    if not check("background player started", background.start(), background.problem or ""):
        return 1
    appy = SpotifydPlayer(pid=background.pid)
    made = []
    try:
        device = wait_for(lambda: next((d["id"] for d in sp.devices()
                                        if d["name"] == DEVICE_NAME and d.get("id")), None))
        if not check("Appy device visible", bool(device)):
            return 1
        if riff_was_playing:
            riff.pause()

        # create: a 10-song heavy playlist, made by Appy
        result = playlists.run("create", name=APPY_LIST, vibe="heavy", size=10)
        check("create heavy x10", result == {"created": APPY_LIST, "count": 10}, result)
        check("create endpoint", bool(sp.create_endpoint), sp.create_endpoint)
        found = find(sp, APPY_LIST)
        made += [p["id"] for p in found]
        if not check("test playlist listed once", len(found) == 1, len(found)):
            return 1
        heavy = sp.playlist_tracks(found[0]["id"])
        check("it holds 10 songs", len(heavy) == 10,
              [f"{t.get('title')} - {t.get('artist')}" for t in heavy])

        # play a library song that isn't in it, on Appy's player
        inside = {t["uri"] for t in heavy}
        song = next(t for t in library.tracks() if t.uri not in inside and t.album_uri)
        sp.play(device, context_uri=song.album_uri, offset_uri=song.uri)
        now = wait_for(lambda: (sp.currently_playing() or {}).get("uri") == song.uri)
        check("playing a song to edit with", bool(now), song.label)

        # add to the Appy playlist, then again (already there), then remove (no yes/no)
        result = playlists.run("add", name="appy live check heavy")
        check("add", "added" in result and result.get("playlist") == APPY_LIST, result)
        check("song is in it", song.uri in {t["uri"] for t in sp.playlist_tracks(found[0]["id"])})
        result = playlists.run("add", name="appy live check heavy")
        check("add again says already", result.get("already") is True, result)
        result = playlists.run("remove", name="appy live check heavy")
        check("remove from Appy's playlist, no question", "removed" in result, result)
        after = {t["uri"] for t in sp.playlist_tracks(found[0]["id"])}
        check("song is gone, the 10 stay", song.uri not in after and after == inside, len(after))

        # one that looks like his own: remove asks first, yes removes
        own = sp.create_playlist(OWN_LIST, "live check, not made by Appy", public=False)
        made.append(own["id"])
        library.mark_stale()
        sp.add_to_playlist(own["id"], [song.uri])
        result = playlists.run("remove", name="qwerty bench test")
        check("remove from his playlist asks", "confirm" in result, result)
        check("...and changes nothing yet",
              song.uri in {t["uri"] for t in sp.playlist_tracks(own["id"])})
        result = playlists.run("remove", name="qwerty bench test", confirm=True)
        check("a yes in the same turn doesn't count", "confirm" in result, result)
        playlists.new_turn()  # Tudor answers in his next message
        result = playlists.run("remove", name="qwerty bench test", confirm=True)
        check("yes removes it", "removed" in result, result)
        check("...and it's gone", song.uri not in {t["uri"] for t in sp.playlist_tracks(own["id"])})
        result = playlists.run("add", name="qwerty bench test")
        check("add to his playlist needs no yes", "added" in result, result)

        # save_session from history
        for i, t in enumerate(heavy[:3]):
            history.add(t["uri"], time.time() + i)
        result = playlists.run("save_session", name=SESSION_LIST)
        check("save session", result == {"created": SESSION_LIST, "count": 3}, result)
        made += [p["id"] for p in find(sp, SESSION_LIST)]

        # Appy Radio: fill it and play it on Appy's player
        before = [p["id"] for p in find(sp, RADIO_NAME)]
        print(f"       Appy Radios before: {len(before)}", flush=True)
        radio = AppyRadio(sp, library)
        tracks = [library.by_uri(t["uri"]) for t in heavy]
        tracks = [t for t in tracks if t]
        radio.start(tracks[0], tracks[1:6], device)
        made += [i for i in [radio.ensure()["id"]] if i not in before]
        now = wait_for(lambda: (lambda c: c if c and c.get("context_uri") == radio.context_uri else None)(
            sp.currently_playing()))
        check("Appy Radio plays from the seed", bool(now) and now["uri"] == tracks[0].uri,
              now and f"{now['title']} - {now['artist']}")
        check("Appy's player is the one playing", appy.is_playing())
        check("Appy Radio holds seed + 5", len(sp.playlist_tracks(radio.ensure()["id"])) == 6)
        radio.append(tracks[6:8])
        check("append 2", len(sp.playlist_tracks(radio.ensure()["id"])) == 8)
        sp.play(device, context_uri=radio.context_uri, offset_uri=tracks[3].uri)
        wait_for(lambda: (sp.currently_playing() or {}).get("uri") == tracks[3].uri)
        gone = radio.trim(keep=1)
        left = [t["uri"] for t in sp.playlist_tracks(radio.ensure()["id"])]
        check("trim keeps 1 played before the current", gone == 2 and left[1] == tracks[3].uri,
              f"dropped {gone}, now {len(left)}")
        again = AppyRadio(sp, library).ensure()["id"]
        check("a fresh AppyRadio reuses it", again == radio.ensure()["id"])
        check("listed in his playlists (what Riff shows)", len(find(sp, RADIO_NAME)) == len(before) + (1 if not before else 0))
        appy.pause()
    finally:
        try:
            appy.pause()
        except Exception:
            pass
        for pid in dict.fromkeys(made):
            try:
                delete(sp, pid)
            except Exception as e:
                print(f"[FAIL]   cleanup {pid}: {e}")
                failures.append("cleanup")
        library.mark_stale()
        background.stop()
        if riff_was_playing:
            try:
                riff.play()
            except RiffError:
                pass
        left = [n for n in (APPY_LIST, OWN_LIST, SESSION_LIST) if find(sp, n)]
        check("test playlists deleted", not left, left or "")
    print(f"\n{'ALL OK' if not failures else 'FAILED: ' + ', '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
