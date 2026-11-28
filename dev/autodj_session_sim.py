"""Simulated 20-song auto-DJ sessions on Tudor's real library and tags (read-only, ~/.cache/appy),
30 rng seeds per seed artist, top-ups like AutoDJ (1-2 songs, `after` = what's lined up).

Prints per seed artist: the target metric (the most-played artist's average count per session,
target <= 4 of 20), the per-session worst count, the most-played artists, and how many songs per
session came from outside the seed's first two tiers (all its vibes / nothing foreign).

    .venv/bin/python dev/autodj_session_sim.py
"""
import random
import sys
import time
from collections import Counter

sys.path.insert(0, '.')
from taste.library import Library  # noqa: E402
from taste.picker import NEIGHBOURS, Picker  # noqa: E402
from taste.tags import ArtistTags  # noqa: E402

SESSIONS, SONGS = 30, 20
lib = Library(); lib.load(); tags = ArtistTags(library=lib)


def seed_of(artist):
    return next(t for t in lib.tracks() if t.artist.lower() == artist)


def close_tiers(seed):
    """Is a track in the seed's first two tiers (its own vibes, or nothing foreign)?"""
    s = tags.vibes(seed.artist)
    near = set().union(*(NEIGHBOURS.get(v, set()) for v in s))

    def fits(t):
        v = tags.vibes(t.artists[0]) if t.artists else set()
        return t.artists[:1] == seed.artists[:1] or bool(v and (s <= v or (v & s and v <= s | near)))
    return fits


for artist in ["radiohead", "metallica", "john mayer", "plini"]:
    shares = Counter(); worst = []; off = 0; slayer = 0
    seed = seed_of(artist); vibes = tags.vibes(seed.artist); fits = close_tiers(seed)
    for r in range(SESSIONS):
        clock = [time.time()]
        p = Picker(lib, tags, rng=random.Random(r), clock=lambda: clock[0])
        queue = [seed.uri] + [t.uri for t in p.pick(vibes, 2, seed=seed)]
        played = []
        for i in range(SONGS):
            uri = queue[i]; p.played(uri, clock[0]); clock[0] += 200; played.append(uri)
            ahead = queue[i + 1:]
            if len(ahead) < 2:
                queue += [t.uri for t in p.pick(vibes, 2 - len(ahead), seed=seed, exclude=queue, after=ahead)]
        tracks = [lib.by_uri(u) for u in played]
        c = Counter(t.artist if t else "?" for t in tracks)
        worst.append(c.most_common(1)[0][1]); shares.update(c)
        off += sum(1 for t in tracks if t and not fits(t)); slayer += c.get("Slayer", 0)
    top, top_n = shares.most_common(1)[0]
    print(f"{artist} | target metric: {top} {top_n / SESSIONS:.1f} of {SONGS} on average"
          f" | per-session worst avg {sum(worst) / len(worst):.1f} max {max(worst)}"
          f" | off the close tiers {off / SESSIONS:.1f}/session, Slayer {slayer}"
          f" | top 5: {[(a, round(k / SESSIONS, 1)) for a, k in shares.most_common(5)]}")
