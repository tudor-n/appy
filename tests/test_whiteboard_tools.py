import json
import unittest

import tools

PROJECTS = [{"slug": "dummy", "title": "Dummy robot arm"}, {"slug": "fifi", "title": "Fifi"},
            {"slug": "appy", "title": "Appy"}]


class FakeJob:
    def __init__(self):
        self.started = []

    def start(self, project=None):
        self.started.append(project)
        return json.dumps({"started": True})


class WhiteboardToolTests(unittest.TestCase):
    def setUp(self):
        self.job = FakeJob()
        tools.set_whiteboard(self.job)
        tools.set_desk_projects(PROJECTS)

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


if __name__ == "__main__":
    unittest.main()
