"""What one Appy tells the other when the lab board switches between them (handover.py)."""
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path

from alarms import Alarms
from handover import ASK_WAIT_S, BYTES_MAX, GREETING_WAIT_S, Handover, hold_self_started
from printer import Told


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        self.t += 1
        return self.t


def make(**kw):
    kw.setdefault("mode", lambda: "banter")
    kw.setdefault("effort", lambda: "none")
    return Handover(clock=Clock(), **kw)


def says(h, you=None, appy=None):
    if you:
        h.on_ui({"type": "transcript", "text": you, "is_final": True})
    if appy:
        h.on_ui({"type": "response", "text": appy, "expression": "happy"})


class ExportTests(unittest.TestCase):
    def test_what_was_said_becomes_entries(self):
        h = make()
        h.on_ui({"type": "transcript", "text": "turn on", "is_final": False})
        says(h, "turn on the lamp", "Done.")
        doc = h.export()
        self.assertEqual([(e["who"], e["text"]) for e in doc["chat"]],
                         [("you", "turn on the lamp"), ("appy", "Done.")])
        self.assertEqual(len({e["id"] for e in doc["chat"]}), 2)
        self.assertEqual((doc["format"], doc["ready"], doc["bye"]), (1, False, False))

    def test_what_he_was_cut_off_in(self):
        h = make()
        says(h, "weather?", "It is sunny and dry.")
        h.on_ui({"type": "response_cut", "text": "It is", "bubbles": 1})
        self.assertEqual([e["text"] for e in h.export()["chat"]], ["weather?", "It is"])
        h.on_ui({"type": "response_cut", "text": "", "bubbles": 1})
        self.assertEqual([e["text"] for e in h.export()["chat"]], ["weather?"])

    def test_long_non_ascii_chat_fits_and_keeps_the_newest(self):
        h = make()
        for i in range(45):
            says(h, appy=f"{i} " + "ă" * 1200)
        doc = h.export()
        self.assertLessEqual(len(json.dumps(doc)), BYTES_MAX)
        self.assertTrue(doc["chat"][-1]["text"].startswith("44 "))
        self.assertLessEqual(len(doc["chat"][-1]["text"]), 1000)

    def test_rev_moves_and_wakes_a_waiter(self):
        h = make()
        for change in (lambda: says(h, "hi"), h.set_ready, h.touch, h.bye,
                       lambda: h.on_ui({"type": "status", "state": "thinking"})):
            since, got = h.export()["rev"], []
            t = threading.Thread(target=lambda: got.append(h.wait(since, 5)))
            t.start()
            time.sleep(0.02)
            began = time.monotonic()
            change()
            t.join(2)
            self.assertLess(time.monotonic() - began, 1)
            self.assertGreater(got[0]["rev"], since)
        self.assertTrue(h.export()["bye"] and h.export()["ready"])
        self.assertEqual(h.export()["state"], "thinking")


class ReceiveTests(unittest.TestCase):
    def setUp(self):
        self.models, self.chats, self.settings = [], [], []
        self.a = make()
        self.b = make(on_exchange=self.models.append, on_chat=self.chats.append,
                      on_settings=lambda m, e: self.settings.append((m, e)))

    def test_twice_changes_nothing(self):
        says(self.a, "hi", "Hello.")
        self.assertEqual(self.b.receive(self.a.export()), 2)
        self.assertEqual(self.b.receive(self.a.export()), 0)
        self.assertEqual(len(self.models), 1)
        self.assertEqual(len(self.chats), 1)
        self.assertEqual(self.b.export()["chat"], self.a.export()["chat"])
        self.assertEqual(self.a.receive(self.b.export()), 0)  # its own words coming back

    def test_a_question_waits_for_its_answer(self):
        says(self.a, "hi", "Hello.")
        says(self.a, "and the printer?")
        self.b.receive(self.a.export())
        self.assertEqual([e["text"] for e in self.models[0]], ["hi", "Hello."])
        self.assertEqual(len(self.chats[0]), 3)
        says(self.a, appy="Idle.")
        self.b.receive(self.a.export())
        self.assertEqual([e["text"] for e in self.models[1]], ["and the printer?", "Idle."])
        self.assertEqual([e["text"] for e in self.chats[1]], ["Idle."])

    def test_unknown_fields_are_ignored_and_bad_documents_refused(self):
        says(self.a, "hi", "Hello.")
        doc = self.a.export()
        self.assertEqual(self.b.receive({**doc, "later": 1}), 2)
        for bad in ({**doc, "format": 2}, [], {**doc, "chat": [{"id": "x", "at": 1, "who": "you"}]},
                    {**doc, "chat": "no"}, {**doc, "told": []},
                    {**doc, "chat": [{"id": "x", "at": float("nan"), "who": "you", "text": "a"}]}):
            with self.assertRaises(ValueError):
                self.b.receive(bad)

    def test_a_time_or_text_that_would_break_him_later_never_gets_in(self):
        def doc(at=1000.0, text="hi"):
            return {**self.a.export(), "chat": [{"id": "x1", "at": at, "who": "appy", "text": text}]}
        for at in (1.7665e12, 1e300, -1, float("inf"), True):  # milliseconds, nonsense
            with self.assertRaises(ValueError):
                self.b.receive(doc(at=at))
        self.assertEqual((self.models, self.chats, self.b.first.is_set()), ([], [], False))
        self.assertEqual(self.b.receive(doc(text="ok \ud83d")), 1)  # refused ones weren't "seen"
        self.models[0][0]["text"].encode("utf-8")  # half an emoji would fail every later request

    def test_rev_never_runs_ahead_of_what_was_told(self):
        class Slow:
            def export(self):
                a.touch()  # something is told while the document is being put together
                return {}
        a = make(told=Slow())
        self.assertLess(a.export()["rev"], a.rev)

    def test_settings_come_from_the_first_only(self):
        doc = self.a.export()
        self.b.receive({**doc, "mode": "focus"})
        self.b.receive({**doc, "mode": "banter"})
        self.assertEqual(self.settings, [("focus", "none")])
        self.assertTrue(self.b.first.is_set())

    def test_settings_are_left_alone_once_he_has_spoken(self):
        says(self.b, "hello")
        self.b.receive({**self.a.export(), "mode": "focus"})
        self.assertEqual(self.settings, [])

    def test_always_adopts(self):
        b = make(on_settings=lambda m, e: self.settings.append(m), adopt="always")
        says(b, "hello")
        for mode in ("focus", "banter"):
            b.receive({**self.a.export(), "mode": mode})
        self.assertEqual(self.settings, ["focus", "banter"])

    def test_told_by_either_is_told(self):
        with tempfile.TemporaryDirectory() as d:
            here, there = Told(Path(d) / "a.json"), Told(Path(d) / "b.json")
            here.add("j1", "started")
            there.add("j1", "finished")
            news = []
            b = make(told=here, on_told=lambda job, kind: news.append((job, kind)))
            b.receive(make(told=there).export())
            b.receive(make(told=there).export())
            self.assertEqual(news, [("j1", "finished")])
            self.assertEqual(Told(Path(d) / "a.json").export(), {"j1": ["started", "finished"]})

    def test_the_later_reminder_time_wins(self):
        with tempfile.TemporaryDirectory() as d:
            def alarms(name, fired):
                (Path(d) / name).write_text(json.dumps(fired))
                return Alarms(lambda: None, lambda: True, lambda: "banter", lambda t: None,
                              store=Path(d) / name, clock=datetime.now)
            a = alarms("a", {"t-1": "2026-12-22 10:00", "t-2": "2026-12-22 09:00"})
            b = alarms("b", {"t-1": "2026-12-22 09:00", "t-2": "2026-12-22 11:00"})
            make(alarms=b).receive(make(alarms=a).export())
            want = {"t-1": "2026-12-22 10:00", "t-2": "2026-12-22 11:00"}
            self.assertEqual(b.export(), want)
            self.assertEqual(json.loads((Path(d) / "b").read_text()), want)


class HoldTests(unittest.TestCase):
    def test_the_greeting_waits_for_the_first_handover(self):
        self.assertEqual(GREETING_WAIT_S, 3.0)
        self.assertTrue(hold_self_started(received=False, asked=True, waited_s=2.9))
        self.assertFalse(hold_self_started(received=False, asked=True, waited_s=3.0))
        self.assertFalse(hold_self_started(received=True, asked=True, waited_s=0))
        # no board that hands over (none asked for the document): never late
        self.assertFalse(hold_self_started(received=False, asked=False, waited_s=0))
        # one did last time: a moment for it to ask again (hub-server looks every second)
        self.assertEqual(ASK_WAIT_S, 1.5)
        self.assertTrue(hold_self_started(received=False, asked=False, waited_s=1.4, before=True))
        self.assertFalse(hold_self_started(received=False, asked=False, waited_s=1.5, before=True))

    def test_whether_a_board_asked_last_time_is_remembered(self):
        with tempfile.TemporaryDirectory() as d:
            mark = Path(d) / "sub" / "board-asked"
            h = make(mark=mark)
            h.export()
            self.assertEqual((h.asked, h.asked_before), (False, False))
            h.wait(-1, 0)
            self.assertTrue(h.asked)
            h = make(mark=mark)
            self.assertEqual((h.asked, h.asked_before), (False, True))
            h.bye()  # a whole run without the board: forgotten, so no later greeting waits
            self.assertFalse(make(mark=mark).asked_before)


class WiringTests(unittest.TestCase):
    """main.py's side, read from its source: main() can't run in a test (it boots the voice)."""

    def test_said_goodbye_before_anything_slow_and_ready_after_the_alarms(self):
        source = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
        self.assertLess(source.index("handover.bye()"), source.index("background.stop()  # before"))
        self.assertLess(source.index("alarms.start()"), source.index("handover.set_ready()"))
        self.assertLess(source.index("handover.set_ready()"), source.index("source, user_input, *heard_meta = turn_queue.get()"))
