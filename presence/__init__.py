"""Presence (Appy 4.2, PR 2a): where Tudor is in the room, seen through the laptop and the
workbench cameras. See docs/superpowers/specs/2026-12-04-presence-design.md.

The screen lock this used to follow is gone (Tudor, 2026-12-04). Without a camera that can see,
Appy treats him as in the room and says no hello or bye.
"""

import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

from presence import config
from presence.cameras import SYSFS
from presence.hub import Hub
from presence.models import FILES, MODELS_DIR
from presence.openers import Kinds, OpenerClock
from presence.remarks import LIVELY, Remarks, Timings
from presence.state import read_state
from presence.turns import (READS, _room_facts, backoff_turn, break_turn, bye_turn, event_turn,
                            hello_turn, hello_with_news, offer_keys, opener_turn, printer_busy,
                            remark_turn, room_turn)

__all__ = ["Hub", "build", "hello_turn", "bye_turn", "remark_turn", "break_turn",
           "remarks_for"]


def build(queue: Callable[[str, str | None], None], mode: Callable[[], str],
          state: Callable[[str], dict] | None = None,
          env=os.environ, data: Path = config.DATA,
          models_dir: Path = MODELS_DIR, sysfs: Path = SYSFS,
          kept_news: Callable[[], str | None] | None = None,
          on_printer_said: Callable[[str, str], None] | None = None) -> Hub:
    """The hub Appy asks, with the cameras running when they can. Without them (off, not set
    up, no models, no laptop camera) Tudor is always in the room and nothing is said."""
    def without(reason: str) -> Hub:
        print(f"[presence] cameras off: {reason}")
        return Hub(None)

    if env.get("APPY_PRESENCE", "1").strip() == "0":
        return without("APPY_PRESENCE=0")
    if not config.ready(data):
        return without("no doorway or face learned yet (run: appy --setup-presence)")
    if not all((models_dir / name).exists() for name in FILES.values()):
        return without("the models are missing (run: appy --setup-presence)")
    try:
        return _start(queue, mode, state, env, data, models_dir, sysfs, without, kept_news,
                      on_printer_said)
    except Exception as exc:  # a broken model or camera must never stop Appy from starting
        return without(f"{type(exc).__name__}: {exc}")


def remarks_for(queue: Callable[[str, str | None], None], mode: Callable[[], str],
                state: Callable[[str], dict] | None, env,
                on_printer_said: Callable[[str, str], None] | None = None) -> Remarks:
    """The remark rules (PR 2b), wired to say what's due: what's on is read in a background
    thread (state(place) gives the readers, see presence/state.py), then the turn is queued as
    "remark" for main.py, which reports back whether it was said. Openers, event lines and the
    back-off (4.4 PR 3) are queued as "proactive"; APPY_OPENERS=0 turns them off."""
    calm = env.get("APPY_PRESENCE_CALM", "").strip() == "1"
    if calm:
        print("[presence] calm timings (APPY_PRESENCE_CALM)")
    openers = OpenerClock() if env.get("APPY_OPENERS", "1").strip() != "0" else None
    if openers is None:
        print("[presence] openers off (APPY_OPENERS=0)")
    kinds = Kinds()  # the opener kinds take turns, across openers

    marks: list[tuple[str, str]] = []  # what the queued corner remark told about the printer
    asked: list[dict] = []  # the loose end the queued opener asks about (4.4 PR 4)

    def say(kind: str, place: str, minutes: int, came_from: str | None = None) -> None:
        try:
            hour = datetime.now().hour
            marks.clear()
            asked.clear()
            if kind in ("opener", "event", "backoff"):
                text = proactive(kind, place, hour, came_from)
                if text:
                    queue("proactive", text)
                return
            if kind == "break":
                text = break_turn(place, minutes, hour)
            else:
                back = (came_from, minutes) if kind == "back" else None  # back at the desk
                now = read_state(state(place) if state else {})
                offer, skip = remarks.offers.plan()  # about one in three, nothing twice an hour
                text = remark_turn(place, hour, now, back, offer=offer, skip=skip)
                remarks.offering(offer_keys(place, now, skip) if offer else [])
                printer = now.get("printer")
                if place == "corner" and not back and printer and printer_busy(printer):
                    if printer.get("news") and printer["state"] in ("finished", "failed"):
                        marks.append((printer["job"], printer["state"]))
                    if printer["state"] in ("preparing", "printing", "paused") \
                            and not printer.get("asked"):
                        marks.append((printer["job"], "asked"))
            queue("remark", text)
        except Exception as exc:  # never a crash; it's still due, and comes back later
            print(f"[presence] remark: {type(exc).__name__}: {exc}")
            remarks.result(False)

    def proactive(kind: str, place: str, hour: int, event: str | None) -> str | None:
        """A due opener, event or back-off line's text (4.4 PR 3); None: an opener with nothing
        to talk about, skipped."""
        if kind == "backoff":
            return backoff_turn()
        if kind == "event":
            if event == "music_stopped":
                offer, skip = remarks.offers.plan()
                offer_music = offer and "music" not in skip
                remarks.offering(["music"] if offer_music else [])
                return event_turn(event, place, hour, offer_music)
            if event == "late":
                return event_turn(event, place, hour, False,
                                  clock_text=datetime.now().strftime("%H:%M"))
            return event_turn(event, place, hour, False, devices=remarks.idle_words())
        now = read_state(state(place) if state else {})
        mine = {k: v for k, v in now.items() if k in READS.get(place, ())}
        topics = remarks.topics
        room = bool(_room_facts(place, mine) or offer_keys(place, now))
        kind = kinds.pick((["room"] if room else []) + (topics.kinds() if topics else []))
        # at the workbench, Dummy's loose ends first (spec PR 4: place-aware)
        prefer = (lambda t: (t.data or {}).get("project") == "dummy") \
            if kind == "loose_end" and place == "workbench" else None
        topic = topics.pick(kind, prefer) if kind not in (None, "room") else None
        if kind is None or (kind != "room" and topic is None):
            remarks.skip_opener()  # nothing worth saying: no opener, and the clock moves on
            return None
        if kind == "room":
            offer, skip = remarks.offers.plan()
            remarks.offering(offer_keys(place, now, skip) if offer else [])
            return room_turn(place, hour, now, offer, skip)
        if kind == "loose_end" and topic.data:
            asked.append(topic.data)
        return opener_turn(kind, topics.render(topic), place, hour)

    def on_result(said: bool) -> None:  # a said corner remark told the printer's news
        done, marks[:] = list(marks), []
        threads, asked[:] = list(asked), []
        if said and remarks.loose is not None:  # a loose-end question was said
            for thread in threads:
                try:
                    remarks.loose.said(thread)
                except Exception as exc:
                    print(f"[presence] loose end said: {type(exc).__name__}: {exc}")
        if said and on_printer_said is not None:
            for job, kind in done:
                try:
                    on_printer_said(job, kind)
                except Exception as exc:
                    print(f"[presence] printer said: {type(exc).__name__}: {exc}")

    remarks = Remarks(lambda *due: threading.Thread(target=say, args=due, daemon=True).start(),
                      mode, Timings() if calm else LIVELY, on_result=on_result, openers=openers)
    return remarks


def _start(queue, mode, state, env, data, models_dir, sysfs, without, kept_news=None,
           on_printer_said=None) -> Hub:
    from presence.cameras import BenchCamera, LaptopCamera, find_cameras
    cams = find_cameras(sysfs, env)
    if "laptop" not in cams:
        return without("no laptop camera found")
    from presence.models import FaceId, PersonDetector
    from presence.places import Places
    from presence.watcher import Watcher

    door = config.load_door(data / "presence.json")
    remarks = remarks_for(queue, mode, state, env, on_printer_said)

    def on_arrive(away, first, place):  # `first` (of the day): the start greets him now (4.4)
        remarks.arrived()  # no remark where he arrives: the hello is the line (Tudor)
        queue("presence", hello_with_news(away, place, mode(), datetime.now().hour, kept_news))

    places = Places(
        door,
        on_arrive=on_arrive,
        # the bye is ready-made and said at once (presence/byes.py, main.py "bye")
        on_leave=lambda: queue("bye", bye_turn(mode())),
        state_file=data / "presence_state.json")
    frames = {"laptop": LaptopCamera(cams["laptop"])}
    if "bench" in cams and env.get("APPY_PRESENCE_CAMERAS", "").strip() != "laptop":
        frames["bench"] = BenchCamera(cams["bench"])
    detector = PersonDetector(models_dir / FILES["yolo"])
    faces = FaceId(models_dir / FILES["yunet"], models_dir / FILES["sface"],
                   config.load_face(data / "face.npy"))
    hub = Hub(places)
    hub.remarks = remarks
    hub.watcher = Watcher(frames, detector, faces, places, hub, door=door,
                          furniture=config.furniture(data / "presence.json"),
                          bench_furniture=config.furniture(data / "presence.json",
                                                           config.BENCH_FURNITURE),
                          debug=env.get("APPY_PRESENCE_DEBUG", "").strip() == "1")
    hub.watcher.start()
    print(f"[presence] watching {' + '.join(frames)} ({'GPU' if detector.on_gpu else 'CPU'})")
    return hub
