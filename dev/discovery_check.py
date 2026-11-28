"""Live check of discovery against the real model (BASE_URL/MODEL in .env), Spotify and
Tudor's library caches, wired like main.py. Makes a 25-song chill playlist the way
"make me a chill playlist" does, waits for the background fill, lists what's new (not in
his library) and how long it took, then deletes the playlist. Plays nothing.

    .venv/bin/python dev/discovery_check.py [vibe]
"""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from openai import OpenAI  # noqa: E402

from spotify import Spotify  # noqa: E402
from spotify_auth import TokenStore  # noqa: E402
from taste.discovery import Discovery  # noqa: E402
from taste.history import History  # noqa: E402
from taste.library import Library  # noqa: E402
from taste.llm import JsonLLM  # noqa: E402
from taste.match import normalize  # noqa: E402
from taste.picker import Picker  # noqa: E402
from taste.playlists import Playlists  # noqa: E402
from taste.tags import ArtistTags  # noqa: E402

NAME = "Appy Live Check Discovery"
failures = []


def check(label, ok, detail=""):
    print(f"[{'ok' if ok else 'FAIL'}]   {label}{': ' + str(detail) if detail else ''}", flush=True)
    if not ok:
        failures.append(label)
    return ok


def main():
    vibe = sys.argv[1] if len(sys.argv) > 1 else "chill"
    sp = Spotify(TokenStore())
    library = Library(spotify=sp)
    library.load()
    tags = ArtistTags(library=library)
    llm = JsonLLM(OpenAI(base_url=os.getenv("BASE_URL"), api_key=os.getenv("API_KEY", "ollama")),
                  os.getenv("MODEL", "google/gemma-4-26b-a4b"))
    picker = Picker(library, tags)
    discovery = Discovery(llm, sp, library, tags=tags, disliked=picker.is_disliked)
    playlists = Playlists(sp, library, picker, History(), llm=llm, discovery=discovery)
    mine = {(normalize(t.title), normalize(t.artist)) for t in library.tracks()}
    me = sp.user_id()
    made = None
    try:
        t0 = time.monotonic()
        result = playlists.run("create", name=NAME, vibe=vibe, size=25)
        took = time.monotonic() - t0
        check(f"create {vibe} x25 answers fast", "created" in result and took < 4.0, f"{took:.1f}s {result}")
        made = next((p for p in sp.my_playlists_full() if p.get("name") == NAME and p.get("owner_id") == me), None)
        if not check("playlist exists", made is not None):
            return 1
        first = sp.playlist_tracks(made["id"])
        new_at_once = sum((normalize(t["title"]), normalize(t["artists"][0])) not in mine for t in first)
        print(f"       at once: {len(first)} songs, {new_at_once} new", flush=True)
        deadline = time.monotonic() + 40
        tracks = first
        while time.monotonic() < deadline:
            time.sleep(3)
            tracks = sp.playlist_tracks(made["id"])
            if sum((normalize(t["title"]), normalize(t["artists"][0])) not in mine for t in tracks) > new_at_once:
                time.sleep(3)  # let the fill finish
                tracks = sp.playlist_tracks(made["id"])
                break
        fill = time.monotonic() - t0
        new = [(i, f"{t['title']} - {', '.join(t['artists'])}") for i, t in enumerate(tracks)
               if (normalize(t["title"]), normalize(t["artists"][0])) not in mine]
        check("still 25 songs", len(tracks) == 25, len(tracks))
        check("about 20% new (1-5)", 1 <= len(new) <= 5, f"{len(new)} after {fill:.0f}s")
        check("new songs only after the first 10 (or cached at once)",
              all(i >= 10 for i, _ in new) or new_at_once > 0, [i for i, _ in new])
        for i, label in new:
            print(f"       new #{i + 1}: {label}", flush=True)
        print("       whole playlist:", [f"{t['title']} - {t['artists'][0]}" for t in tracks], flush=True)
    finally:
        if made:
            sp._request("DELETE", f"/playlists/{made['id']}/followers")
            library.mark_stale()
            check("test playlist deleted", not any(p.get("name") == NAME for p in sp.my_playlists_full()))
    print(f"\n{'ALL OK' if not failures else 'FAILED: ' + ', '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
