"""Who is who across frames: person boxes become tracks, and a face check names a track
"tudor" or "other". The name stays while his back is turned (no face), until the track is
lost or two people overlap (then both are checked again: a swap there is how a friend would
get his "welcome back").

Boxes are (x1, y1, x2, y2), normalised 0..1 to the frame.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import count

Box = tuple[float, float, float, float]

MATCH_IOU = 0.3       # a box this close to a track's last box is the same person
LOST_S = 2.0          # a track unseen this long is gone
FACE_RECHECK_S = 10.0 # a known track's face is checked again this often (a wrong name can't stick)
FACE_RECHECK_OTHER_S = 2.0  # ...and "someone else" sooner: a misread far face must not stick
NESTED_SHARE = 0.8    # a box this much inside a bigger one is the same person (standing up)
OVERLAP_IOU = 0.1     # two people coming this close: both names are dropped until faces are seen
PICKED_UP_S = 10.0    # a name picked up without his face lasts this long unless a face confirms it
STILL_S = 3.0         # ...and goes sooner if the box doesn't move at all: a chair doesn't walk
STILL_IOU = 0.9       # (live test 2026-12-04: the pushed-out chair got his name and kept it)
STALE_S = 20.0        # even a name from his face goes when his face hasn't been seen this long and
                      # the box has stood still STILL_S: the track slid onto the chair he walked
                      # away from (live retest 2026-12-04). At the desk his face renews it.
# Getting up, one box becomes several (him, the chair, one over both) and his name can stay on
# the chair or a box that vanishes (debug run 2026-12-04, exits 2 and 3: he walked out "unknown",
# no bye). A box that turned up next to his within SPLIT_S and keeps moving (WALK_FRAMES frames
# in a row) while his own box has stood still SPLIT_STILL_S, or vanished, takes the name. The
# chair moves once (the detector reshaping it) and stops. His face settles any mix-up.
SPLIT_S = 5.0
SPLIT_NEAR = 0.05     # "next to": boxes overlapping, or this close
SPLIT_STILL_S = 1.0
WALK_FRAMES = 3
SPLIT_BORN_IOU = 0.75 # ...and has moved off where it turned up
# One "someone else" reading of a face on his track is only a doubt, looked at again soon: two in
# a row rename it (live test 2026-12-04: turning to the door, one check misread his face, the
# track walked out as "other" and there was no bye)
OTHER_READS = 2
REACQUIRE_S = 6.0     # a new person where he was lost, this soon after (or alone), is him: walk
                      # test 4 lost him 5 s between the desk and the door
# ...but "alone" only counts anywhere when he was lost inside the view. Lost at the frame's side
# (he walked out of it, into the corner), alone he's back only at that side: anyone else alone is
# someone coming in (live 18 Dec 2026: from the corner's edge of the view, Gabi coming in the
# door got his name, and Gabi walking out was his bye)
SIDE_EDGE = 0.02


def _area(b: Box) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _overlap(a: Box, b: Box) -> float:
    return _area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def iou(a: Box, b: Box) -> float:
    inter = _overlap(a, b)
    union = _area(a) + _area(b) - inter
    return inter / union if union > 0 else 0.0


def merge_nested(boxes: list[Box], share: float = NESTED_SHARE) -> list[Box]:
    """One person often comes out as a body box plus a smaller one inside it (standing up,
    walk test 2026-12-04): keep the bigger."""
    return [b for i, b in enumerate(boxes)
            if not any(j != i and _area(o) > _area(b) and inside(b, o) >= share
                       for j, o in enumerate(boxes))]


def _near(a: Box, b: Box, margin: float = SPLIT_NEAR) -> bool:
    """Overlapping, or less than `margin` apart."""
    return (a[0] - margin < b[2] and b[0] - margin < a[2]
            and a[1] - margin < b[3] and b[1] - margin < a[3])


def _side(b: Box) -> str | None:
    """"left" or "right" when the box touches that side of the frame (walking in or out of
    view there), else None."""
    if b[0] <= SIDE_EDGE:
        return "left"
    if b[2] >= 1.0 - SIDE_EDGE:
        return "right"
    return None


def inside(a: Box, area: Box) -> float:
    """The share of a's area that lies inside `area` (0..1)."""
    size = _area(a)
    return _overlap(a, area) / size if size > 0 else 0.0


@dataclass
class Person:
    box: Box
    face: bool | None  # True: Tudor's face; False: someone else's; None: no face this frame


@dataclass
class Track:
    id: int
    box: Box
    identity: str  # "tudor" | "other" | "unknown"
    last_seen: float
    face_checked_at: float | None = None
    picked_up_at: float | None = None   # named "tudor" without his face (see PICKED_UP_S)
    picked_up_box: Box | None = None
    moved: bool = False
    still_since: float = 0.0            # when the box last moved
    moving_frames: int = 0              # frames in a row it moved
    split_at: float | None = None       # turned up next to his box (see SPLIT_S)
    born_box: Box | None = None
    doubts: int = 0                     # "someone else" readings in a row on his track


@dataclass
class _Lost:
    box: Box
    at: float  # when it counts as lost: last_seen + LOST_S


class Tracker:
    def __init__(self):
        self._tracks: list[Track] = []
        self._ids = count(1)
        self._lost_tudor: _Lost | None = None
        self._last_tudor_box: Box | None = None

    def update(self, people: list[Person], now: float) -> list[Track]:
        """One frame's people; returns the tracks seen in it."""
        before = {id(t): t.box for t in self._tracks}   # new tracks have no "before"
        seen = self._match(people, now)
        self._drop_lost(now, {id(t) for t, _ in seen})
        for track, person in seen:
            if iou(track.box, person.box) < STILL_IOU:
                track.still_since = now
                track.moving_frames = track.moving_frames + 1 if id(track) in before else 0
            else:
                track.moving_frames = 0
            track.box, track.last_seen = person.box, now
            if person.face is False and track.identity == "tudor" \
                    and track.doubts + 1 < OTHER_READS:
                track.doubts += 1   # look again in FACE_RECHECK_OTHER_S, not FACE_RECHECK_S
                track.face_checked_at = now - (FACE_RECHECK_S - FACE_RECHECK_OTHER_S)
            elif person.face is not None:
                track.identity = "tudor" if person.face else "other"
                track.face_checked_at, track.doubts = now, 0
                track.picked_up_at = None
            elif track.identity == "tudor" and track.picked_up_at is not None:
                held = now - track.picked_up_at
                track.moved = track.moved or iou(track.box, track.picked_up_box) < STILL_IOU
                if held >= PICKED_UP_S or (held >= STILL_S and not track.moved):
                    track.identity, track.picked_up_at = "unknown", None
            elif track.identity == "tudor" and track.face_checked_at is not None \
                    and now - track.face_checked_at >= STALE_S and now - track.still_since >= STILL_S:
                track.identity = "unknown"
        # two people who were apart walking into each other: the names could swap, so both go.
        # Something that turns up already overlapping him (the chair he pushed out standing up,
        # walk test 3) is the new one: it stays unknown and he keeps his name.
        for (a, _), (b, _) in ((x, y) for i, x in enumerate(seen) for y in seen[i + 1:]):
            was_a, was_b = before.get(id(a)), before.get(id(b))
            if iou(a.box, b.box) >= OVERLAP_IOU and was_a is not None and was_b is not None \
                    and iou(was_a, was_b) < OVERLAP_IOU:
                for t in (a, b):
                    t.identity, t.face_checked_at = "unknown", None
        confirmed = {id(t) for t, p in seen if p.face is True}
        if confirmed:  # his face settles it: nobody else keeps his name
            for t in self._tracks:
                if t.identity == "tudor" and id(t) not in confirmed:
                    t.identity, t.picked_up_at = "unknown", None
        else:
            self._hand_over_on_split([t for t, _ in seen], now)
        tudor = self.tudor()
        if tudor is not None:
            self._last_tudor_box = tudor.box
        return [t for t, _ in seen]

    def _hand_over_on_split(self, seen: list[Track], now: float) -> None:
        him = self.tudor()
        if him is None or (him.last_seen == now and now - him.still_since < SPLIT_STILL_S):
            return
        walkers = [t for t in seen if t.identity == "unknown" and t.split_at is not None
                   and now - t.split_at <= SPLIT_S and t.moving_frames >= WALK_FRAMES
                   and iou(t.box, t.born_box) < SPLIT_BORN_IOU]
        if walkers:
            walker = max(walkers, key=lambda t: t.moving_frames)
            walker.identity, walker.picked_up_at, walker.picked_up_box = "tudor", now, walker.box
            walker.moved, walker.split_at = True, None
            him.identity, him.face_checked_at, him.picked_up_at = "unknown", None, None

    def _match(self, people: list[Person], now: float) -> list[tuple[Track, Person]]:
        pairs = sorted(((iou(t.box, p.box), ti, pi) for ti, t in enumerate(self._tracks)
                        for pi, p in enumerate(people)), reverse=True)
        used_t, used_p, seen = set(), set(), []
        for score, ti, pi in pairs:
            if score < MATCH_IOU or ti in used_t or pi in used_p:
                continue
            used_t.add(ti), used_p.add(pi)
            seen.append((self._tracks[ti], people[pi]))
        for pi, person in enumerate(people):
            if pi not in used_p:
                name = self._reacquire(person.box, now, alone=len(people) == 1)
                track = Track(next(self._ids), person.box, name, now, still_since=now)
                if name == "tudor" and person.face is None:
                    track.picked_up_at, track.picked_up_box = now, person.box
                him = self.tudor()
                if name == "unknown" and him is not None and _near(him.box, person.box):
                    track.split_at, track.born_box = now, person.box
                self._tracks.append(track)
                seen.append((track, person))
        return seen

    def _reacquire(self, box: Box, now: float, alone: bool) -> str:
        """A new person right after he was lost is him: where he was lost, or anywhere if
        they're the only one in view (walking off with his back turned, walk test). Lost at the
        side of the frame, alone counts only at that side (see SIDE_EDGE)."""
        lost = self._lost_tudor
        side = _side(lost.box) if lost else None
        alone = alone and (side is None or _side(box) == side)
        if lost and now - lost.at <= REACQUIRE_S and (alone or iou(lost.box, box) >= MATCH_IOU) \
                and self.tudor() is None:
            self._lost_tudor = None
            return "tudor"
        return "unknown"

    def _drop_lost(self, now: float, seen: set[int]) -> None:
        keep = []
        for t in self._tracks:
            if id(t) in seen or now - t.last_seen <= LOST_S:
                keep.append(t)
            elif t.identity == "tudor":
                self._lost_tudor = _Lost(t.box, t.last_seen + LOST_S)
        self._tracks = keep

    def visible(self, now: float) -> int:
        """How many tracks are alive (seen in the last LOST_S)."""
        return sum(1 for t in self._tracks if now - t.last_seen <= LOST_S)

    def visible_tracks(self, now: float) -> list[Track]:
        return [t for t in self._tracks if now - t.last_seen <= LOST_S]

    def identities(self, now: float) -> dict[str, int]:
        """How many visible tracks have each identity ("tudor", "other", "unknown")."""
        out: dict[str, int] = {}
        for t in self._tracks:
            if now - t.last_seen <= LOST_S:
                out[t.identity] = out.get(t.identity, 0) + 1
        return out

    def tudor(self) -> Track | None:
        """His track, while it's alive (seen in the last LOST_S)."""
        return next((t for t in self._tracks if t.identity == "tudor"), None)

    def last_tudor_box(self) -> Box | None:
        """Where he was last seen, even after his track is gone."""
        return self._last_tudor_box

    def needs_faces(self, now: float) -> bool:
        return any(t.identity == "unknown" or t.face_checked_at is None
                   or now - t.face_checked_at > FACE_RECHECK_S
                   or (t.identity == "other" and now - t.face_checked_at > FACE_RECHECK_OTHER_S)
                   for t in self._tracks if now - t.last_seen <= LOST_S)
