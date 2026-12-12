"""Claude Code in the brain: claude_watch.build with fakes (no real ~/.claude, overlay or tablet),
and main()'s wiring checked in its source like the tablet's and the screen's."""
import http.client
import inspect
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import claude_watch
from claude_watch import badge_text, looking_at

# two hours from now: a fixed 12 Dec 16:40 made the usage test fail once that time had passed
RESET = int(datetime.now().timestamp()) + 2 * 3600


class FakeUi:
    def __init__(self):
        self.cards, self.closed, self.open = [], 0, False

    def usage_card(self, card):
        self.cards.append(card)
        self.open = True

    def usage_card_close(self):
        self.closed += 1
        self.open = False

    def usage_card_open(self):
        return self.open


class FakeTablet:
    def __init__(self):
        self.badges = {}

    def set_badge(self, key, text, attention=False):
        self.badges[key] = (text, attention)


class FakeActivity:
    watching = True

    def __init__(self, looking):
        self.looking, self.asked = looking, []

    def is_looking_at(self, cwd=None, pid=None):
        self.asked.append((cwd, pid))
        return self.looking


class FakePresence:
    def __init__(self, place):
        self._place = place

    def place(self):
        return self._place

    def is_present(self):
        return self._place != "out"


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ui, self.tablet, self.queued = FakeUi(), FakeTablet(), []

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, env=None, **kw):
        watch = claude_watch.build(
            env=env or {}, ui=self.ui, tablet=self.tablet, presence=FakePresence("desk"),
            activity=None, mode=lambda: "banter",
            queue=lambda source, text: self.queued.append((source, text)),
            usage_path=Path(self.tmp.name) / "u.json", port=0, **kw)
        self.addCleanup(watch.stop)
        return watch

    def post(self, watch, path, body):
        conn = http.client.HTTPConnection("127.0.0.1", watch.port, timeout=5)
        conn.request("POST", path, body=json.dumps(body), headers={"Content-Type": "application/json"})
        status = conn.getresponse().status
        conn.close()
        return status

    def test_badge(self):
        self.assertIsNone(badge_text(0))
        self.assertEqual(badge_text(1), "1 Claude waiting")
        self.assertEqual(badge_text(3), "3 Claudes waiting")

    def test_a_waiting_session_sets_the_tablet_badge(self):
        watch = self.build()
        ev = {"session_id": "s1", "cwd": "/tmp/appy-44"}
        self.assertEqual(self.post(watch, "/api/claude/event",
                                   {**ev, "hook_event_name": "UserPromptSubmit"}), 200)
        self.post(watch, "/api/claude/event", {**ev, "hook_event_name": "Notification",
                                               "notification_type": "permission_prompt"})
        self.assertEqual(self.tablet.badges["claude"], ("1 Claude waiting", True))
        self.post(watch, "/api/claude/event", {**ev, "hook_event_name": "Stop"})
        self.assertEqual(self.tablet.badges["claude"], (None, True))
        self.assertIsNotNone(watch.news)

    def test_prune_refreshes_the_badge(self):
        alive = {4242}
        watch = self.build(pid_alive=lambda pid: pid in alive)
        ev = {"session_id": "s1", "cwd": "/tmp/appy-44", "claude_pid": 4242}
        self.post(watch, "/api/claude/event", {**ev, "hook_event_name": "UserPromptSubmit"})
        self.post(watch, "/api/claude/event", {**ev, "hook_event_name": "Notification",
                                               "notification_type": "permission_prompt"})
        self.assertEqual(self.tablet.badges["claude"], ("1 Claude waiting", True))
        alive.clear()  # the terminal was closed: no SessionEnd
        watch.prune()
        self.assertEqual(self.tablet.badges["claude"], (None, True))
        self.assertEqual(watch.sessions.all(), [])
        self.assertEqual(claude_watch.PRUNE_S, 60)

    def test_usage_post_and_the_route(self):
        watch = self.build()
        self.assertEqual(watch.route("show my usage")[0][:13], "I don't have ")
        self.assertEqual(self.ui.cards, [])
        self.post(watch, "/api/claude/usage", {"rate_limits": {
            "five_hour": {"used_percentage": 42, "resets_at": RESET}}})
        line, expression = watch.route("how's my Claude usage?")
        self.assertIn("42%", line)
        self.assertEqual(expression, "neutral")
        self.assertTrue(self.ui.cards[-1]["sticky"])
        self.assertEqual(watch.route("put it away"), ("Put away.", "neutral"))
        self.assertEqual(self.ui.closed, 1)
        self.assertIsNone(watch.route("put it away"))  # closed: not ours any more
        self.assertIsNone(watch.route("what's the weather"))

    def test_bare_put_it_away_only_within_two_minutes(self):
        now = [1000.0]
        watch = self.build()
        watch.clock = lambda: now[0]
        self.post(watch, "/api/claude/usage", {"rate_limits": {
            "five_hour": {"used_percentage": 42, "resets_at": RESET}}})
        watch.route("show my usage")
        now[0] += claude_watch.RECENT_S + 1
        self.assertIsNone(watch.route("put it away"))  # long after: maybe another card
        self.assertEqual(watch.route("close the usage card"), ("Put away.", "neutral"))
        watch.show_hot_card()  # running hot: spoken about just now
        now[0] += 30
        self.assertEqual(watch.route("close it"), ("Put away.", "neutral"))
        self.assertEqual(claude_watch.RECENT_S, 120)

    def test_off_switch_keeps_the_card(self):
        watch = self.build({"APPY_CLAUDE_WATCH": "0"})
        self.assertIsNone(watch.news)
        self.post(watch, "/api/claude/event", {"session_id": "s1", "hook_event_name": "Notification",
                                               "notification_type": "permission_prompt"})
        self.assertNotIn("claude", self.tablet.badges)
        self.post(watch, "/api/claude/usage", {"rate_limits": {
            "five_hour": {"used_percentage": 90, "resets_at": RESET}}})
        self.assertIsNotNone(watch.route("show my usage"))

    def test_hot_card_is_announced_not_sticky(self):
        watch = self.build()
        watch.usage.update({"rate_limits": {"five_hour": {"used_percentage": 85, "resets_at": RESET}}})
        watch.show_hot_card()
        self.assertFalse(self.ui.cards[-1]["sticky"])

    def test_a_taken_port_leaves_it_without_a_server(self):
        first = self.build()
        second = claude_watch.build(
            env={}, ui=self.ui, tablet=None, presence=FakePresence("desk"), activity=None,
            mode=lambda: "banter", queue=lambda s, t: None, usage_path=Path(self.tmp.name) / "u.json",
            port=first.port)
        self.addCleanup(second.stop)
        self.assertIsNone(second.server)


class LookingTests(unittest.TestCase):
    def session(self, pid=4242):
        from claude_sessions import Session
        return Session(id="s", cwd="/tmp/appy-44", pid=pid)

    def test_looking_needs_the_window_and_the_desk(self):
        self.assertTrue(looking_at(FakeActivity(True), FakePresence("desk"))(self.session()))
        self.assertFalse(looking_at(FakeActivity(True), FakePresence("workbench"))(self.session()))
        self.assertFalse(looking_at(FakeActivity(False), FakePresence("desk"))(self.session()))
        # blind cameras: the window decides
        self.assertTrue(looking_at(FakeActivity(True), FakePresence(None))(self.session()))
        # no watcher: he counts as not looking (the line is said, as ATLAS did)
        self.assertFalse(looking_at(None, FakePresence("desk"))(self.session()))

    def test_pid_when_known_else_the_folder(self):
        activity = FakeActivity(True)
        looking_at(activity, FakePresence("desk"))(self.session())
        looking_at(activity, FakePresence("desk"))(self.session(pid=None))
        self.assertEqual(activity.asked, [(None, 4242), ("/tmp/appy-44", None)])


class PresencePlaceTests(unittest.TestCase):
    def test_hub_place(self):
        from presence.hub import Hub
        self.assertIsNone(Hub(None).place())


class SettingsTests(unittest.TestCase):
    def load(self):
        import importlib.machinery
        import importlib.util
        path = Path(__file__).resolve().parent.parent / "dev" / "claude_settings.py"
        loader = importlib.machinery.SourceFileLoader("claude_settings", str(path))
        spec = importlib.util.spec_from_loader("claude_settings", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod

    def test_proposed_settings(self):
        mod = self.load()
        atlas = {"type": "command", "command": "/py", "args": ["-I", "-S", "/atlas/hook_client.py",
                                                              "event", "--port", "8090"]}
        current = {"model": "opus", "theme": "dark", "enabledPlugins": {"x": True},
                   "hooks": {name: [{"hooks": [dict(atlas)]}] for name in (
                       "SessionStart", "UserPromptSubmit", "PostToolUse", "Notification", "Stop",
                       "StopFailure", "SessionEnd")},
                   "statusLine": {"type": "command", "command": "/py -I -S /atlas/hook_client.py"}}
        before = json.dumps(current)
        new = mod.proposed_settings(current, hook="/appy/bin/appy-hook", python="/usr/bin/python3")
        self.assertEqual(json.dumps(current), before)  # not changed in place
        self.assertEqual({k: v for k, v in new.items() if k not in ("hooks", "statusLine")},
                         {"model": "opus", "theme": "dark", "enabledPlugins": {"x": True}})
        # PostToolUse is back (review): it tells Appy a waiting session was answered
        self.assertEqual(set(new["hooks"]), {"SessionStart", "UserPromptSubmit", "PostToolUse",
                                             "Notification", "Stop", "StopFailure", "SessionEnd"})
        self.assertTrue(new["hooks"]["PostToolUse"][0]["hooks"][0]["async"])
        for name, entry in new["hooks"].items():
            (command,) = entry[0]["hooks"]
            self.assertEqual(command["args"], ["-I", "-S", "/appy/bin/appy-hook", "event"])
            self.assertEqual(command["command"], "/usr/bin/python3")
        self.assertTrue(new["hooks"]["Notification"][0]["hooks"][0]["async"])
        self.assertNotIn("async", new["hooks"]["Stop"][0]["hooks"][0])
        self.assertEqual(new["statusLine"]["command"],
                         "/usr/bin/python3 -I -S /appy/bin/appy-hook statusline")

    def test_it_only_prints(self):
        import contextlib
        import io
        mod = self.load()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text('{"theme": "dark"}')
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                mod.main(["--settings", str(path)])
            self.assertEqual(path.read_text(), '{"theme": "dark"}')
        self.assertIn('+  "statusLine"', out.getvalue())


class MainWiringTests(unittest.TestCase):
    def test_wiring(self):
        import main
        self.assertIn("claude", main.SELF_STARTED)
        self.assertIn("claude", main.TALK_ONLY)
        src = inspect.getsource(main.main)
        self.assertIn("claude_watch.build(", src)
        self.assertIn("claude.route(user_input", src)
        self.assertIn("claude_news.result(False)", src)
        self.assertIn("claude_news.result(said)", src)
        self.assertIn("claude_news.hello_result(said)", src)
        self.assertIn("claude_news.hello_result(False)", src)
        self.assertIn("claude.show_hot_card()", src)
        self.assertIn("claude_news.recheck()", src)  # answered meanwhile: withdrawn
        self.assertIn("claude.stop()", src)
        self.assertIn("claude", main.LOGGED_AS_PRESENCE)
        self.assertIn("source in LOGGED_AS_PRESENCE", src)  # logged as presence


if __name__ == "__main__":
    unittest.main()
