import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np

import whiteboard
from taste.llm import LLMError
from tablet.clipboard import Copyable
from tablet.mermaid import SHOW_BUDGET_S, Diagrams, MermaidUnavailable
from tablet.store import ShownStore
from tests.fakes import capture_stdout
from tests.test_whiteboard_board import LIGHT_CORNERS, clutter, light_wall, scene
from whiteboard import job as job_mod
from whiteboard import read as read_mod
from whiteboard.frames import CaptureError
from whiteboard.job import Whiteboard
from whiteboard.lines import NOT_A_BOARD, REMINDER_TURN

READING = {"is_whiteboard": True, "title": "Fifi plan",
           "lines": ["Fifi plan", "- [ ] order PLA", "TODO: fix wrist", "wrist servo MG996R"],
           "todos": [], "unreadable": ["a word under the box"],
           "diagrams": [{"caption": "power", "mermaid": "flowchart LR\nA-->B", "box": [10, 10, 40, 40]},
                        {"caption": "sketch", "mermaid": "flowchart ??", "box": [50, 50, 90, 90]}]}


# T1's read of the real board (12 Dec): a board too far away to read
T1_READING = {"is_whiteboard": True, "title": "Architecture diagram",
              "lines": ["Architecture [?] an", "[-] [?] [?] [?]", "[?] [?] [?]", "[?] [?] [?]",
                        "[?] [?] [?]"],
              "todos": ["[?] [?]"],
              "diagrams": [{"caption": "Architecture diagram", "box": [230, 240, 550, 870],
                            "mermaid": 'flowchart TD\nA["???"] --> B["???"]\nB --> C["???"]'}],
              "unreadable": ["top line: 'Architecture [?] an'", "diagram area: several words"]}


def png() -> bytes:
    import cv2
    return cv2.imencode(".png", np.full((80, 120, 3), 255, np.uint8))[1].tobytes()


class FakeCamera:
    def __init__(self, frames=None, error=None, preview=None, raise_on_grab=False):
        self.frames, self.error, self.previews = frames, error, list(preview or [])
        self.raise_on_grab = raise_on_grab

    def grab(self):
        if self.raise_on_grab:
            raise AssertionError("the camera must not be used")
        if self.error:
            raise CaptureError(self.error)
        return self.frames if self.frames is not None else [scene(), scene()]

    def preview(self):
        return self.previews.pop(0) if self.previews else None


NO_BOARD = {"is_whiteboard": False, "box": {"top": 0, "left": 0, "bottom": 0, "right": 0}}


def where(left, top, right, bottom):
    """The locate call's answer, in thousandths."""
    return {"is_whiteboard": True, "box": {"top": top, "left": left, "bottom": bottom,
                                           "right": right}}


class FakeLLM:
    """The read answers `answer` (or each of `answers` in turn); "where's the board?" answers
    `where` (or raises `where_error`). `asked` lists ("read" | "locate", the image's size)."""
    def __init__(self, answer=READING, error=None, where=NO_BOARD, where_error=None, answers=None):
        self.answers = list(answers) if answers else None
        self.answer, self.error, self.where, self.where_error = answer, error, where, where_error
        self.calls, self.asked = 0, []

    def complete_json(self, prompt, schema, timeout=None, images=None):
        import cv2
        self.calls += 1
        kind = "locate" if schema is read_mod.LOCATE_SCHEMA else "read"
        img = cv2.imdecode(np.frombuffer(images[0], np.uint8), cv2.IMREAD_COLOR)
        self.asked.append((kind, img.shape[1::-1]))
        if kind == "locate":
            if self.where_error:
                raise self.where_error
            return json.loads(json.dumps(self.where))
        if self.error:
            raise self.error
        answer = self.answers.pop(0) if self.answers else self.answer
        return json.loads(json.dumps(answer))


class FakeDiagrams:
    def __init__(self):
        self.deadlines = []

    def clock(self):
        return 100.0

    def draw_src(self, src, deadline=None):
        self.deadlines.append(deadline)
        return (png(), src + "\n%% fixed") if "??" not in src else (None, src)


class FakeDesk:
    def __init__(self, note=None, task_error=False):
        self.notes, self.tasks = [], []
        self.note = note if note is not None else {"kind": "note", "project": "fifi",
                                                   "title": "Fifi", "commit": "c1", "body_lines": 9}
        self.task_error = task_error

    def file_note(self, text, body, project, said=""):
        self.notes.append((text, body, project))
        return json.dumps(self.note)

    def add(self, **fields):
        self.tasks.append(fields)
        fail = self.task_error(fields["text"]) if callable(self.task_error) else self.task_error
        return json.dumps({"error": "nope"} if fail else {"kind": "task", "commit": "c"})


class Timers:
    def __init__(self):
        self.pending = []

    def __call__(self, delay, fn):
        t = SimpleNamespace(delay=delay, fn=fn, cancelled=False)
        t.cancel = lambda: setattr(t, "cancelled", True)
        self.pending.append(t)
        return t

    def fire(self):
        t = self.pending.pop(0)
        if not t.cancelled:
            t.fn()
        return t


class JobTests(unittest.TestCase):
    def setUp(self):
        self.out = capture_stdout(self)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.queued = []
        self.desk = FakeDesk()
        self.store = ShownStore(self.root / "shown")
        self.copyable = Copyable()
        self.timers = Timers()
        self.now = [0.0]
        self.present, self.mode = True, "banter"
        self.runs = []
        self.cards = []

    def make(self, camera=None, llm=None, desk="default", tablet=True, run=None, diagrams=None,
             card="default"):
        return Whiteboard(camera or FakeCamera(), llm or FakeLLM(), diagrams or FakeDiagrams(),
                          store_dir=self.root / "wb",
                          tablet=SimpleNamespace(store=self.store) if tablet else None,
                          desk=self.desk if desk == "default" else desk, copyable=self.copyable,
                          queue=lambda source, text: self.queued.append((source, text)),
                          present=lambda: self.present, mode=lambda: self.mode,
                          clock=lambda: self.now[0], today=lambda: date(2026, 12, 12),
                          now=lambda: datetime(2026, 12, 12, 9, 5),
                          card=self.cards.append if card == "default" else card,
                          run=run or (lambda fn, *a: fn(*a)), timer=self.timers)

    def test_a_good_board_end_to_end(self):
        wb = self.make()
        out = json.loads(wb.start("fifi"))
        self.assertTrue(out["started"])
        self.assertIn("on it", out["note"])
        # the desk: one note with the Markdown, a task per to-do, all in fifi
        (text, body, project), = self.desk.notes
        self.assertEqual(project, "fifi")
        self.assertTrue(text.startswith("Whiteboard, 12 Dec: Fifi plan (photo: "))
        self.assertIn("```mermaid\nflowchart LR\nA-->B\n%% fixed\n```", body)  # the fixed source
        self.assertIn("couldn't turn this into a diagram", body)
        self.assertNotIn("# Whiteboard", body)
        self.assertEqual([t["text"] for t in self.desk.tasks], ["order PLA", "fix wrist"])
        self.assertEqual({t["project"] for t in self.desk.tasks}, {"fifi"})
        # kept on the laptop
        photos = list((self.root / "wb").glob("2026-12-12-*[0-9a-f].jpg"))
        self.assertEqual(len(photos), 1)
        self.assertRegex(photos[0].name, r"^2026-12-12-[0-9a-f]{6}\.jpg$")
        self.assertTrue(photos[0].with_suffix(".md").read_text().startswith("# Whiteboard, 12 Dec"))
        # the tablet: one group, the cleaned photo on top, shown once
        shown = self.store.shown()
        self.assertEqual(len(shown), 4)  # diagram, failed crop, text, photo
        self.assertEqual(shown[0]["type"], "image")
        self.assertEqual(shown[0]["caption"], "Fifi plan")
        self.assertEqual(shown[1]["type"], "text")
        self.assertIn("couldn't turn this into a diagram", shown[2]["caption"])
        self.assertEqual(len({i["group"] for i in shown}), 1)
        # "copy that", and the one line
        self.assertEqual(self.copyable.recent()[1], "whiteboard")
        self.assertIn("```mermaid", self.copyable.recent()[0])
        (source, turn), = self.queued
        self.assertEqual(source, "whiteboard")
        for words in ("two to-dos", "one diagram drawn", "filed under Fifi", "on the tablet",
                      "one part unreadable", "wrist servo MG996R"):
            self.assertIn(words, turn)
        self.assertFalse(wb.busy())

    def test_one_job_at_a_time(self):
        held = []
        wb = self.make(run=lambda fn, *a: held.append((fn, a)))
        self.assertTrue(json.loads(wb.start())["started"])
        busy = json.loads(wb.start())
        self.assertTrue(busy["busy"])
        self.assertIn("still reading", busy["note"].lower())
        self.assertEqual(len(held), 1)
        fn, a = held[0]
        fn(*a)
        self.assertFalse(wb.busy())
        self.assertTrue(json.loads(wb.start())["started"])

    def test_start_with_a_phone_photo(self):
        wb = self.make(camera=FakeCamera(raise_on_grab=True))   # the camera is never used
        said = []
        self.assertTrue(wb.start_with(scene(), "fifi", said.append))
        self.assertEqual(self.queued, [])                        # not a self-started turn
        self.assertIn("filed under Fifi", said[0])
        self.assertEqual(self.timers.pending, [])                # no "camera's still on the board"
        self.assertEqual(len(self.cards), 1)
        self.assertEqual(len(self.desk.notes), 1)
        self.assertEqual(self.copyable.recent()[1], "whiteboard")
        self.assertTrue(self.store.shown())
        self.assertFalse(wb.busy())

    def test_start_from_a_phone_turn_reads_the_camera_and_answers_the_phone(self):
        # the whiteboard tool inside a phone turn: the camera's capture, its line to `done`
        wb = self.make()
        said = []
        self.assertTrue(json.loads(wb.start("fifi", done=said.append))["started"])
        self.assertEqual(self.queued, [])                        # never said aloud on the laptop
        (line,) = said
        self.assertIn("filed under Fifi", line)
        self.assertEqual(len(self.desk.notes), 1)
        self.assertEqual(len(self.timers.pending), 1)  # the camera is on the board: the reminder
        self.assertFalse(wb.busy())

    def test_start_from_a_phone_turn_while_busy(self):
        held, said = [], []
        wb = self.make(run=lambda fn, *a: held.append((fn, a)))
        self.assertTrue(json.loads(wb.start())["started"])
        self.assertTrue(json.loads(wb.start(None, done=said.append))["busy"])
        self.assertEqual(len(held), 1)
        fn, a = held[0]
        fn(*a)
        self.assertEqual(said, [])
        self.assertEqual([s for s, _ in self.queued], ["whiteboard"])  # the laptop's own job

    def test_a_laptop_start_still_queues_the_whiteboard_turn(self):
        wb = self.make()
        wb.start(None)
        wb.start()
        self.assertEqual([s for s, _ in self.queued], ["whiteboard", "whiteboard"])

    def test_start_with_while_busy(self):
        held = []
        wb = self.make(run=lambda fn, *a: held.append((fn, a)))
        said = []
        self.assertTrue(wb.start_with(scene(), None, said.append))
        self.assertFalse(wb.start_with(scene(), None, said.append))
        self.assertEqual(len(held), 1)
        self.assertEqual(said, [])
        fn, a = held[0]
        fn(*a)
        self.assertEqual(len(said), 1)

    def test_start_with_not_a_board(self):
        said = []
        self.make().start_with(clutter(), None, said.append)
        self.assertIn(NOT_A_BOARD, said[0])
        self.assertEqual(self.queued, [])

    def test_general_when_no_project(self):
        self.desk.note = {"kind": "note", "project": None, "title": "General", "body_lines": 3}
        self.make().start(None)
        self.assertIsNone(self.desk.notes[0][2])
        self.assertIn("filed under General", self.queued[0][1])

    def test_not_a_board(self):
        self.make(camera=FakeCamera(frames=[clutter()])).start()
        self.assertIn(NOT_A_BOARD, self.queued[0][1])
        self.assertEqual(self.desk.notes, [])
        no = dict(READING, is_whiteboard=False)
        self.queued.clear()
        llm = FakeLLM(no)
        self.make(llm=llm).start()
        self.assertIn(NOT_A_BOARD, self.queued[0][1])
        self.assertEqual([k for k, _ in llm.asked], ["read", "locate"])
        self.assertEqual(self.desk.notes, [])

    # -- finding the board (T1: a board on a light wall) ----------------------------------
    def test_a_board_on_a_light_wall_is_read_from_its_frame(self):
        llm = FakeLLM()
        cap = self.make(llm=llm).process([light_wall()])
        self.assertEqual(cap.found.how, "edges")
        self.assertEqual([k for k, _ in llm.asked], ["read"])  # no "where is it?" call
        self.assertEqual(llm.asked[0][1], cap.found.size)       # the straightened board alone
        self.assertEqual(cap.straight.shape[1::-1], cap.found.size)

    def test_no_board_found_locally_asks_the_model_where_it_is(self):
        llm = FakeLLM(where=where(250, 200, 750, 800))
        self.make(camera=FakeCamera(frames=[clutter()]), llm=llm).start("fifi")
        self.assertEqual([k for k, _ in llm.asked], ["locate", "read"])
        self.assertEqual(llm.asked[0][1][0], job_mod.LOCATE_WIDTH if clutter().shape[1] >
                         job_mod.LOCATE_WIDTH else clutter().shape[1])  # the whole frame
        h, w = clutter().shape[:2]
        read_w, read_h = llm.asked[1][1]                        # the padded box, cut out
        self.assertAlmostEqual(read_w, 0.5 * w * (1 + 2 * job_mod.board.BOX_PAD), delta=2)
        self.assertAlmostEqual(read_h, 0.6 * h * (1 + 2 * job_mod.board.BOX_PAD), delta=2)
        self.assertEqual(len(self.desk.notes), 1)
        self.assertIn("filed under Fifi", self.queued[0][1])

    def test_in_the_models_box_the_board_is_straightened(self):
        llm = FakeLLM(where=where(400 / 0.96, 80 / 0.54, 690 / 0.96, 318 / 0.54))
        cap = self.make(llm=llm).process([light_wall()], crop_from_model=True)
        self.assertEqual([k for k, _ in llm.asked], ["locate", "read"])
        self.assertEqual(cap.found.how, "model")
        self.assertIsNotNone(cap.found.quad)
        for want in LIGHT_CORNERS:
            self.assertLess(np.min(np.linalg.norm(cap.found.quad - want, axis=1)), 20)

    def test_only_the_model_saying_no_board_is_not_a_board(self):
        llm = FakeLLM(where=NO_BOARD)
        self.make(camera=FakeCamera(frames=[clutter()]), llm=llm).start()
        self.assertEqual([k for k, _ in llm.asked], ["locate"])
        self.assertIn(NOT_A_BOARD, self.queued[0][1])

    def test_the_locate_call_failing_reads_the_whole_frame(self):
        llm = FakeLLM(where_error=LLMError("timed out"))
        cap = self.make(llm=llm).process([clutter()])
        self.assertEqual([k for k, _ in llm.asked], ["locate", "read"])
        self.assertEqual(cap.found.how, "whole frame")
        self.assertEqual(llm.asked[1][1], clutter().shape[1::-1])

    def test_a_local_find_the_read_calls_no_board_asks_the_model(self):
        """A window or a sheet of paper found locally: the read says no, so ask where it is."""
        llm = FakeLLM(answers=[dict(READING, is_whiteboard=False), READING],
                      where=where(250, 200, 750, 800))
        cap = self.make(llm=llm).process([scene()])
        self.assertEqual([k for k, _ in llm.asked], ["read", "locate", "read"])
        self.assertEqual(cap.found.how, "model")
        self.assertTrue(cap.reading["is_whiteboard"])

    def test_timings_name_each_step(self):
        cap = self.make(llm=FakeLLM(where=where(250, 200, 750, 800))).process([clutter()])
        self.assertTrue({"find", "locate", "image", "read", "diagrams"} <= set(cap.timings))

    def test_a_capture_error_is_said(self):
        self.make(camera=FakeCamera(error="Dummy's camera only gives me a small preview")).start()
        self.assertIn("small preview", self.queued[0][1])

    def test_the_model_failing_keeps_the_photo(self):
        self.make(llm=FakeLLM(error=LLMError("timed out"))).start()
        self.assertIn("couldn't read the board", self.queued[0][1])
        self.assertEqual(len(list((self.root / "wb").glob("*.jpg"))), 1)
        self.assertEqual(self.desk.notes, [])

    def test_a_bug_still_ends_in_a_line(self):
        class Broken(FakeCamera):
            def grab(self):
                raise RuntimeError("boom")
        wb = self.make(camera=Broken())
        wb.start()
        self.assertIn("went wrong", self.queued[0][1])
        self.assertFalse(wb.busy())

    def test_an_old_mac_keeps_only_the_line(self):
        self.desk.note = {"kind": "note", "project": "fifi", "title": "Fifi", "commit": "c1"}
        self.make().start("fifi")
        self.assertIn("the Mac's desk needs updating", self.queued[0][1])
        self.assertIn(".md", self.queued[0][1])

    def test_desk_unreachable_or_off(self):
        self.desk.note = {"error": "the desk is unreachable right now"}
        self.make().start("fifi")
        self.assertIn("not filed on the desk (the desk is unreachable", self.queued[0][1])
        self.assertIn("on the tablet", self.queued[0][1])
        self.queued.clear()
        self.make(desk=None, tablet=False).start()
        self.assertIn("not filed on the desk (the desk is off)", self.queued[0][1])
        self.assertIn("not on the tablet (it's off)", self.queued[0][1])

    def test_the_tablet_failing_isnt_called_off(self):
        class Broken:
            def add_image(self, *a, **k):
                raise OSError("disk full")
        wb = self.make()
        wb.tablet = SimpleNamespace(store=Broken())
        wb.start("fifi")
        turn = self.queued[0][1]
        self.assertIn("not on the tablet (couldn't show it)", turn)
        self.assertNotIn("it's off", turn)
        self.assertIn("filed under Fifi", turn)

    # -- a diagram it can't read (T1: "???" labels) -------------------------------------------
    def test_a_diagram_of_question_marks_shows_its_photo_instead(self):
        diagrams = FakeDiagrams()
        unread = {"caption": "architecture", "box": [500, 500, 900, 900],
                  "mermaid": 'flowchart TD\nA["???"] --> B["[?]"]\nB --> C[""]'}
        reading = dict(READING, diagrams=[READING["diagrams"][0], unread])
        self.make(llm=FakeLLM(reading), diagrams=diagrams).start("fifi")
        self.assertEqual(len(diagrams.deadlines), 1)  # not drawn, no fix asked for
        body = self.desk.notes[0][1]
        self.assertIn("### architecture\n\n(couldn't read this diagram; it's in the photo)", body)
        self.assertNotIn("???", body)
        self.assertNotIn("???", self.copyable.recent()[0])
        captions = [i["caption"] for i in self.store.shown()]
        self.assertIn("architecture: couldn't read this diagram", captions)
        turn = self.queued[0][1]
        self.assertIn("one diagram drawn", turn)
        self.assertIn("one diagram it couldn't read (the photo of it is shown instead)", turn)
        self.assertNotIn("couldn't turn into a diagram", turn)

    # -- a board it can't read (T1) -----------------------------------------------------------
    def test_a_mostly_unreadable_board_isnt_filed_but_is_shown(self):
        diagrams = FakeDiagrams()
        reading = dict(T1_READING, diagrams=T1_READING["diagrams"] + READING["diagrams"][:1])
        wb = self.make(llm=FakeLLM(reading), diagrams=diagrams)
        cap = wb.process([scene()])
        self.assertTrue(cap.unreadable_board)
        self.assertEqual(diagrams.deadlines, [])  # nothing drawn: none of it is used
        width = cap.found.size[0]
        self.assertLess(width, job_mod.SMALL_BOARD_PX)
        self.queued.clear()
        wb.start("fifi")
        self.assertEqual(self.desk.notes, [])
        self.assertEqual(self.desk.tasks, [])
        self.assertIsNone(self.copyable.recent())
        shown = self.store.shown()
        self.assertEqual([i["type"] for i in shown], ["image"])  # the photo, so he can see it
        self.assertIn("couldn't read most of it", shown[0]["caption"])
        self.assertEqual(len(list((self.root / "wb").glob("*[0-9a-f].jpg"))), 1)
        (source, turn), = self.queued
        for words in ("could see the board but couldn't read most of it", f"{width} px wide",
                      "too far", "closer", "not filed", "on the tablet"):
            self.assertIn(words, turn)
        self.assertNotIn("[?]", turn)
        self.assertEqual(len(self.timers.pending), 1)  # still reminds him about the camera

    # -- the card for the overlay ------------------------------------------------------------
    def test_a_good_board_sends_one_card(self):
        self.make().start("fifi")
        (card,) = self.cards
        self.assertEqual(card["title"], "Fifi plan")
        self.assertEqual(card["todos"], 2)
        self.assertEqual(card["diagrams"], 2)
        self.assertEqual(card["project"], "Fifi")      # FakeDesk's title for "fifi"
        self.assertTrue(card["filed"])
        self.assertFalse(card["unreadable_board"])
        self.assertEqual(card["at"], "12 Dec 09:05")
        self.assertTrue(card["photo"].endswith("-clean.jpg"))
        self.assertTrue(Path(card["photo"]).is_absolute())
        self.assertTrue(Path(card["photo"]).exists())
        self.assertTrue(Path(card["md"]).read_text().startswith("# Whiteboard, 12 Dec"))

    def test_unreadable_card(self):
        reading = dict(T1_READING, diagrams=T1_READING["diagrams"] + READING["diagrams"][:1])
        self.make(llm=FakeLLM(reading)).start("fifi")
        (card,) = self.cards
        self.assertTrue(card["unreadable_board"])
        self.assertIsNone(card["md"])
        self.assertFalse(card["filed"])
        self.assertIsNone(card["project"])
        self.assertTrue(Path(card["photo"]).exists())

    def test_card_when_not_filed(self):
        self.make(desk=None).start("fifi")
        (card,) = self.cards
        self.assertFalse(card["filed"])
        self.assertIsNone(card["project"])

    def test_no_card_for_not_a_board_or_a_capture_error(self):
        self.make(camera=FakeCamera(frames=[clutter()])).start()
        self.make(llm=FakeLLM(dict(READING, is_whiteboard=False))).start()
        self.make(camera=FakeCamera(error="no camera")).start()
        self.make(llm=FakeLLM(error=LLMError("timed out"))).start()
        self.assertEqual(len(self.queued), 4)
        self.assertEqual(self.cards, [])

    def test_a_failing_card_callback_doesnt_stop_the_line(self):
        self.make(card=lambda c: 1 / 0).start("fifi")
        self.assertEqual(len(self.queued), 1)
        self.assertIn("[whiteboard] card failed", self.out.getvalue())

    def test_a_large_unreadable_board_gives_another_reason(self):
        import cv2
        big = cv2.resize(scene(), (1920, 1080))
        wb = self.make(camera=FakeCamera(frames=[big]), llm=FakeLLM(T1_READING), tablet=False)
        wb.start()
        turn = self.queued[0][1]
        self.assertIn("couldn't read most of it", turn)
        self.assertNotIn("closer", turn)
        self.assertIn("glare", turn)
        self.assertIn("not on the tablet (it's off)", turn)
        self.assertEqual(self.desk.notes, [])

    def test_a_read_cut_off_on_a_small_board_is_an_unreadable_board(self):
        """T1, one live run: on a board 503 px wide the read ran on (lines of "[?] [?] [?]")
        past its token limit."""
        from taste.llm import LLMCutOff
        llm = FakeLLM(error=LLMCutOff("ValueError: the reply was cut off at max_tokens"))
        cap = self.make(llm=llm).process([scene()])
        self.assertTrue(cap.unreadable_board)
        self.make(llm=llm).start("fifi")
        self.assertIn("couldn't read most of it", self.queued[0][1])
        self.assertEqual(self.desk.notes, [])
        # on a large board it may be a long one: the read failed, as before
        import cv2
        self.queued.clear()
        self.make(camera=FakeCamera(frames=[cv2.resize(scene(), (1920, 1080))]), llm=llm).start()
        self.assertIn("couldn't read the board (ValueError: the reply was cut off", self.queued[0][1])

    def test_a_readable_board_is_filed_as_before(self):
        cap = self.make().process([scene()])
        self.assertFalse(cap.unreadable_board)

    # -- what the line says about the tasks ---------------------------------------------------
    def test_every_task_failing_says_the_to_dos_are_in_the_note_only(self):
        self.desk.task_error = True
        self.make().start("fifi")
        turn = self.queued[0][1]
        self.assertEqual(len(self.desk.tasks), 2)
        self.assertIn("filed under Fifi as a note", turn)
        self.assertNotIn("as tasks", turn)
        self.assertIn("the to-dos are in the note only", turn)

    def test_some_tasks_failing_says_how_many_filed(self):
        self.desk.task_error = lambda text: text == "fix wrist"
        self.make().start("fifi")
        turn = self.queued[0][1]
        self.assertIn("with one of two to-dos as tasks (the rest didn't file", turn)
        self.assertNotIn("with the to-dos as tasks", turn)

    def test_more_to_dos_than_tasks_says_how_many_filed(self):
        lines = ["Big list"] + [f"- [ ] item {i}" for i in range(job_mod.MAX_TASKS + 5)]
        self.make(llm=FakeLLM(dict(READING, lines=lines, diagrams=[]))).start("fifi")
        turn = self.queued[0][1]
        self.assertEqual(len(self.desk.tasks), job_mod.MAX_TASKS)
        self.assertIn(f"with {job_mod.MAX_TASKS} of {job_mod.MAX_TASKS + 5} to-dos as tasks", turn)

    def test_all_tasks_filed_says_so(self):
        self.make().start("fifi")
        self.assertIn("filed under Fifi as a note with the to-dos as tasks", self.queued[0][1])

    # -- diagrams: one time budget per capture, mmdc missing --------------------------------
    def test_the_diagrams_share_one_time_budget(self):
        diagrams = FakeDiagrams()
        self.make(diagrams=diagrams).start()
        self.assertEqual(diagrams.deadlines, [100.0 + SHOW_BUDGET_S] * 2)

    def test_out_of_time_the_rest_show_as_photos_without_a_fix(self):
        now, fixes = [0.0], []

        def render(src):
            now[0] += SHOW_BUDGET_S + 1  # the first diagram eats the whole budget
            return png()
        reading = dict(READING, diagrams=[dict(READING["diagrams"][0]),
                                          dict(READING["diagrams"][0], caption="second")])
        self.make(llm=FakeLLM(reading), diagrams=Diagrams(
            fix=lambda src, err: fixes.append(src) or src, render=render,
            clock=lambda: now[0])).start()
        self.assertEqual(fixes, [])
        captions = [i["caption"] for i in self.store.shown()]
        self.assertIn("second: couldn't turn this into a diagram", captions)
        self.assertIn("one diagram drawn", self.queued[0][1])
        self.assertIn("one diagram it couldn't turn into a diagram", self.queued[0][1])

    def test_mmdc_unavailable_asks_no_fix_and_shows_the_crop(self):
        fixes = []

        def render(src):
            raise MermaidUnavailable("the Mermaid renderer isn't installed")
        self.make(diagrams=Diagrams(fix=lambda src, err: fixes.append(src) or src,
                                    render=render)).start("fifi")
        self.assertEqual(fixes, [])
        shown = self.store.shown()
        self.assertEqual(sum("couldn't turn this into a diagram" in i["caption"] for i in shown), 2)
        self.assertIn("two diagrams it couldn't turn into a diagram", self.queued[0][1])
        self.assertEqual(self.desk.notes[0][1].count("couldn't turn this into a diagram"), 2)

    # -- the reminder ------------------------------------------------------------------------
    def test_still_on_the_board_after_15_minutes(self):
        wb = self.make(camera=FakeCamera(preview=[scene()]))
        wb.start()
        self.queued.clear()
        t = self.timers.pending[0]
        self.assertEqual(t.delay, 15 * 60)
        self.now[0] = 15 * 60
        self.timers.fire()
        self.assertEqual(self.queued, [("whiteboard", REMINDER_TURN)])
        self.assertEqual(self.timers.pending, [])  # once

    def test_a_board_only_the_model_found_still_gets_the_reminder(self):
        """The view decides: the local finders needn't see the board in the preview."""
        wb = self.make(camera=FakeCamera(frames=[clutter()], preview=[clutter()]),
                       llm=FakeLLM(where=where(250, 200, 750, 800)))
        wb.start()
        self.queued.clear()
        self.timers.fire()
        self.assertEqual(self.queued, [("whiteboard", REMINDER_TURN)])

    def test_turned_back_says_nothing(self):
        wb = self.make(camera=FakeCamera(preview=[light_wall()]))
        wb.start()
        self.queued.clear()
        self.timers.fire()
        self.assertEqual(self.queued, [])
        self.assertEqual(self.timers.pending, [])

    def test_waits_while_away_or_focused_then_says_it(self):
        wb = self.make(camera=FakeCamera(preview=[scene(), scene(), scene()]))
        wb.start()
        self.queued.clear()
        self.present = False
        self.timers.fire()
        self.mode, self.present = "focus", True
        self.timers.fire()
        self.assertEqual(self.queued, [])
        self.assertEqual(self.timers.pending[0].delay, 60.0)
        self.mode = "banter"
        self.timers.fire()
        self.assertEqual(self.queued, [("whiteboard", REMINDER_TURN)])

    def test_no_frame_keeps_looking_then_gives_up(self):
        wb = self.make(camera=FakeCamera(preview=[]))
        wb.start()
        self.queued.clear()
        self.timers.fire()
        self.assertEqual(len(self.timers.pending), 1)
        self.now[0] = 3 * 3600
        self.timers.fire()
        self.assertEqual(self.timers.pending, [])
        self.assertEqual(self.queued, [])

    def test_a_new_capture_replaces_the_watch_and_stop_cancels(self):
        wb = self.make(camera=FakeCamera(preview=[scene()]))
        wb.start()
        first = self.timers.pending[0]
        wb.start()
        self.assertTrue(first.cancelled)
        wb.stop()
        self.assertTrue(self.timers.pending[-1].cancelled)


class BuildTests(unittest.TestCase):
    def test_the_off_switch(self):
        capture_stdout(self)
        self.assertIsNone(whiteboard.build(env={"APPY_WHITEBOARD": "0"}, camera=None, llm=None,
                                           diagrams=None))
        wb = whiteboard.build(env={}, store_dir=Path("/tmp/x"), camera=None, llm=None, diagrams=None)
        self.assertIsInstance(wb, job_mod.Whiteboard)


if __name__ == "__main__":
    unittest.main()
