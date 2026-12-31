"""Presence (Appy 4.2, PR 2a): where Tudor is in the room, seen through the laptop and the
workbench cameras. See docs/superpowers/specs/2026-12-04-presence-design.md.

The screen lock this used to follow is gone (Tudor, 2026-12-04). Without a camera that can see,
Appy treats him as in the room and says no hello or bye.
"""

import dataclasses
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from presence import config
from presence.cameras import SYSFS
from presence.hub import Hub
from presence.models import FILES, MODELS_DIR
from presence.openers import Kinds, OpenerClock
from presence.remarks import CHATTY_IDLE_S, LIVELY, Remarks, Timings
from presence.state import read_state
from presence.turns import (READS, TimeLimit, _room_facts, backoff_turn, break_turn, bye_turn, event_turn,
                            hello_turn, hello_with_news, offer_keys, opener_turn, printer_busy,
                            printer_now, remark_turn, room_turn, screen_turn, worth_a_remark)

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
                on_printer_said: Callable[[str, str], None] | None = None, *,
                clock: Callable[[], float] = time.monotonic,
                hour: Callable[[], int] | None = None, rng=None, sync: bool = False) -> Remarks:
    """The remark rules (PR 2b), wired to say what's due: what's on is read in a background
    thread (state(place) gives the readers, see presence/state.py), then the turn is queued as
    "remark" for main.py, which reports back whether it was said. Openers, event lines and the
    back-off (4.4 PR 3), screen lines too (4.5 PR 5), are queued as "proactive"; APPY_OPENERS=0
    turns them off. `clock`, `hour`, `rng` and `sync` (say in the ticking thread) are for the
    simulated afternoon."""
    calm = env.get("APPY_PRESENCE_CALM", "").strip() == "1"
    if calm:
        print("[presence] calm timings (APPY_PRESENCE_CALM)")
    openers = OpenerClock(clock=clock, rng=rng) if env.get("APPY_OPENERS", "1").strip() != "0" else None
    if openers is None:
        print("[presence] openers off (APPY_OPENERS=0)")
    kinds = Kinds(rng)  # the opener kinds take turns, across openers

    marks: list[tuple[str, str]] = []  # what the queued corner remark told about the printer
    asked: list[dict] = []  # the loose end the queued opener asks about (4.4 PR 4)
    about: list = []  # the queued opener's topic, for presence.topics.Answered

    def say(kind: str, place: str, minutes: int, came_from: str | None = None) -> None:
        try:
            hour = datetime.now().hour
            marks.clear()
            asked.clear()
            about.clear()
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
                if not worth_a_remark(place, now, offer, skip):
                    remarks.nothing_to_say()
                    return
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
            if event == "screen":
                return screen_line(place, hour)
            return event_turn(event, place, hour, False, devices=remarks.idle_words())
        now = read_state(state(place) if state else {})
        mine = {k: v for k, v in now.items() if k in READS.get(place, ())}
        topics = remarks.topics
        room = bool(_room_facts(place, mine) or offer_keys(place, now))
        screen = screen_topic(place)
        kind = kinds.pick((["room"] if room else []) + (topics.kinds() if topics else [])
                          + (["screen"] if screen else []))
        if kind == "screen":  # what he's on, on the laptop (4.5 PR 5)
            remarks.opener_is("screen")  # held to the desk until it's said
            remarks.screen.used(screen)
            return opener_turn("screen", screen.text, place, hour)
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
        about.append(topic)
        return opener_turn(kind, topics.render(topic), place, hour)

    def screen_line(place: str, hour: int) -> str | None:
        """A due screen event's line (4.5 PR 5); the slicer's also says how the printer is."""
        ev = remarks.screen_event()
        if ev is None:
            remarks.result(False)
            return None
        also = ""
        if ev.place == "Bambu Studio" and state:  # spec 2c: "can tie into printer status"
            readers = state(place)
            if "printer" in readers:
                also = printer_now(read_state({"printer": readers["printer"]}).get("printer")) \
                    or ""
        return screen_turn(ev.kind, ev.fact, place, hour, also=also)

    def screen_topic(place: str):
        """The screen opener's fact, only at the desk (presence/screen.py), or None."""
        if remarks.screen is None or place != "desk":
            return None
        try:
            return remarks.screen.topic()
        except Exception as exc:
            print(f"[presence] screen: {type(exc).__name__}: {exc}")
            return None

    def on_result(said: bool, line: str) -> None:  # a said corner remark told the printer's news
        done, marks[:] = list(marks), []
        threads, asked[:] = list(asked), []
        topics, about[:] = list(about), []
        if said and line and remarks.answered is not None:  # his next turn may answer it
            for topic in topics:
                remarks.answered.said(topic)
        if said and line and remarks.loose is not None:  # a loose-end question was said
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

    def spawn(*due):
        if sync:
            say(*due)
        else:
            threading.Thread(target=say, args=due, daemon=True).start()

    timings = Timings() if calm else LIVELY
    idle_off_s = timings.idle_s
    if env.get("APPY_ROBOTS_CHATTY", "").strip().lower() in ("1", "max"):  # testing the robots: Dummy's idle line soon
        timings = dataclasses.replace(timings, idle_s=CHATTY_IDLE_S)
        print(f"[presence] chatty test mode (APPY_ROBOTS_CHATTY): Dummy's idle line after {CHATTY_IDLE_S:.0f} s")
    remarks = Remarks(spawn, mode, timings, clock=clock,
                      on_result=on_result, openers=openers, rng=rng,
                      **({"hour": hour} if hour is not None else {}))
    remarks.idle_off_s = idle_off_s
    return remarks


def _start(queue, mode, state, env, data, models_dir, sysfs, without, kept_news=None,
           on_printer_said=None) -> Hub:
    from presence.cameras import BenchCamera, LaptopCamera, bench_finder, find_cameras
    cams = find_cameras(sysfs, env)
    if "laptop" not in cams:
        return without("no laptop camera found")
    from presence.models import FaceId, PersonDetector
    from presence.places import Places
    from presence.watcher import Watcher

    door = config.load_door(data / "presence.json")
    remarks = remarks_for(queue, mode, state, env, on_printer_said)

    hellos = TimeLimit(env)

    def on_arrive(away, first, place):  # `first` (of the day): the start greets him now (4.4)
        remarks.arrived()  # no remark where he arrives: the hello is the line (Tudor)
        queue("presence", hello_with_news(away, place, mode(), datetime.now().hour, kept_news, hellos))

    places = Places(
        door,
        on_arrive=on_arrive,
        # the bye is ready-made and said at once (presence/byes.py, main.py "bye")
        on_leave=lambda: queue("bye", bye_turn(mode())),
        state_file=data / "presence_state.json")
    frames = {"laptop": LaptopCamera(cams["laptop"])}
    if "bench" in cams and env.get("APPY_PRESENCE_CAMERAS", "").strip() != "laptop":
        frames["bench"] = BenchCamera(cams["bench"], locate=lambda: find_cameras(sysfs, env).get("bench"))
    detector = PersonDetector(models_dir / FILES["yolo"])
    faces = FaceId(models_dir / FILES["yunet"], models_dir / FILES["sface"],
                   config.load_face(data / "face.npy"))
    hub = Hub(places)
    hub.remarks = remarks
    hub.watcher = Watcher(frames, detector, faces, places, hub, door=door,
                          furniture=config.furniture(data / "presence.json"),
                          bench_furniture=config.furniture(data / "presence.json",
                                                           config.BENCH_FURNITURE),
                          debug=env.get("APPY_PRESENCE_DEBUG", "").strip() == "1",
                          find_bench=bench_finder(sysfs, env))
    hub.watcher.start()
    print(f"[presence] watching {' + '.join(frames)} ({'GPU' if detector.on_gpu else 'CPU'})")
    if "bench" not in frames and env.get("APPY_PRESENCE_CAMERAS", "").strip() != "laptop":
        print("[presence] no workbench camera plugged in: he can't be seen at the workbench "
              "until it is (Appy picks it up within a few seconds)")
    return hub
