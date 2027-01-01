import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import greeting_seeds
import startup


class VersionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_parse_version(self):
        self.assertEqual(startup.parse_version("jv4.4.0"), (4, 4, 0))
        self.assertEqual(startup.parse_version("jv4.10"), (4, 10))
        for bad in (None, "", "4.4.0", "jv", "jv4.x"):
            self.assertIsNone(startup.parse_version(bad))

    def test_is_newer(self):
        self.assertTrue(startup.is_newer("jv4.4.0", "jv4.3.4"))
        self.assertTrue(startup.is_newer("jv4.10.0", "jv4.9.9"))  # numeric, not text order
        self.assertTrue(startup.is_newer("jv4.4.0", None))
        self.assertFalse(startup.is_newer("jv4.4.0", "jv4.4.0"))
        self.assertFalse(startup.is_newer("jv4.3.4", "jv4.4.0"))
        self.assertFalse(startup.is_newer(None, "jv4.4.0"))
        self.assertFalse(startup.is_newer("garbage", "jv4.4.0"))

    def test_read_version(self):
        (self.tmp / "VERSION").write_text("jv4.4.0\n", encoding="utf-8")
        self.assertEqual(startup.read_version(self.tmp), "jv4.4.0")
        (self.tmp / "VERSION").write_text("nonsense\n", encoding="utf-8")
        self.assertIsNone(startup.read_version(self.tmp))
        (self.tmp / "VERSION").unlink()
        self.assertIsNone(startup.read_version(self.tmp))

    def test_whats_new_sections(self):
        (self.tmp / "WHATS_NEW.md").write_text(
            "# What's new\n\nintro\n\n## jv4.4.1\n- b\n\n## jv4.4.0\n- a\n- a2\n", encoding="utf-8")
        self.assertEqual(startup.whats_new(self.tmp), {"jv4.4.1": "- b", "jv4.4.0": "- a\n- a2"})
        (self.tmp / "WHATS_NEW.md").unlink()
        self.assertEqual(startup.whats_new(self.tmp), {})

    def test_news_since(self):
        s = {"jv4.4.2": "- c", "jv4.4.1": "- b", "jv4.4.0": "- a"}
        self.assertEqual(startup.news_since("jv4.4.0", "jv4.4.2", s),
                         "jv4.4.1:\n- b\n\njv4.4.2:\n- c")
        # first start ever: the whole current release (mock-main QA 12 Dec: all of 4.4 merged
        # before the first 4.4 start told only jv4.4.3's news), not older ones
        s_old = dict(s, **{"jv4.3.4": "- old"})
        self.assertEqual(startup.news_since(None, "jv4.4.2", s_old),
                         "jv4.4.0:\n- a\n\njv4.4.1:\n- b\n\njv4.4.2:\n- c")
        self.assertEqual(startup.news_since(None, "jv4.4.1", s_old),
                         "jv4.4.0:\n- a\n\njv4.4.1:\n- b")
        self.assertIsNone(startup.news_since("jv4.4.2", "jv4.4.2", s))
        self.assertIsNone(startup.news_since("jv4.4.2", "jv4.4.1", s))  # an older checkout
        self.assertEqual(startup.news_since("jv4.3.4", "jv4.4.1", {"jv4.4.1": "- b"}),
                         "jv4.4.1:\n- b")  # a version without a section
        self.assertIsNone(startup.news_since("jv4.3.4", "jv4.4.0", {}))
        self.assertIsNone(startup.news_since("jv4.3.4", None, s))

    def test_repo_whats_new_covers_current_version(self):
        """Every release bumps VERSION and adds its WHATS_NEW.md section."""
        version = startup.read_version()
        self.assertIsNotNone(version)
        self.assertIn(version, startup.whats_new())

    def test_every_documented_release_is_in_version_and_whats_new(self):
        """QA 12 Dec: 4.5's PRs named jv4.5.x in docs/whats-new-4.5.md but left VERSION at jv4.4.3,
        so Appy kept saying he was jv4.4.3 and never told 4.5's news."""
        import re
        version, sections = startup.read_version(), startup.whats_new()
        for doc in sorted((startup.ROOT / "docs").glob("whats-new-*.md")):
            for named in re.findall(r"\((jv\d+(?:\.\d+)+)\)", doc.read_text(encoding="utf-8")):
                self.assertFalse(startup.is_newer(named, version), f"{doc.name}: {named} > {version}")
                self.assertIn(named, sections, f"{doc.name}: {named} has no WHATS_NEW.md section")


class _Draw:
    """A random.Random stand-in with a fixed draw."""

    def __init__(self, x):
        self.x = x

    def random(self):
        return self.x


class StartsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.path = self.tmp / "starts.json"
        self.day = date(2026, 12, 12)

    def starts(self):
        return startup.Starts(self.path, today=lambda: self.day)

    def test_counts_up_within_a_day(self):
        self.assertEqual([self.starts().record() for _ in range(3)], [1, 2, 3])

    def test_new_day_starts_at_one(self):
        for _ in range(3):
            self.starts().record()
        self.day = date(2026, 12, 13)
        self.assertEqual(self.starts().record(), 1)

    def test_missing_or_broken_file_starts_at_one(self):
        for content in (None, "", "{", "[]", '{"date": 5}', '{"date": "2026-12-12", "count": "x"}'):
            with self.subTest(content=content):
                if content is None:
                    self.path.unlink(missing_ok=True)
                else:
                    self.path.write_text(content, encoding="utf-8")
                self.assertEqual(self.starts().record(), 1)
                self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["count"], 1)

    def test_announced_survives_a_new_day(self):
        self.starts().mark_announced("jv4.4.0")
        self.day = date(2026, 12, 13)
        s = self.starts()
        s.record()
        self.assertEqual(s.announced(), "jv4.4.0")

    def test_announced_never_goes_backwards(self):
        s = self.starts()
        s.mark_announced("jv4.4.1")
        s.mark_announced("jv4.4.0")
        self.assertEqual(self.starts().announced(), "jv4.4.1")

    def test_mark_announced_keeps_the_count(self):
        self.starts().record()
        self.starts().record()
        self.starts().mark_announced("jv4.4.0")
        self.assertEqual(self.starts().record(), 3)

    def test_unwritable_file_still_counts(self):
        (self.tmp / "file").write_text("", encoding="utf-8")
        s = startup.Starts(self.tmp / "file" / "starts.json", today=lambda: self.day)
        with mock.patch("builtins.print") as said:
            self.assertEqual(s.record(), 1)
            s.mark_announced("jv4.4.0")  # no exception either
        self.assertIn("couldn't save", said.call_args[0][0])

    def test_env_overrides_the_state_file(self):
        other = self.tmp / "other.json"
        with mock.patch.dict(os.environ, {"APPY_STARTS_FILE": str(other)}):
            startup.Starts(today=lambda: self.day).record()
        self.assertEqual(json.loads(other.read_text(encoding="utf-8"))["count"], 1)

    def test_own_starts(self):
        root, other = self.tmp / "appy-main", self.tmp / "appy"
        for r in (root, other):
            (r / "bin").mkdir(parents=True)
            (r / "bin" / "appy").write_text("", encoding="utf-8")
        link = self.tmp / "link"
        self.assertFalse(startup.own_starts(root, {}, link))  # no link
        link.symlink_to(root / "bin" / "appy")
        self.assertTrue(startup.own_starts(root, {}, link))
        self.assertFalse(startup.own_starts(other, {}, link))
        self.assertFalse(startup.own_starts(root, {"APPY_OWN_STARTS": "0"}, link))
        self.assertTrue(startup.own_starts(other, {"APPY_OWN_STARTS": "1"}, link))

    def test_mention_count(self):
        self.assertFalse(startup.mention_count(None, _Draw(0.0)))
        self.assertFalse(startup.mention_count(2, _Draw(0.0)))
        self.assertTrue(startup.mention_count(3, _Draw(0.30)))
        self.assertFalse(startup.mention_count(3, _Draw(0.34)))
        self.assertTrue(startup.mention_count(5, _Draw(0.50)))  # 1/3 + 0.2
        self.assertFalse(startup.mention_count(20, _Draw(0.76)))  # capped at 0.75

    def test_a_renumbered_version_doesnt_hide_the_ones_after_it(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text('{"date": "2026-12-22", "count": 5, "announced_version": "jv4.8.0"}')
        s = self.starts()
        self.assertEqual(s.announced(), "jv4.7.1")
        s.mark_announced("jv4.7.11")
        self.assertEqual(self.starts().announced(), "jv4.7.11")


class StartupTurnTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(greeting_seeds, "hello_note", return_value="")
        self.note = patcher.start()
        self.addCleanup(patcher.stop)

    def test_plain_greeting(self):
        t = startup.startup_turn(15, 1, False, None, "jv4.4.0")
        self.assertTrue(t.startswith(
            "[presence] You just started up; Tudor is here, and it's afternoon."))
        self.assertIn("one short line", t)
        self.assertNotIn("started you today", t)
        self.assertNotIn("updated", t)
        self.assertIn("Don't call him by name.", t)  # Tudor: "less name calling, more sir/boss"

    def test_count_line(self):
        t = startup.startup_turn(20, 3, True, None, "jv4.4.0")
        self.assertIn("This is the third time he's started you today", t)
        self.assertIn("11th time", startup.startup_turn(20, 11, True, None, "jv4.4.0"))
        self.assertNotIn("started you today", startup.startup_turn(20, 3, False, None, "jv4.4.0"))

    def test_news(self):
        t = startup.startup_turn(9, 1, False, "jv4.4.0:\n- a", "jv4.4.0")
        self.assertIn("two or three short lines", t)
        self.assertNotIn("one short line", t)
        self.assertIn("You were just updated to jv4.4.0.", t)
        self.assertTrue(t.rstrip().endswith("jv4.4.0:\n- a"))

    def test_count_before_news(self):
        t = startup.startup_turn(20, 4, True, "jv4.4.0:\n- a", "jv4.4.0")
        self.assertLess(t.index("fourth time"), t.index("just updated"))

    def test_seed_is_its_own_paragraph(self):
        self.note.return_value = greeting_seeds.note("Fifi passed her health check")
        t = startup.startup_turn(9, 1, False, None, "jv4.4.0")
        body, note = greeting_seeds.split_note(t)
        self.assertIn("Fifi passed", note)
        self.assertNotIn("Fifi passed", body)

    def test_seed_comes_after_the_news(self):
        self.note.return_value = greeting_seeds.note("Fifi passed her health check")
        body, note = greeting_seeds.split_note(
            startup.startup_turn(9, 1, False, "jv4.4.0:\n- a", "jv4.4.0"))
        self.assertIn("- a", body)
        self.assertIn("Fifi passed", note)


class SeveralUpdatesTests(unittest.TestCase):
    def test_several_versions_ask_for_the_main_ones(self):
        # mock-main QA 12 Dec: given all of 4.4's news, 6 of 6 greetings told only jv4.4.3's
        news = "jv4.4.0:\n- a\n\njv4.4.1:\n- b"
        text = startup.startup_turn(10, 1, False, news, "jv4.4.1")
        self.assertIn("several updates", text)
        self.assertNotIn("several updates", startup.startup_turn(10, 1, False, "jv4.4.1:\n- b",
                                                                 "jv4.4.1"))


class ShouldMarkTests(unittest.TestCase):
    """The news counts as told only if the greeting was actually said (review: run_turn never
    raises, an LLM error rolls back and leaves no reply, and the news was lost for good)."""

    def test_said_with_a_reply_and_news_marks(self):
        self.assertTrue(startup.should_mark(True, "[happy] Morning, sir. I'm on jv4.4.0 now.", "n"))

    def test_an_llm_error_does_not(self):
        self.assertFalse(startup.should_mark(True, "", "n"))

    def test_dropped_as_stale_does_not(self):
        self.assertFalse(startup.should_mark(False, "", "n"))

    def test_no_news_has_nothing_to_mark(self):
        self.assertFalse(startup.should_mark(True, "[happy] Morning, sir.", None))

    def test_main_marks_through_it_with_the_reply(self):
        import inspect

        import main
        self.assertIn("startup.should_mark(said, agent.last_reply()", inspect.getsource(main.main))


class WiringTests(unittest.TestCase):
    def test_main_review_fixes_for_self_started_turns(self):
        # 4.4 PR 3 review: a failed turn isn't "said"; any said line pushes the openers back;
        # his answer to a talk-only line needs no "Appy" while music plays; his own stop isn't
        # an event
        import inspect

        import main
        src = inspect.getsource(main.main)
        self.assertIn("said = agent.last_turn_ok", src)
        self.assertIn("presence.appy_spoke(source)", src)
        self.assertIn("if source in TALK_ONLY:  # HEARING-WORKAROUND(respeaker)", src)
        self.assertIn(".music(own or riffs, by_him=", src)

    def test_main_wires_loose_ends(self):
        # 4.4 PR 4: the Mac's loose ends are an opener kind, and his answer gets their hint
        import inspect

        import main
        src = inspect.getsource(main.main)
        self.assertIn("opener_topics.build(seeds, desk_view, desk_client, memory.context if memory", src)
        # and what's settled is no greeting seed either
        self.assertIn("settled=lambda: opener_topics.settled_keys(desk_client))", src)
        self.assertIn("presence.set_topics(topics, loose, opener_topics.Answered(seeds))", src)
        self.assertIn("loose.replied(user_input) if loose else", src)

    def test_main_tells_when_an_opener_was_answered(self):
        import inspect

        import main
        src = inspect.getsource(main.main)
        # a line of Appy's own in between: before remark_result says the next opener was said
        between = src.index("presence.turn_answered(source, ())")
        self.assertLess(src.index("said = agent.last_turn_ok"), between)
        self.assertLess(between, src.index("presence.remark_result(said, agent.last_reply()"))
        self.assertIn('presence.turn_answered("bye", ())', src)
        # his turn: only one that didn't fail, with the tool code forced, called or not
        self.assertIn("if agent.last_turn_ok:  # a failed one was rolled back: his next try counts\n"
                      "                    presence.turn_answered(source, agent.last_turn_tools | "
                      "({force.name} if force else set()),\n"
                      "                                           "
                      "turn_times[\"user\"] if said_at is None else said_at)", src)
        # typed while the opener was being made or said, handled after it: when it was typed
        self.assertIn('turn_queue.put(("text", text, time.monotonic()))', src)
        self.assertIn("said_at = heard_at if began is None else began", src)
        # done in code, or for a robot: a command
        self.assertEqual(src.count("presence.not_an_answer()"), 3)  # "that was a bug" too

    def test_main_sends_the_release_notes_in_the_background(self):
        import inspect

        import main
        src = inspect.getsource(main.main)
        self.assertIn("if starts and desk_client:", src)  # a dev run's notes aren't released yet
        self.assertIn("threading.Thread(target=startup.send_releases, args=(desk_client, version),\n"
                      "                         daemon=True).start()", src)

    def test_main_reports_an_alarm_said_only_with_a_reply(self):
        import inspect

        import main
        self.assertIn("alarms.result(said and bool(agent.last_reply()))",
                      inspect.getsource(main.main))

    def test_an_alarm_is_never_stale(self):
        import main
        self.assertFalse(main.self_started_is_stale("alarm", 0, 10, 100))  # spoke, and waited
        self.assertTrue(main.self_started_is_stale("remark", 0, 10, 100))
        self.assertTrue(main.self_started_is_stale("startup", 0, 0, 100))  # waited too long

    def test_version_line(self):
        self.assertEqual(startup.version_line("jv4.4.0"), "You are Appy, version jv4.4.0.")
        self.assertEqual(startup.version_line(None), "")

    def test_startup_is_a_talk_only_self_started_source(self):
        import main
        self.assertIn("startup", main.SELF_STARTED)
        self.assertIn("startup", main.TALK_ONLY)

    def test_proactive_is_a_talk_only_self_started_source(self):
        import main
        self.assertIn("proactive", main.SELF_STARTED)
        self.assertIn("proactive", main.TALK_ONLY)
        self.assertTrue(main.self_started_is_stale("proactive", 0, 10, 100))

    def test_openers_are_wired_in(self):
        import inspect

        import main
        source = inspect.getsource(main.main)
        for wiring in ("presence.heard_speech(", "presence.set_topics(", '["hub"].music(',
                       "presence.devices(", "set_usb_things(", "opener_topics.build("):
            self.assertIn(wiring, source)
        # a proactive line is reported back like a remark, with what Appy said
        self.assertIn('if source in REMARK_LIKE:', source)
        self.assertEqual(main.REMARK_LIKE, ("remark", "proactive"))


class SendReleasesTests(unittest.TestCase):
    """The release notes go to the Mac at start; nothing about it may show or fail."""

    TEXT = "# What's new\n\n## jv1.2.0\n- A secret-looking line.\n"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.desk = mock.Mock()
        self.desk.send_releases.return_value = {"stored": True}

    def send(self, version="jv1.2.0"):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            startup.send_releases(self.desk, version, self.root)
        self.assertNotIn("secret-looking", out.getvalue())
        return out.getvalue()

    def test_sends_the_file_and_its_version(self):
        (self.root / "WHATS_NEW.md").write_text(self.TEXT, encoding="utf-8")
        self.assertIn("jv1.2.0", self.send())
        self.desk.send_releases.assert_called_once_with("jv1.2.0", self.TEXT)
        self.desk.send_releases.return_value = {"stored": False, "version": "jv1.2.0"}
        self.assertEqual(self.send(), "")  # it had them: nothing to say
        self.desk.send_releases.return_value = {"stored": False, "version": "jv1.3.0"}
        said = self.send()                 # a renumbering shows
        self.assertIn("jv1.3.0", said)
        self.assertIn("jv1.2.0", said)

    def test_the_mac_reads_versions_and_headings_the_same(self):
        # appy_memory is deployed without startup.py, so it has its own
        from appy_memory import threads as th
        for v in ("jv1.2.3", "jv1.10", " jv1.2.3\n", "jv2", "", None, "1.2.3", "jv", "jv1.", "jv1.x", "JV1.2"):
            self.assertEqual(th.parse_version(v), startup.parse_version(v), v)
        text = ("# What's new\n\nIntro.\n\n## jv1.10.0\n- One.\n\n##  jv1.9.0  \n- Two.\n"
                "## Notes\n- Not a release.\n### jv1.8.0\n- No.\n##jv1.7.0\n- No.\n## jv1.6.0 beta\n- No.\n  ## jv1.5.0\n- No.\n")
        for sample in (text, (startup.ROOT / "WHATS_NEW.md").read_text(encoding="utf-8")):
            (self.root / "WHATS_NEW.md").write_text(sample, encoding="utf-8")
            theirs = {v for v in startup.whats_new(self.root) if startup.parse_version(v)}
            self.assertEqual({v for v, _ in th.parse_releases(sample)}, theirs)

    def test_nothing_to_send(self):
        self.send()          # no file
        (self.root / "WHATS_NEW.md").write_text(self.TEXT, encoding="utf-8")
        self.send(None)      # no version
        self.desk.send_releases.assert_not_called()

    def test_the_mac_away_or_a_crash_never_raises(self):
        (self.root / "WHATS_NEW.md").write_text(self.TEXT, encoding="utf-8")
        self.desk.send_releases.return_value = None
        self.assertIn("next start", self.send())
        self.desk.send_releases.side_effect = RuntimeError(self.TEXT)
        self.assertIn("RuntimeError", self.send())


if __name__ == "__main__":
    unittest.main()
