"""What in the laptop camera's picture is not a person in the room: someone out in the hallway,
seen through the doorway, and furniture the detector takes for a person (the empty chair)."""
from __future__ import annotations

from typing import Callable

from presence.tracker import Box, inside, iou

DOOR_SHARE = 0.5      # as in places: a box at least this much inside the doorway box
# Live, 2026-12-04: him standing in the doorway was 93% of its height, 3-4 steps into the
# hallway 70%, someone further off 49-58%. Shorter than this is past the door.
HALLWAY_SHARE = 0.8

FURNITURE_IOU = 0.85  # the same spot (the detector jitters a little; him sitting in the chair
                      # overlaps it about 0.5)
FURNITURE_S = 10.0    # in the same spot this long while he's away: furniture
FLICKER_S = 5.0       # the chair clears the bar only now and then: gaps up to this are fine
FURNITURE_MAX = 8     # the newest few are kept
SETUP_SHARE = 0.15    # in an empty room, anything in at least this share of frames


def past_the_door(box: Box, door: Box | None) -> bool:
    """In the doorway but too small to be standing in it: further off, in the hallway."""
    if door is None or inside(box, door) < DOOR_SHARE:
        return False
    return box[3] - box[1] < HALLWAY_SHARE * (door[3] - door[1])


class Furniture:
    """Spots the detector keeps calling a person when nobody's there. Learned while Appy knows
    he's elsewhere (setup, the workbench, out); a box in one of them is nobody."""

    def __init__(self, boxes: list[Box], save: Callable[[list[Box]], None] | None = None):
        self._boxes = list(boxes)[-FURNITURE_MAX:]
        self._save = save
        self._candidates: list[list] = []   # [box, first seen, last seen]

    def boxes(self) -> list[Box]:
        return list(self._boxes)

    def matches(self, box: Box) -> bool:
        return any(iou(box, spot) >= FURNITURE_IOU for spot in self._boxes)

    def learn(self, boxes: list[Box], now: float) -> None:
        """Boxes with no face in them, seen while he's away."""
        self._candidates = [c for c in self._candidates if now - c[2] <= FLICKER_S]
        for box in boxes:
            if self.matches(box):
                continue
            cand = next((c for c in self._candidates if iou(c[0], box) >= FURNITURE_IOU), None)
            if cand is None:
                self._candidates.append([box, now, now])
                continue
            cand[2] = now
            if now - cand[1] >= FURNITURE_S:
                self._candidates.remove(cand)
                self._boxes = (self._boxes + [cand[0]])[-FURNITURE_MAX:]
                if self._save is not None:
                    try:
                        self._save(self.boxes())
                    except Exception as exc:
                        print(f"[presence] couldn't save the furniture: {exc}")

    def stop_learning(self) -> None:
        self._candidates = []


def furniture_from(frames: list[list[Box]]) -> list[Box]:
    """Setup: the boxes that keep showing up while nobody's in view."""
    spots: list[list] = []   # [box, frames it was in]
    for boxes in frames:
        hit = set()
        for box in boxes:
            spot = next((i for i, s in enumerate(spots) if iou(s[0], box) >= FURNITURE_IOU), None)
            if spot is None:
                spots.append([box, 0])
                spot = len(spots) - 1
            hit.add(spot)
        for i in hit:
            spots[i][1] += 1
    return [s[0] for s in spots if frames and s[1] / len(frames) >= SETUP_SHARE and s[1] >= 2]
