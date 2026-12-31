import io
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import numpy as np

import presence
import tools
from compaction import render
from presence import config
from streaming import ExpressionTagParser


class StampTests(unittest.TestCase):
    def tearDown(self):
        tools.reset_mode()

    def test_turn_stamp_carries_the_place(self):
        tools.set_mode("banter")
        self.assertEqual(tools.turn_stamp("10:32 PM", place="at the workbench since 10:20"),
                         "[10:32 PM · BANTER · at the workbench since 10:20]")
        self.assertEqual(tools.turn_stamp("10:32 PM", "Thu 3 Dec 2026", "by the printer/whiteboard since 09:05"),
                         "[10:32 PM · Thu 3 Dec 2026 · BANTER · by the printer/whiteboard since 09:05]")

    def test_turn_stamp_without_a_place_is_unchanged(self):
        tools.set_mode("focus")
        self.assertEqual(tools.turn_stamp("10:32 PM", place=""), "[10:32 PM · FOCUS]")

    def test_a_stamp_with_a_place_is_still_stripped_and_dropped(self):
        stamp = tools.turn_stamp("10:32 PM", "Thu 3 Dec 2026", "at the coding desk since 10:20")
        self.assertEqual(render([{"role": "user", "content": f"{stamp} hi"}]), "User: hi")
        p = ExpressionTagParser()
        out = p.feed(f"{stamp} [happy] Morning, sir.") + p.flush()
        self.assertEqual(out.strip(), "Morning, sir.")


class TakeBreakToolTests(unittest.TestCase):
    class FakeHub:
        def __init__(self):
            self.breaks = []

        def take_break(self, on):
            self.breaks.append(on)

    def tearDown(self):
        tools.set_presence(None)

    def test_take_break_reaches_presence(self):
        import json
        hub = self.FakeHub()
        tools.set_presence(hub)
        self.assertIs(json.loads(tools.run_tool("take_break", '{"on": true}'))["break"], True)
        self.assertIs(json.loads(tools.run_tool("take_break", '{"on": false}'))["break"], False)
        self.assertEqual(hub.breaks, [True, False])

    def test_take_break_without_presence(self):
        import json
        tools.set_presence(None)
        self.assertIn("error", json.loads(tools.run_tool("take_break", '{"on": true}')))

    def test_saying_so_forces_the_call(self):
        # live test 2026-12-04: Gemma answered "i'm takin a break." without the tool (0/4 in a replay)
        tools.set_presence(self.FakeHub())
        for said, on in (("i'm takin a break.", True), ("I'm taking a break", True),
                         ("ok gonna take a quick break", True), ("I'm going to lie down for a bit", True),
                         ("i'm back", False), ("Okay, I'm back.", False)):
            call = tools.forced_call(said, frozenset())
            self.assertEqual((call.name, call.fallback_args), ("take_break", {"on": on}), said)
        for said in ("don't take a break", "what's a good break?", "back to the code"):
            call = tools.forced_call(said, frozenset())
            self.assertFalse(call is not None and call.name == "take_break", said)

    def test_no_forced_break_without_presence(self):
        tools.set_presence(None)
        call = tools.forced_call("i'm taking a break", frozenset())
        self.assertFalse(call is not None and call.name == "take_break")

    def test_take_break_schema(self):
        schema = next(t["function"] for t in tools.PRESENCE_TOOL_SCHEMAS
                      if t["function"]["name"] == "take_break")
        self.assertNotIn("take_break", [t["function"]["name"] for t in tools.TOOL_SCHEMAS])
        self.assertIn("break", schema["description"])
        self.assertIn("back", schema["description"])
        self.assertEqual(schema["parameters"]["properties"]["on"]["type"], "boolean")


class BuildTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data = Path(self._tmp.name)
        self.queued = []

    def tearDown(self):
        self._tmp.cleanup()

    def build(self, env, **kw):
        with redirect_stdout(io.StringIO()) as out:
            hub = presence.build(lambda s, t: self.queued.append((s, t)), lambda: "banter",
                                 env=env, data=self.data,
                                 models_dir=self.data / "models", **kw)
        return hub, out.getvalue()

    def test_build_without_setup_has_no_cameras(self):
        hub, said = self.build({})
        self.assertIsNone(hub.place_line())
        self.assertTrue(hub.is_present())
        self.assertIn("--setup-presence", said)

    def test_build_with_presence_off_builds_no_cameras(self):
        config.save_door((0.8, 0, 1, 1), self.data / "presence.json")
        config.save_face(np.ones((3, 128), np.float32), self.data / "face.npy")
        hub, said = self.build({"APPY_PRESENCE": "0"})
        self.assertTrue(hub.is_present())
        self.assertIn("APPY_PRESENCE=0", said)

    def test_build_without_models_says_so(self):
        config.save_door((0.8, 0, 1, 1), self.data / "presence.json")
        config.save_face(np.ones((3, 128), np.float32), self.data / "face.npy")
        hub, said = self.build({})
        self.assertIsNone(hub.place_line())
        self.assertIn("models", said)

    def test_a_broken_model_never_crashes_appy(self):
        from tests.test_presence_cameras import fake_sysfs
        config.save_door((0.8, 0, 1, 1), self.data / "presence.json")
        config.save_face(np.ones((3, 128), np.float32), self.data / "face.npy")
        (self.data / "models").mkdir()
        for name in presence.FILES.values():
            (self.data / "models" / name).write_bytes(b"not a model")
        sysfs = fake_sysfs(self.data / "sys", [(0, "Integrated Camera: Integrated C", 0, "1-6", "fixed")])
        hub, said = self.build({}, sysfs=sysfs)
        self.assertTrue(hub.is_present())
        self.assertIsNone(hub.place_line())
        self.assertIn("cameras off", said)
        hub.stop()

    def test_the_hub_can_always_be_stopped(self):
        hub, _ = self.build({})
        hub.stop()


class RemarksWiringTests(unittest.TestCase):
    def setUp(self):
        self.queued = []
        self.arrived = []

    def remarks(self, env=None, state=None):
        return presence.remarks_for(lambda s, t: self.queued.append((s, t)), lambda: "banter",
                                    state, env or {})

    def wait_for_queue(self):
        import time
        deadline = time.monotonic() + 2
        while not self.queued and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_a_due_remark_is_queued_with_the_state(self):
        r = self.remarks(state=lambda place: {"lamp": lambda: False})
        r.offers._rng = type("Yes", (), {"random": lambda self: 0.0})()  # it offers the lamp
        with redirect_stdout(io.StringIO()):
            r._on_due("remark", "corner", 0)
            self.wait_for_queue()
        self.assertEqual(len(self.queued), 1)
        source, text = self.queued[0]
        self.assertEqual(source, "remark")
        self.assertIn("printer", text)
        self.assertIn("lamp is off", text)

    def test_after_a_no_the_remark_makes_no_offer(self):
        # QA 2026-12-09: "no thanks", then the next remark offered again (10/10)
        r = self.remarks(state=lambda place: {"led": lambda: False, "tasks": lambda: ["order screws"]})
        r._pending = ("remark", "desk", r._clock())
        r.result(True)
        r.replied("no thanks")
        with redirect_stdout(io.StringIO()):
            r._on_due("remark", "desk", 0)
            self.wait_for_queue()
        text = self.queued[0][1]
        self.assertIn("make no offer", text.lower())
        self.assertNotIn("only of", text)

    def test_an_offer_said_isnt_made_again_within_the_hour(self):
        # QA 2026-12-09 stress day: the lamp was offered 5 times in one session
        r = self.remarks(state=lambda place: {"lamp": lambda: False})
        r.offers._rng = type("Yes", (), {"random": lambda self: 0.0})()
        r._pending = ("remark", "corner", r._clock())
        with redirect_stdout(io.StringIO()):
            r._on_due("remark", "corner", 0)
            self.wait_for_queue()
        self.assertIn("the lamp", self.queued[0][1].split("only of")[1])
        r.result(True)
        self.queued.clear()
        r.offers.said([])                           # a remark without an offer in between
        r._pending = ("remark", "corner", r._clock())
        with redirect_stdout(io.StringIO()):
            r._on_due("remark", "corner", 0)
            deadline = time.monotonic() + 2
            while r._pending is not None and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertIsNone(r._pending)               # nothing else to say there: silence
        self.assertEqual(self.queued, [])
        self.assertIn("corner", r._remarked)        # and it counts as made, not tried again at once

    def test_the_hub_passes_his_reply_on(self):
        from presence.hub import Hub
        hub = Hub(None)
        hub.replied("no")                           # no cameras: nothing to tell
        heard = []
        hub.remarks = type("R", (), {"replied": lambda self, text: heard.append(text)})()
        hub.replied("nah")
        self.assertEqual(heard, ["nah"])

    def test_a_due_back_is_queued_as_a_desk_remark(self):
        r = self.remarks(state=lambda place: {"led": lambda: False})
        r.offers._rng = type("Yes", (), {"random": lambda self: 0.0})()  # it offers the LEDs
        with redirect_stdout(io.StringIO()):
            r._on_due("back", "desk", 25, "workbench")
            self.wait_for_queue()
        source, text = self.queued[0]
        self.assertEqual(source, "remark")
        self.assertIn("25 min at the workbench", text)
        self.assertIn("LED strip is off", text)

    def test_said_corner_news_is_marked(self):
        said = []
        p = {"state": "finished", "file": "gripper", "percent": 100, "minutes_left": 0,
             "layer": 1, "layers": 1, "error": None, "light": False, "job": "J1", "news": True,
             "asked": False}
        r = presence.remarks_for(lambda s, t: self.queued.append((s, t)), lambda: "banter",
                                 lambda place: {"printer": lambda: p}, {},
                                 on_printer_said=lambda job, kind: said.append((job, kind)))
        with redirect_stdout(io.StringIO()):
            r._on_due("remark", "corner", 0)
            self.wait_for_queue()
        self.assertIn("finished gripper", self.queued[0][1])
        self.assertEqual(said, [])                       # not before it's said
        r.result(True)
        self.assertEqual(said, [("J1", "finished")])        # a finish offers a note, asks nothing

    def test_a_dropped_corner_remark_marks_nothing(self):
        said = []
        p = {"state": "printing", "file": "gripper", "percent": 5, "minutes_left": 9,
             "layer": 1, "layers": 9, "error": None, "light": True, "job": "J1", "news": False,
             "asked": False}
        r = presence.remarks_for(lambda s, t: self.queued.append((s, t)), lambda: "banter",
                                 lambda place: {"printer": lambda: p}, {},
                                 on_printer_said=lambda job, kind: said.append((job, kind)))
        with redirect_stdout(io.StringIO()):
            r._on_due("remark", "corner", 0)
            self.wait_for_queue()
        r.result(False)
        self.assertEqual(said, [])
        r.result(True)                                   # a later, unrelated answer
        self.assertEqual(said, [])

    def test_a_said_printing_remark_marks_asked(self):
        said = []
        p = {"state": "printing", "file": "gripper", "percent": 5, "minutes_left": 9,
             "layer": 1, "layers": 9, "error": None, "light": True, "job": "J1", "news": False,
             "asked": False}
        r = presence.remarks_for(lambda s, t: self.queued.append((s, t)), lambda: "banter",
                                 lambda place: {"printer": lambda: p}, {},
                                 on_printer_said=lambda job, kind: said.append((job, kind)))
        with redirect_stdout(io.StringIO()):
            r._on_due("remark", "corner", 0)
            self.wait_for_queue()
        self.assertIn("what it's for", self.queued[0][1])
        r.result(True)
        self.assertEqual(said, [("J1", "asked")])

    def test_a_due_break_is_queued(self):
        r = self.remarks()
        with redirect_stdout(io.StringIO()):
            r._on_due("break", "desk", 61)
            self.wait_for_queue()
        self.assertEqual(self.queued[0][0], "remark")
        self.assertIn("1 h 1 min", self.queued[0][1])

    def test_a_broken_state_reader_reports_dropped(self):
        def state(place):
            raise RuntimeError("no strip")
        r = self.remarks(state=state)
        dropped = []
        r.result = dropped.append
        with redirect_stdout(io.StringIO()):
            r._on_due("remark", "desk", 0)
            import time
            deadline = time.monotonic() + 2
            while not dropped and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(dropped, [False])
        self.assertEqual(self.queued, [])

    def test_lively_timings_by_default(self):
        # Tudor (2026-12-04, v4.3.1): the live-test timings "feel quite alive and don't annoy
        # me", keep them for a while; the minute-scale ones stay one setting away
        from presence.remarks import LIVELY, Timings
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.remarks({})._t, LIVELY)
            self.assertEqual(self.remarks({"APPY_PRESENCE_CALM": "1"})._t, Timings())
        self.assertEqual((LIVELY.settle_s, LIVELY.repeat_s, LIVELY.break_s), (20.0, 3600.0, 3600.0))
        self.assertEqual((LIVELY.away_s, LIVELY.back_repeat_s), (180.0, 1800.0))


if __name__ == "__main__":
    unittest.main()


class YesToARemarkTests(unittest.TestCase):
    def test_the_hub_turns_a_yes_into_a_note(self):
        from presence.hub import Hub
        hub = Hub(None)
        self.assertEqual(hub.replied("sure"), "")   # no cameras: nothing to tell
        hub.remarks = type("R", (), {"replied": lambda self, text: (
            ["power", "music"], "Want Dummy and the USB ports up?")})()
        note = hub.replied("sure")
        self.assertIn("powering up Dummy and the USB ports", note)
        self.assertNotIn("music", note)             # offered to the line, not said in it
        hub.remarks = type("R", (), {"replied": lambda self, text: ([], "")})()
        self.assertEqual(hub.replied("nah"), "")

    def test_the_line_said_is_kept_with_its_offers(self):
        from presence.remarks import Remarks, Timings
        t = [0.0]
        r = Remarks(lambda *a: None, lambda: "banter", Timings(), clock=lambda: t[0],
                    log=lambda s: None)
        r._pending, r._offering = ("remark", "desk", 0.0), ["music"]
        r.result(True, "Some music?")
        t[0] += 10
        self.assertEqual(r.replied("yes please"), (["music"], "Some music?"))


class OpenersWiringTests(unittest.TestCase):
    """Appy 4.4 PR 3: a due opener, event or back-off line becomes a "proactive" turn."""

    def setUp(self):
        self.queued = []

    def remarks(self, env=None, state=None):
        return presence.remarks_for(lambda s, t: self.queued.append((s, t)), lambda: "banter",
                                    state, env or {})

    def due(self, r, *due):
        import time
        r._pending = (due[0], due[1], r._clock())
        with redirect_stdout(io.StringIO()):
            r._on_due(*due)
            deadline = time.monotonic() + 2
            while not self.queued and r._pending is not None and time.monotonic() < deadline:
                time.sleep(0.01)
        return self.queued[-1] if self.queued else None

    def topics(self, kinds):
        from presence.topics import OpenerTopics, Topic
        topics = OpenerTopics(None, {kind: (lambda kind=kind: [Topic(f"{kind}:x", kind,
                                                                     f"the {kind} thing")])
                                     for kind in kinds})
        topics.refresh()
        return topics

    def test_openers_on_unless_turned_off(self):
        from presence.openers import OpenerClock
        self.assertIsInstance(self.remarks().openers, OpenerClock)
        self.assertIsNone(self.remarks({"APPY_OPENERS": "0"}).openers)

    def test_an_opener_about_a_topic(self):
        r = self.remarks()
        r.topics = self.topics(["idea"])
        source, text = self.due(r, "opener", "desk", 0)
        self.assertEqual(source, "proactive")
        self.assertIn("The thing: the idea thing.", text)
        self.assertIn("what he thinks", text)
        self.assertEqual(r.topics.kinds(), [])                # used up

    def test_a_room_opener_offers_through_the_offers(self):
        r = self.remarks(state=lambda place: {"lamp": lambda: False})
        r.offers._rng = type("Yes", (), {"random": lambda self: 0.0})()
        source, text = self.due(r, "opener", "corner", 0)
        self.assertEqual(source, "proactive")
        self.assertIn("lamp is off", text)
        self.assertIn("only of: the lamp", text)
        r.result(True, "Dark in this corner. Want the lamp?")
        self.assertEqual(r.replied("sure"), (["lamp"], "Dark in this corner. Want the lamp?"))

    def test_nothing_to_talk_about_skips_the_opener(self):
        r = self.remarks(state=lambda place: {})
        self.assertIsNone(self.due(r, "opener", "desk", 0))
        self.assertIsNone(r._pending)
        self.assertFalse(r.openers.opener_due())

    def test_music_stopped_offers_music(self):
        r = self.remarks()
        r.offers._rng = type("Yes", (), {"random": lambda self: 0.0})()
        source, text = self.due(r, "event", "desk", 0, "music_stopped")
        self.assertEqual(source, "proactive")
        self.assertIn("You can offer music", text)
        r.result(True, "Bit quiet now. Want some music back on?")
        self.assertEqual(r.replied("yes please")[0], ["music"])

    def test_music_stopped_without_an_offer(self):
        r = self.remarks()
        r.offers._rng = type("No", (), {"random": lambda self: 1.0})()
        _, text = self.due(r, "event", "desk", 0, "music_stopped")
        self.assertIn("Make no offer", text)

    def test_late_and_idle_and_backoff(self):
        r = self.remarks()
        _, late = self.due(r, "event", "workbench", 0, "late")
        self.assertIn("getting late", late)
        self.assertRegex(late, r"It's \d\d:\d\d and")
        r.devices(["dummy"])
        _, idle = self.due(r, "event", "desk", 0, "devices_idle")
        self.assertIn("since: Dummy.", idle)
        source, backoff = self.due(r, "backoff", "desk", 0)
        self.assertEqual(source, "proactive")
        self.assertIn("in no mood for conversation", backoff)


class LooseEndWiringTests(OpenersWiringTests):
    """Appy 4.4 PR 4: a loose-end opener, and LooseEnds told once it's said."""

    def loose_topics(self):
        from presence.topics import OpenerTopics, Topic
        thread = {"id": "bbb", "project": "dummy", "source": "task:t-9c5e", "line": "glare"}
        topics = OpenerTopics(None, {"loose_end": lambda: [
            Topic("thread:bbb", "loose_end", "an open task in his Dummy project: 'glare'",
                  data=thread)]})
        topics.refresh()
        return topics, thread

    def test_a_loose_end_is_a_question_that_could_close_it(self):
        r = self.remarks(state=lambda place: {})
        r.topics, thread = self.loose_topics()
        told = []
        r.loose = type("L", (), {"said": lambda self, t: told.append(t)})()
        source, text = self.due(r, "opener", "desk", 0)
        self.assertEqual(source, "proactive")
        self.assertIn("could close it", text)
        self.assertIn("not a secretary", text)
        self.assertEqual(told, [])          # not until it's said
        r.result(True, "Did the glare thing ever sort itself out?")
        self.assertEqual(told, [thread])

    def test_a_dropped_loose_end_isnt_marked_asked(self):
        r = self.remarks(state=lambda place: {})
        r.topics, _ = self.loose_topics()
        told = []
        r.loose = type("L", (), {"said": lambda self, t: told.append(t)})()
        self.due(r, "opener", "desk", 0)
        r.result(False)
        self.assertEqual(told, [])
        r.topics, _ = self.loose_topics()
        self.assertIsNotNone(self.due(r, "opener", "desk", 0))
        r.result(True, "")  # ended with nothing said
        self.assertEqual(told, [])


class AnsweredWiringTests(OpenersWiringTests):
    """The topic of an opener that was said, then answered (presence.topics.Answered)."""

    def opener(self, kind="idea"):
        from presence.hub import Hub
        told = []
        r = self.remarks(state=lambda place: {})
        hub = Hub(None)
        hub.remarks = r
        answered = type("A", (), {
            "said": lambda self, topic: told.append(topic.key),
            "turn_done": lambda self, *turn: told.append(turn),
            "not_an_answer": lambda self: told.append("no")})()
        hub.set_topics(self.topics([kind]), None, answered)
        self.due(r, "opener", "desk", 0)
        return hub, told

    def test_a_said_opener_is_waiting_for_his_answer(self):
        hub, told = self.opener()
        self.assertEqual(told, [])
        hub.remark_result(True, "What about a second seat?")
        self.assertEqual(told, ["idea:x"])
        hub.turn_answered("voice", {"desk"}, 7.0)
        hub.not_an_answer()
        self.assertEqual(told[1:], [("voice", {"desk"}, 7.0), "no"])
        hub.remark_result(True, "An event line.")  # not the same opener again
        self.assertEqual(len(told), 3)

    def test_a_dropped_opener_isnt_said(self):
        hub, told = self.opener()
        hub.remark_result(False)
        hub.remark_result(True, "Something else.")
        self.assertEqual(told, [])

    def test_an_opener_with_no_words_isnt_said(self):
        hub, told = self.opener()
        hub.remark_result(True, "")
        self.assertEqual(told, [])

    def test_without_openers_nothing_happens(self):
        from presence.hub import Hub
        Hub(None).turn_answered("voice", ())
        Hub(None).not_an_answer()


class ScreenWiringTests(unittest.TestCase):
    """Appy 4.5 PR 5: a due screen event or screen opener becomes a "proactive" turn."""

    setUp, remarks, due = (OpenersWiringTests.setUp, OpenersWiringTests.remarks,
                           OpenersWiringTests.due)

    def watch(self, r):
        from datetime import date

        from presence.screen import ScreenWatch
        from tests.fakes import FakeActivity
        self.t = 1000.0
        self.activity = FakeActivity(lambda: self.t)
        r.screen = ScreenWatch(self.activity, today=lambda: date(2026, 12, 12))
        return r.screen

    def screen_due(self, r):
        ev = r.screen.event()
        self.assertIsNotNone(ev)
        r._screen_ev, r._event = ev, "screen"
        return self.due(r, "event", "desk", 0, "screen")

    def test_a_due_screen_event_is_queued_as_proactive(self):
        r = self.remarks()
        self.watch(r)
        self.activity.days = {"fifi": 5}
        self.activity.show("the terminal", "fifi")
        self.t += 600
        source, text = self.screen_due(r)
        self.assertEqual(source, "proactive")
        self.assertIn("he's back on fifi in Claude Code, after 5 days away from it", text)
        self.assertIn("don't guess", text)
        r.result(True, "Fifi again, after five days?")
        self.assertIsNone(r.screen.event())             # told

    def test_a_turn_of_his_ends_the_welcome_backs(self):
        r = self.remarks()
        self.watch(r)
        self.activity.days = {"fifi": 5}
        self.activity.show("the terminal", "fifi")
        self.t += 600
        self.assertIsNotNone(r.screen.event())
        r.replied("open the fifi file")
        self.assertIsNone(r.screen.event())

    def test_bambu_line_gets_the_printer(self):
        r = self.remarks(state=lambda place: {"printer": lambda: {"state": "idle"},
                                              "led": lambda: False})
        self.watch(r)
        self.activity.show("Bambu Studio", opened=True)
        _, text = self.screen_due(r)
        self.assertIn("he just opened Bambu Studio", text)
        self.assertIn("the 3D printer is idle", text)
        r.result(False)
        self.queued.clear()
        self.activity.show("KiCad", opened=True)
        _, kicad = self.screen_due(r)
        self.assertNotIn("printer", kicad)

    def test_screen_opener_kind_in_rotation(self):
        r = self.remarks(state=lambda place: {})
        self.watch(r)
        self.activity.show("the terminal", "appy")
        self.t += 40 * 60
        source, text = self.due(r, "opener", "desk", 0)  # the only kind with material
        self.assertEqual(source, "proactive")
        self.assertIn("The thing: on the laptop, he's been in Claude Code on appy for the last 40 min.",
                      text)
        r.result(True, "Still on appy?")
        self.assertIsNone(r.screen.topic())              # used up for today
        self.queued.clear()
        self.assertIsNone(self.due(r, "opener", "desk", 0))  # nothing else: skipped

    def test_a_screen_opener_isnt_wanted_away_from_the_desk(self):
        # review (4.5 PR 5): only a screen event was held to the desk; a queued screen opener
        # was still said after he walked to the workbench
        r = self.remarks(state=lambda place: {})
        self.watch(r)
        self.activity.show("the terminal", "appy")
        self.t += 40 * 60
        r._place = "desk"                                # where the remark rules have him
        self.assertIn("Claude Code on appy", self.due(r, "opener", "desk", 0)[1])
        self.assertTrue(r.still_wanted())
        with redirect_stdout(io.StringIO()):
            r.tick("workbench")
        self.assertFalse(r.still_wanted())
        r.result(False)
        r._pending = ("opener", "desk", r._clock())      # the next, another kind: anywhere
        self.assertTrue(r.still_wanted())

    def test_no_screen_opener_away_from_the_desk(self):
        r = self.remarks(state=lambda place: {})
        self.watch(r)
        self.activity.show("the terminal", "appy")
        self.t += 40 * 60
        self.assertIsNone(self.due(r, "opener", "workbench", 0))
        self.assertIsNotNone(r.screen.topic())           # not used up
