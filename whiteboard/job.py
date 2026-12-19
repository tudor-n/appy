"""The whiteboard job: "grab the whiteboard" starts it and returns at once; it runs in the
background (a good run is ~15-30 s, a bad one over a minute), one at a time, and ends with one
self-started turn (source "whiteboard") whatever happened; one started from the phone (its photo,
or the tool in a phone turn) hands that line back to the phone instead.

The steps: frames (whiteboard/frames.py) -> the sharpest -> where's the board? -> straighten (or
cut out) and clean (board.py) -> Gemma reads it (read.py) -> to-dos -> diagrams drawn
(tablet.mermaid, one fix each, one time budget for all; a failure shows the cropped photo) ->
the photo and Markdown kept on the laptop -> a desk note and tasks (by code) -> the tablet ->
"copy that". Then, 15 minutes on, if the camera still shows the board, one reminder.

Where's the board (T1, 12 Dec: a board a third of the frame wide on a light wall): found
locally first (board.find_board: a bright region, else its frame's outline); else the model is
asked where it is on the whole frame (a small side call, ~2-4 s), and the padded box is read,
straightened when the frame shows inside it. Only the model says there's no board. The read
gets the board alone, so the model sees it at the most detail it can.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from tablet.mermaid import SHOW_BUDGET_S
from taste.llm import LLMCutOff, LLMError
from whiteboard import board
from whiteboard.frames import CaptureError
from whiteboard.lines import (NOT_A_BOARD, REMINDER_TURN, problem_turn, result_turn,
                              unreadable_turn)
from whiteboard.read import (COULDNT, COULDNT_READ, SMALL_BOARD_PX, locate_board, markdown, mostly_unreadable,
                             note_title, read_board, sort_todos)

SOURCE = "whiteboard"
SAID = "(whiteboard capture)"     # what the desk's log records as said
MAX_TASKS = 20
READ_WIDTH = 1920                 # the cleaned photo sent to the model, at most this wide
LOCATE_WIDTH = 1280               # the whole frame, for "where's the board?" (T1: 1280 and 960
                                  # gave the same box)
REMIND_AFTER_S = 15 * 60
REMIND_EVERY_S = 60.0
REMIND_FOR_S = 2 * 3600           # stop looking after this
SAME_VIEW = 0.6

# what a read that ran past its limit on a small board counts as: all of it unreadable
CUT_OFF_READING = {"is_whiteboard": True, "title": "", "lines": [], "todos": [], "diagrams": [],
                   "unreadable": ["all of it (the read ran on past its limit)"]}

STARTED = {"started": True, "note": ("Reading the whiteboard in the background; the result "
                                     "comes in a minute. Just say a short 'on it'.")}
BUSY = {"busy": True, "note": "Still reading the last one: tell him so in a few words."}


class NotABoard(Exception):
    pass


class ReadFailed(Exception):
    def __init__(self, message: str, frame: np.ndarray):
        super().__init__(message)
        self.frame = frame


@dataclass
class Capture:
    frame: np.ndarray            # the sharpest frame, as the camera saw it
    scores: list[float]
    found: board.Found           # where the board is in it, and which way found it
    straight: np.ndarray
    clean: np.ndarray
    reading: dict
    todos: list[str]
    diagrams: list[dict]         # {caption, mermaid, drawn, png, crop}
    timings: dict[str, float] = field(default_factory=dict)
    unreadable_board: bool = False  # most of it couldn't be read: shown, not filed


def _thread(fn, *args) -> None:
    threading.Thread(target=fn, args=args, daemon=True, name="whiteboard").start()


def _timer(delay: float, fn):
    t = threading.Timer(delay, fn)
    t.daemon = True
    t.start()
    return t


def _home(path: Path) -> str:
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def _fit(img: np.ndarray, width: int) -> np.ndarray:
    h, w = img.shape[:2]
    if w <= width:
        return img
    return cv2.resize(img, (width, round(h * width / w)), interpolation=cv2.INTER_AREA)


class Whiteboard:
    def __init__(self, camera, llm, diagrams, *, store_dir: Path, tablet=None, desk=None,
                 copyable=None, queue: Callable[[str, str | None], None] | None = None,
                 present: Callable[[], bool] = lambda: True,
                 mode: Callable[[], str] = lambda: "banter",
                 clock: Callable[[], float] = time.monotonic,
                 today: Callable[[], date] = date.today,
                 now: Callable[[], datetime] = datetime.now,
                 card: Callable[[dict], None] | None = None,
                 run: Callable = _thread, timer: Callable = _timer):
        self.camera, self.llm, self.diagrams = camera, llm, diagrams
        self.store_dir = Path(store_dir)
        self.tablet, self.desk, self.copyable = tablet, desk, copyable
        self._queue = queue or (lambda source, text: None)
        self._present, self._mode, self._clock, self._today = present, mode, clock, today
        self._now, self._card = now, card
        self._run, self._timer = run, timer
        self._lock = threading.Lock()
        self._busy = False
        self._stopped = False
        self._watch: dict | None = None   # the reminder: {frame, since, timer}

    # -- the tool ---------------------------------------------------------------------------
    def busy(self) -> bool:
        with self._lock:
            return self._busy

    def start(self, project: str | None = None,
              done: Callable[[str], None] | None = None) -> str:
        """The tool: starts the job (`project`: a desk slug, None for General) and returns.
        `done`: the tool ran in a phone turn, so the turn's line goes there (back to the phone),
        as start_with's does, instead of a self-started turn said on the laptop."""
        with self._lock:
            if self._busy:
                return json.dumps(BUSY)
            self._busy = True
        print(f"[whiteboard] capture started (project: {project or 'general'})")
        if done is None:
            self._run(self._job, project)
        else:
            self._run(self._job, project, None, done)
        return json.dumps(STARTED)

    def start_with(self, frame: np.ndarray, project: str | None,
                   done: Callable[[str], None]) -> bool:
        """A photo that didn't come from the camera (the phone's): the same job on `[frame]`, the
        turn's line goes to `done` instead of a self-started turn, and no "camera's still on the
        board" reminder. False (nothing started) when a job is running."""
        with self._lock:
            if self._busy:
                return False
            self._busy = True
        print(f"[whiteboard] phone photo (project: {project or 'general'})")
        self._run(self._job, project, [frame], done)
        return True

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            self._cancel_watch()

    def _job(self, project: str | None, frames: list[np.ndarray] | None = None,
             done: Callable[[str], None] | None = None) -> None:
        started = self._clock()
        try:
            turn = self._capture(project, frames)
        except Exception as exc:  # a bug must still end in a line, never silence
            print(f"[whiteboard] failed: {type(exc).__name__}: {exc}")
            turn = problem_turn("Something went wrong while I was reading the board.")
        finally:
            with self._lock:
                self._busy = False
        print(f"[whiteboard] done in {self._clock() - started:.1f} s")
        if done is not None:
            done(turn)
        else:
            self._queue(SOURCE, turn)

    # -- the steps ---------------------------------------------------------------------------
    def _capture(self, project: str | None, frames: list[np.ndarray] | None = None) -> str:
        watch = frames is None   # only a camera capture leaves the camera pointing at the board
        if frames is None:
            try:
                frames = self.camera.grab()
            except CaptureError as exc:
                return problem_turn(str(exc))
        try:
            cap = self.process(frames)
        except NotABoard:
            return problem_turn(NOT_A_BOARD)
        except ReadFailed as exc:
            photo, _ = self._keep(exc.frame)
            return problem_turn(f"I couldn't read the board ({exc}). The photo is kept at "
                                f"{_home(photo)}.")
        return self.deliver(cap, project, watch)

    def process(self, frames: list[np.ndarray], crop_from_model: bool = False) -> Capture:
        """Frames -> the read board, its to-dos and drawn diagrams. Raises NotABoard,
        ReadFailed. No filing, no tablet: dev/check_whiteboard.py runs just this
        (`crop_from_model`: ask the model where the board is even when it's found locally)."""
        timings: dict[str, float] = {}
        t = time.monotonic()
        frame, scores = board.sharpest(frames)
        found = None if crop_from_model else board.find_board(frame)
        timings["find"] = time.monotonic() - t
        asked = found is None
        if found is None:
            found = self._locate(frame, timings)
        straight, clean, reading = self._read(frame, found, timings)
        if not reading["is_whiteboard"] and not asked:
            # found locally but it isn't one (a window, a sheet of paper): ask where the board is
            found = self._locate(frame, timings)
            straight, clean, reading = self._read(frame, found, timings)
        if not reading["is_whiteboard"]:
            raise NotABoard()
        todos = sort_todos(reading["lines"], reading["todos"])
        unreadable = mostly_unreadable(reading, found.size[0])
        t = time.monotonic()
        diagrams = []
        # one time budget for all of them, like a tablet show(); past it (or when mmdc can't
        # draw at all) draw_src gives None without asking for a fix, and the crop is shown
        deadline = self.diagrams.clock() + SHOW_BUDGET_S
        for d in [] if unreadable else reading["diagrams"]:  # unreadable: only the photo shows
            if not d.get("readable", True):  # its labels are "???": the photo of it instead
                diagrams.append({"caption": d["caption"], "mermaid": d["mermaid"], "drawn": False,
                                 "unreadable": True, "png": None,
                                 "crop": board.crop(clean, d["box"])})
                continue
            png, src = self.diagrams.draw_src(d["mermaid"], deadline)
            diagrams.append({"caption": d["caption"], "mermaid": src, "drawn": png is not None,
                             "png": png, "crop": None if png else board.crop(clean, d["box"])})
        timings["diagrams"] = time.monotonic() - t
        return Capture(frame, scores, found, straight, clean, reading, todos, diagrams, timings,
                       unreadable)

    def _locate(self, frame: np.ndarray, timings: dict) -> board.Found:
        """Asks the model where the board is. Raises NotABoard when it says there's none; the
        whole frame when it can't say (it failed, or no usable box)."""
        t = time.monotonic()
        try:
            where = locate_board(self.llm, board.to_jpeg(_fit(frame, LOCATE_WIDTH), 85))
        except LLMError as exc:
            print(f"[whiteboard] couldn't ask where the board is: {exc}")
            where = {"is_whiteboard": True, "box": None}
        finally:
            timings["locate"] = timings.get("locate", 0.0) + time.monotonic() - t
        if not where["is_whiteboard"]:
            raise NotABoard()
        h, w = frame.shape[:2]
        if where["box"] is None:
            return board.Found(None, (0, 0, w, h), "whole frame")
        return board.in_box(frame, where["box"])

    def _read(self, frame: np.ndarray, found: board.Found, timings: dict):
        t = time.monotonic()
        straight = board.board_image(frame, found)
        clean = board.clean(straight)
        timings["image"] = timings.get("image", 0.0) + time.monotonic() - t
        t = time.monotonic()
        try:
            reading = read_board(self.llm, board.to_jpeg(_fit(clean, READ_WIDTH), 90))
        except LLMCutOff as exc:
            if found.size[0] >= SMALL_BOARD_PX:  # a long board, maybe: the read failed
                raise ReadFailed(str(exc), frame) from exc
            # T1, one live run: on a board 503 px wide it wrote lines of "[?] [?] [?]" past
            # its limit; there can't be that much legible writing on a board this small
            print(f"[whiteboard] the read ran on past its limit on a {found.size[0]} px board")
            reading = dict(CUT_OFF_READING, unreadable=list(CUT_OFF_READING["unreadable"]))
        except LLMError as exc:
            raise ReadFailed(str(exc) or "the model didn't answer", frame) from exc
        finally:
            timings["read"] = timings.get("read", 0.0) + time.monotonic() - t
        return straight, clean, reading

    def _keep(self, frame: np.ndarray,
              clean: np.ndarray | None = None) -> tuple[Path, Path | None]:
        """The photo on the laptop, outside every repo: <date>-<hash>.jpg (its Markdown goes
        beside it as .md, the cleaned board as -clean.jpg). Returns (photo, cleaned photo or
        None when there was no cleaned board)."""
        data = board.to_jpeg(frame, 92)
        name = f"{self._today().isoformat()}-{hashlib.sha1(data).hexdigest()[:6]}"
        self.store_dir.mkdir(parents=True, exist_ok=True)
        photo = self.store_dir / f"{name}.jpg"
        photo.write_bytes(data)
        clean_path = None
        if clean is not None:
            clean_path = photo.with_name(f"{name}-clean.jpg")
            clean_path.write_bytes(board.to_jpeg(clean, 90))
        return photo, clean_path

    def _send_card(self, cap: Capture, clean_photo: Path | None, md: Path | None, filed: dict,
                   unreadable_board: bool) -> None:
        """One card for the overlay per delivered capture; it never stops the turn."""
        if self._card is None:
            return
        r = cap.reading
        try:
            self._card({
                "title": r["title"], "photo": str(clean_photo.resolve()) if clean_photo else "",
                "md": str(md.resolve()) if md else None, "todos": len(cap.todos),
                "diagrams": len(cap.diagrams),
                "project": filed.get("where") if filed.get("filed") else None,
                "filed": bool(filed.get("filed")), "unreadable": len(r["unreadable"]),
                "unreadable_board": unreadable_board, "at": self._now().strftime("%-d %b %H:%M")})
        except Exception as exc:
            print(f"[whiteboard] card failed: {type(exc).__name__}: {exc}")

    def deliver(self, cap: Capture, project: str | None, watch: bool = True) -> str:
        if cap.unreadable_board:
            return self._deliver_unreadable(cap, watch)
        day = self._today()
        photo, clean_photo = self._keep(cap.frame, cap.clean)
        md = markdown(cap.reading, cap.todos, cap.diagrams, day, _home(photo))
        saved = photo.with_suffix(".md")
        saved.write_text(md, encoding="utf-8")
        filed = self._file(cap, md, project, day, _home(photo))
        shown = self._show(cap, day, photo.stem)  # {"shown": bool, "unshown": why not}
        if self.copyable is not None:
            self.copyable.offer(md, "whiteboard")
        if watch:
            self._watch_board(cap.frame)
        self._send_card(cap, clean_photo, saved, filed, False)
        r = cap.reading
        return result_turn({
            "title": r["title"], "lines": r["lines"], "todos": len(cap.todos),
            "drawn": sum(d["drawn"] for d in cap.diagrams),
            "undrawn": sum(not d["drawn"] and not d.get("unreadable") for d in cap.diagrams),
            "unread": sum(bool(d.get("unreadable")) for d in cap.diagrams),
            "unreadable": len(r["unreadable"]), "saved": _home(saved), **shown, **filed})

    def _deliver_unreadable(self, cap: Capture, watch: bool = True) -> str:
        """Most of it couldn't be read (T1: the board too small in the picture): no note full
        of [?] on the desk, no tasks, nothing to copy; the photo is kept and shown, so he can
        see what Appy saw, and the line says why."""
        photo, clean_photo = self._keep(cap.frame, cap.clean)
        width = cap.found.size[0]
        print(f"[whiteboard] couldn't read most of it (the board is {width} px wide): not filed")
        shown = self._show_photo(cap, photo.stem)
        if watch:
            self._watch_board(cap.frame)
        self._send_card(cap, clean_photo, None, {}, True)
        return unreadable_turn({"width": width, "small": width < SMALL_BOARD_PX,
                                "photo": _home(photo), **shown})

    def _show_photo(self, cap: Capture, name: str) -> dict:
        if self.tablet is None:
            return {"shown": False, "unshown": "it's off"}
        title = cap.reading["title"] or "whiteboard"
        try:
            self.tablet.store.add_image(SOURCE, board.to_jpeg(cap.clean),
                                        caption=f"{title}: couldn't read most of it", show=False,
                                        group=f"whiteboard-{name}")
            self.tablet.store.show_latest(SOURCE)
            return {"shown": True}
        except Exception as exc:
            print(f"[whiteboard] couldn't put it on the tablet: {type(exc).__name__}: {exc}")
            return {"shown": False, "unshown": "couldn't show it"}

    def _file(self, cap: Capture, md: str, project: str | None, day: date, photo: str) -> dict:
        if self.desk is None:
            return {"filed": False, "why": "the desk is off"}
        title = note_title(cap.reading["title"], day)
        body = md.split("\n", 1)[1].strip() if "\n" in md else ""
        try:
            data = json.loads(self.desk.file_note(f"{title} (photo: {photo})", body, project,
                                                  said=SAID))
        except (ValueError, TypeError) as exc:
            return {"filed": False, "why": f"the desk gave a bad answer: {exc}"}
        if not isinstance(data, dict) or "error" in data:
            why = str(data.get("error")) if isinstance(data, dict) else "a bad answer"
            print(f"[whiteboard] not filed: {why}")
            return {"filed": False, "why": why}
        tasks = 0
        for todo in cap.todos[:MAX_TASKS]:
            try:
                done = json.loads(self.desk.add(kind="task", text=todo, project=project, said=SAID))
            except (ValueError, TypeError):
                continue
            tasks += isinstance(done, dict) and "error" not in done
        if tasks < min(len(cap.todos), MAX_TASKS):
            print(f"[whiteboard] filed {tasks} of {len(cap.todos)} to-dos as tasks")
        if "body_lines" not in data:
            print("[whiteboard] the Mac's desk kept only the note's line: deploy appy_memory")
        return {"filed": True, "where": data.get("title") or "General",
                "body_kept": "body_lines" in data, "tasks": tasks}

    def _show(self, cap: Capture, day: date, name: str) -> dict:
        """The group on the tablet: each diagram (or its cropped photo), the text, and the
        cleaned photo on top. Shown once, at the end."""
        if self.tablet is None:
            return {"shown": False, "unshown": "it's off"}
        store, group = self.tablet.store, f"whiteboard-{name}"
        title = cap.reading["title"] or "whiteboard"
        try:
            for d in cap.diagrams:
                if d["drawn"]:
                    store.add_image(SOURCE, d["png"], caption=d["caption"], show=False, group=group)
                else:
                    img = d["crop"] if d["crop"] is not None else cap.clean
                    why = COULDNT_READ if d.get("unreadable") else COULDNT
                    store.add_image(SOURCE, board.to_jpeg(img), caption=f"{d['caption']}: {why}",
                                    show=False, group=group)
            text = markdown(cap.reading, cap.todos, [], day, None)
            if cap.diagrams:
                text += "\n" + "Diagrams (on their own pages): " + ", ".join(
                    d["caption"] for d in cap.diagrams) + "\n"
            store.add_text(SOURCE, text, caption=title, show=False, group=group)
            store.add_image(SOURCE, board.to_jpeg(cap.clean), caption=title, show=False, group=group)
            store.show_latest(SOURCE)
            return {"shown": True}
        except Exception as exc:
            print(f"[whiteboard] couldn't put it on the tablet: {type(exc).__name__}: {exc}")
            return {"shown": False, "unshown": "couldn't show it"}

    # -- "camera's still on the whiteboard" ------------------------------------------------------
    def _cancel_watch(self) -> None:
        if self._watch and self._watch.get("timer") is not None:
            try:
                self._watch["timer"].cancel()
            except Exception:
                pass
        self._watch = None

    def _watch_board(self, frame: np.ndarray) -> None:
        with self._lock:
            self._cancel_watch()
            if self._stopped:
                return
            watch = {"frame": frame, "since": self._clock(), "timer": None}
            self._watch = watch
            watch["timer"] = self._timer(REMIND_AFTER_S, lambda: self._check(watch))

    def _check(self, watch: dict) -> None:
        with self._lock:
            if self._watch is not watch or self._stopped:
                return  # a newer capture took over, or Appy is stopping
        if self._clock() - watch["since"] > REMIND_FOR_S:
            self._end_watch(watch)
            return
        frame = self.camera.preview()
        if frame is not None:
            # the view alone: a board only the model found (T1) isn't found in a preview
            still = board.same_view(frame, watch["frame"]) >= SAME_VIEW
            if not still:  # turned back to the bench
                print("[whiteboard] the camera is off the board")
                self._end_watch(watch)
                return
            if self._present() and self._mode() != "focus":
                print("[whiteboard] the camera is still on the board: saying so")
                self._queue(SOURCE, REMINDER_TURN)
                self._end_watch(watch)
                return
        with self._lock:
            if self._watch is watch and not self._stopped:
                watch["timer"] = self._timer(REMIND_EVERY_S, lambda: self._check(watch))

    def _end_watch(self, watch: dict) -> None:
        with self._lock:
            if self._watch is watch:
                self._watch = None
