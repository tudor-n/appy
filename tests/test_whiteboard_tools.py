import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import tools
from phone.hub import Phone
from phone.turns import PhoneTurn
from tablet.clipboard import Copyable
from tablet.store import ShownStore
from tests.fakes import capture_stdout
from tests.test_whiteboard_job import FakeCamera, FakeDesk, FakeDiagrams, FakeLLM, Timers
from whiteboard.job import Whiteboard

PROJECTS = [{"slug": "dummy", "title": "Dummy robot arm"}, {"slug": "fifi", "title": "Fifi"},
            {"slug": "appy", "title": "Appy"}]


class FakeJob:
    def __init__(self):
        self.started, self.kwargs = [], []

    def start(self, project=None, **kwargs):
        self.started.append(project)
        self.kwargs.append(kwargs)
        return json.dumps({"started": True})


class WhiteboardToolTests(unittest.TestCase):
    def setUp(self):
        self.job = FakeJob()
        tools.set_whiteboard(self.job)
        tools.set_desk_projects(PROJECTS)
        tools.new_turn("")

    def tearDown(self):
        tools.set_whiteboard(None)
        tools.set_desk_projects([])

    def test_the_schema_is_short(self):
        (schema,) = tools.WHITEBOARD_TOOL_SCHEMAS
        fn = schema["function"]
        self.assertEqual(fn["name"], "whiteboard")
        self.assertEqual(list(fn["parameters"]["properties"]), ["project"])
        self.assertNotIn("required", fn["parameters"])
        self.assertLess(len(json.dumps(schema)), 520)
        self.assertIs(tools.TOOL_MAP["whiteboard"], tools.whiteboard)

    def test_the_tool_starts_the_job_in_a_known_project(self):
        self.assertTrue(json.loads(tools.whiteboard("Fifi"))["started"])
        tools.whiteboard()
        tools.whiteboard("the moon base")
        tools.whiteboard("appy")
        tools.whiteboard("Dummy arm")
        self.assertEqual(self.job.started, ["fifi", None, None, "appy", "dummy"])

    def test_no_capture_when_he_didnt_ask_for_the_board(self):
        # QA 12 Dec (real Gemma): questions about what Dummy sees started a capture, 6 of 9
        for said in ("what can Dummy see right now?", "what does Dummy's camera show?",
                     "can you see Dummy from there?"):
            tools.new_turn(said)
            self.assertIn("error", json.loads(tools.whiteboard()), said)
        self.assertEqual(self.job.started, [])
        for said in ("grab the whiteboard for fifi", "read the board", "snap the white board"):
            tools.new_turn(said)
            self.assertTrue(json.loads(tools.whiteboard())["started"], said)
        self.assertEqual(len(self.job.started), 3)
        description = tools.WHITEBOARD_TOOL_SCHEMAS[0]["function"]["description"]
        self.assertIn("never for what Dummy or a camera sees", description)

    def test_a_laptop_turn_starts_the_job_as_before(self):
        tools.new_turn("read the whiteboard for fifi")
        tools.whiteboard("fifi")
        self.assertEqual((self.job.started, self.kwargs()), (["fifi"], [{}]))  # no `done`

    def test_a_phone_turn_sends_the_result_to_the_phone(self):
        sink = []
        tools.new_turn("read the whiteboard", result_to=sink.append)
        tools.whiteboard()
        self.assertEqual(self.kwargs(), [{"done": sink.append}])
        tools.new_turn("read the whiteboard")  # the next laptop turn: back to the laptop
        tools.whiteboard()
        self.assertEqual(self.kwargs()[1], {})
        tools.new_turn("read the whiteboard", result_to=sink.append)
        tools.new_turn("")  # a self-started turn after it isn't the phone's either
        tools.whiteboard()
        self.assertEqual(self.kwargs()[2], {})

    def kwargs(self):
        return self.job.kwargs

    def test_off(self):
        tools.set_whiteboard(None)
        self.assertEqual(json.loads(tools.whiteboard()), {"error": "Whiteboard capture is off."})

    def test_project_slug(self):
        self.assertEqual(tools.project_slug("Fifi"), "fifi")
        self.assertEqual(tools.project_slug("APPY"), "appy")
        self.assertIsNone(tools.project_slug("general"))
        self.assertIsNone(tools.project_slug(""))

    def test_the_forced_route(self):
        for said, project in (("grab the whiteboard", None),
                              ("Appy, read the whiteboard for fifi", "fifi"),
                              ("can you capture the white board please", None),
                              ("what's on the whiteboard?", None),
                              ("take a picture of the whiteboard for appy", "appy"),
                              ("scan my whiteboard into the dummy project", "dummy"),
                              ("grab the whiteboard for fifi", "fifi"),
                              ("read the whiteboard", None),
                              ("take a picture of the whiteboard", None),
                              ("snap the whiteboard for Dummy", "dummy"),
                              ("can you read the whiteboard?", None)):
            call = tools.forced_call(said, frozenset())
            self.assertIsNotNone(call, said)
            self.assertEqual(call.name, "whiteboard", said)
            if project:
                self.assertEqual(call.fallback_args, {"project": project}, said)
                self.assertEqual(call.pinned, ("project",), said)
            else:
                self.assertEqual(call.fallback_args, {}, said)
                self.assertEqual(call.pinned, (), said)

    def test_not_the_route(self):
        for said in ("show the last whiteboard on the tablet", "put the whiteboard on the tablet",
                     "the board is fried", "what was on the whiteboard?",
                     "did you grab the whiteboard?", "get the whiteboard markers",
                     "I need a bigger whiteboard"):
            call = tools.forced_call(said, frozenset())
            self.assertTrue(call is None or call.name != "whiteboard", said)

    def test_desk_and_reminder_requests_about_a_whiteboard_arent_the_route(self):
        for said in ("remind me to get a new whiteboard", "file a task to clean the whiteboard",
                     "add a task: get a bigger whiteboard",
                     "I need to get a whiteboard for the office",
                     "note down that the whiteboard needs replacing",
                     "take the whiteboard down tomorrow",
                     "remind me at 5 to read the whiteboard"):
            self.assertIsNone(tools.whiteboard_call(said), said)
            call = tools.forced_call(said, frozenset())
            self.assertTrue(call is None or call.name != "whiteboard", said)

    def test_no_route_when_off(self):
        tools.set_whiteboard(None)
        call = tools.forced_call("grab the whiteboard", frozenset())
        self.assertTrue(call is None or call.name != "whiteboard")



class WhiteboardFromAPhoneTurnTests(unittest.TestCase):
    """The real job and the real Phone: a whiteboard read the model starts in a phone turn
    is never a laptop `whiteboard` turn; it comes back to the phone's thread."""

    def setUp(self):
        capture_stdout(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.queued, self.phone_turns = [], []
        self.job = Whiteboard(FakeCamera(), FakeLLM(), FakeDiagrams(), store_dir=root / "wb",
                              tablet=SimpleNamespace(store=ShownStore(root / "shown")),
                              desk=FakeDesk(), copyable=Copyable(),
                              queue=lambda source, text: self.queued.append((source, text)),
                              clock=lambda: 0.0, today=lambda: date(2026, 12, 19),
                              now=lambda: datetime(2026, 12, 19, 9, 5),
                              run=lambda fn, *a: fn(*a), timer=Timers())
        self.phone = Phone(pairing=None, submit=self.phone_turns.append,
                           recognize=lambda a: "", describe=lambda b: "", render=None,
                           photos_dir=root / "photos", run=lambda fn, *a: fn(*a))
        tools.set_whiteboard(self.job)
        tools.set_desk_projects(PROJECTS)
        self.addCleanup(tools.set_whiteboard, None)
        self.addCleanup(tools.set_desk_projects, [])
        self.addCleanup(tools.new_turn, "")

    def test_phone_turn(self):
        turn = PhoneTurn("user", "read the whiteboard for fifi", "m1", "t9", True)
        tools.new_turn(turn.text, result_to=self.phone.results_for(turn))
        self.assertTrue(json.loads(tools.run_tool("whiteboard", '{"project": "fifi"}'))["started"])
        self.assertEqual(self.queued, [])  # no `whiteboard` turn said on the laptop
        (result,) = self.phone_turns
        self.assertEqual((result.kind, result.thread, result.voice), ("result", "t9", True))
        self.assertIn("filed under Fifi", result.text)

    def test_laptop_turn(self):
        tools.new_turn("read the whiteboard for fifi")
        self.assertTrue(json.loads(tools.run_tool("whiteboard", '{"project": "fifi"}'))["started"])
        ((source, line),) = self.queued
        self.assertEqual(source, "whiteboard")
        self.assertIn("filed under Fifi", line)
        self.assertEqual(self.phone_turns, [])


if __name__ == "__main__":
    unittest.main()
