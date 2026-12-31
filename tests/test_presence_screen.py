import io
import unittest
from contextlib import redirect_stdout
from datetime import date

from presence import screen
from presence.screen import ScreenWatch, build, notable_apps
from tests.fakes import FakeActivity

DAY = date(2026, 12, 12)


class ScreenBase(unittest.TestCase):
    def setUp(self):
        self.t = 1000.0
        self.a = FakeActivity(lambda: self.t)
        self.used: dict = {}
        self.day = DAY
        self.w = ScreenWatch(self.a, fresh=lambda key: key not in self.used,
                             use=lambda key: self.used.setdefault(key, self.t),
                             today=lambda: self.day)

    def wait(self, seconds):
        self.t += seconds


class EventTests(ScreenBase):
    def test_stretch_after_90_min_once_per_stretch(self):
        self.a.show("the terminal", "appy", cls="org.kde.konsole")
        self.wait(89 * 60)
        self.assertIsNone(self.w.event())
        self.wait(60)
        ev = self.w.event()
        self.assertEqual(ev.kind, "stretch")
        self.assertIn("Claude Code on appy", ev.fact)
        self.assertIn("1 h 30 min", ev.fact)
        self.w.told(ev)
        self.wait(90 * 60)
        self.assertIsNone(self.w.event())               # once per stretch
        self.a.show("Firefox")
        self.wait(300)                                  # away long enough: that stretch is over
        self.assertIsNone(self.w.event())
        self.a.show("the terminal", "appy", cls="org.kde.konsole")
        self.wait(89 * 60)
        self.assertIsNone(self.w.event())
        self.wait(60)
        self.assertIsNone(self.w.event())               # a new stretch: once a day per place
        self.day = date(2026, 12, 13)
        self.assertEqual(self.w.event().kind, "stretch")  # the next day's

    def test_the_opener_and_the_stretch_line_keep_apart(self):
        # review (4.5 PR 5): the opener's "for the last 50 min", then the 90-min line minutes
        # later about the same place. The opener takes a place only under an hour in, so the
        # stretch line comes half an hour after it at the least; nothing comes after an event
        self.a.show("the terminal", "appy")
        self.wait(50 * 60)
        self.w.used(self.w.topic())
        self.assertIsNone(self.w.topic())               # once a day
        self.wait(40 * 60)
        ev = self.w.event()
        self.assertEqual((ev.kind, ev.place), ("stretch", "Claude Code on appy"))
        self.a.show("KiCad")
        self.wait(30 * 60)
        self.assertIsNotNone(self.w.topic())
        self.wait(30 * 60)
        self.assertIsNone(self.w.topic())               # an hour in: the stretch line's place
        self.wait(30 * 60)
        self.w.told(self.w.event())
        self.assertIsNone(self.w.topic())

    def test_a_detour_keeps_the_stretch_and_no_line_per_switch(self):
        self.a.show("the terminal", "appy")
        for _ in range(12):                             # 12 x (7 min + a 1-min detour)
            self.wait(7 * 60)
            self.a.show("Firefox")
            self.assertIsNone(self.w.event())
            self.wait(60)
            self.a.show("the terminal", "appy")
        self.assertEqual(self.w.event().kind, "stretch")  # 96 min, one stretch

    def test_only_time_at_the_desk_is_a_stretch(self):
        # review (4.5 PR 5): the laptop showed fifi through 30 min at the workbench; back at
        # the desk, that isn't "1 h 30 min straight"
        self.a.show("the terminal", "fifi")
        self.w.where("desk", self.t)
        self.wait(30 * 60)
        self.w.where("workbench", self.t)
        self.wait(60)
        self.w.where("desk", self.t)                    # a minute away: still the stretch
        self.wait(30 * 60)
        self.w.where("workbench", self.t)
        self.wait(30 * 60)
        self.w.where("desk", self.t)
        self.wait(59 * 60)
        self.w.where("desk", self.t)
        self.assertIn("for the last 59 min", self.w.topic().text)
        self.wait(60)
        self.w.where("desk", self.t)
        self.assertIsNone(self.w.event())               # 2 h 1 min on screen, 1 h at the desk
        self.wait(30 * 60)
        self.w.where("desk", self.t)
        self.assertIn("1 h 30 min", self.w.event().fact)

    def test_opened_notable_app_in_front(self):
        self.a.show("Bambu Studio", cls="bambu-studio", opened=True)
        self.wait(120)
        ev = self.w.event()
        self.assertEqual((ev.kind, ev.place), ("opened", "Bambu Studio"))
        self.assertIn("just opened Bambu Studio", ev.fact)
        self.w.told(ev)
        self.assertIsNone(self.w.event())
        self.a.show("the terminal")
        self.a.show("Bambu Studio", cls="bambu-studio", opened=True)  # again the same day
        self.assertIsNone(self.w.event())

    def test_opened_needs_it_in_front_and_notable_and_recent(self):
        self.a.show("KiCad", opened=True)
        self.a.show("the terminal")                     # KiCad behind
        self.assertIsNone(self.w.event())
        self.a.show("Firefox", opened=True)             # not notable
        self.assertIsNone(self.w.event())
        self.a.show("KiCad")
        self.wait(601)                                  # opened too long ago
        self.assertIsNone(self.w.event())

    def test_back_after_three_days_settled(self):
        self.a.days = {"fifi": 5, "appy": 2}
        self.a.show("the terminal", "fifi")
        self.wait(240)
        self.assertIsNone(self.w.event())               # a glance isn't coming back
        self.wait(60)
        ev = self.w.event()
        self.assertEqual(ev.kind, "back")
        self.assertIn("fifi", ev.fact)
        self.assertIn("5 days", ev.fact)
        self.w.told(ev)
        self.a.show("the terminal", "appy")
        self.wait(600)
        self.assertIsNone(self.w.event())               # 2 days: not "back"
        for _ in range(5):
            self.w.event()
        self.assertEqual(self.a.days_calls, ["fifi", "appy"])  # once per project per day

    def test_no_welcome_back_once_they_have_talked_while_he_was_on_it(self):
        # live, 31 Dec: "Welcome back to Claude Code", minutes after talking while on it
        self.a.days = {"appy": 4, "fifi": 5}
        self.w.talked()                                 # nothing on screen: nothing to remember
        self.a.show("the terminal", "fifi")
        self.wait(10)
        self.a.show("the terminal", "appy")
        self.wait(60)
        self.w.talked()
        self.wait(600)
        self.assertIsNone(self.w.event())
        again = ScreenWatch(self.a, fresh=lambda key: key not in self.used,
                            use=lambda key: self.used.setdefault(key, self.t), today=lambda: self.day)
        self.assertIsNone(again.event())                # nor after a restart
        self.a.show("the terminal", "fifi")             # another project: they haven't on that one
        self.wait(600)
        self.assertIn("fifi", self.w.event().fact)

    def test_never_seen_isnt_back(self):
        self.a.show("the terminal", "newthing")
        self.wait(600)
        self.assertIsNone(self.w.event())

    def test_messengers_say_nothing(self):
        self.a.show("Discord", cls="discord")
        self.wait(3 * 3600)
        self.assertIsNone(self.w.event())
        self.assertIsNone(self.w.topic())

    def test_notable_list_is_configurable(self):
        w = ScreenWatch(self.a, notable=("FreeCAD",), today=lambda: DAY)
        self.a.show("FreeCAD", opened=True)
        self.assertEqual(w.event().kind, "opened")
        self.a.show("Bambu Studio", opened=True)
        self.assertIsNone(w.event())


class DayBoundaryTests(ScreenBase):
    """Review (4.5 PR 5): the keys carry the day, which turns at 05:00; what was said at 04:57
    isn't said again at 05:01 about the same open or the same stretch."""

    def test_the_same_open_isnt_told_again_after_five(self):
        self.a.show("Bambu Studio", opened=True)
        self.w.told(self.w.event())
        self.wait(240)
        self.day = date(2026, 12, 13)
        self.assertIsNone(self.w.event())
        self.a.show("the terminal")
        self.wait(60)
        self.a.show("Bambu Studio", opened=True)         # opened again: a new open
        self.assertEqual(self.w.event().kind, "opened")

    def test_the_same_stretch_isnt_told_again_after_five(self):
        self.a.show("the terminal", "appy")
        self.wait(91 * 60)
        self.w.told(self.w.event())
        self.wait(240)
        self.day = date(2026, 12, 13)
        self.assertIsNone(self.w.event())
        self.assertIsNone(self.w.topic())
        self.a.show("Firefox")
        self.wait(300)                                  # that stretch is over
        self.a.show("the terminal", "appy")
        self.wait(20 * 60)
        self.assertIn("for the last 20 min", self.w.topic().text)

    def test_an_opener_about_a_stretch_isnt_followed_by_another_after_five(self):
        self.a.show("KiCad")
        self.wait(30 * 60)
        self.w.used(self.w.topic())
        self.day = date(2026, 12, 13)
        self.wait(60)
        self.assertIsNone(self.w.topic())


class TopicTests(ScreenBase):
    def test_screen_topic(self):
        self.a.show("the terminal", "appy")
        self.wait(300)
        self.assertIsNone(self.w.topic())               # not long enough to be "what he's on"
        self.wait(35 * 60)
        topic = self.w.topic()
        self.assertEqual(topic.kind, "screen")
        self.assertEqual(topic.text, "on the laptop, he's been in Claude Code on appy for the last 40 min")
        self.w.used(topic)
        self.assertIsNone(self.w.topic())               # once a day per place

    def test_today_total_when_its_the_bigger_fact(self):
        self.a.totals["projects"]["appy"] = 130 * 60
        self.a.show("the terminal", "appy")
        self.wait(40 * 60)
        self.assertEqual(self.w.topic().text,
                         "on the laptop, he's spent 2 h 10 min in Claude Code on appy today")
        self.a.totals["apps"]["KiCad"] = 50 * 60       # under an hour: the stretch
        self.a.show("KiCad")
        self.wait(20 * 60)
        self.assertEqual(self.w.topic().text, "on the laptop, he's been in KiCad for the last 20 min")

    def test_an_event_told_makes_the_places_topic_stale(self):
        self.a.show("Bambu Studio", opened=True)
        self.w.told(self.w.event())
        self.wait(20 * 60)
        self.assertIsNone(self.w.topic())

    def test_cooldown_keys_are_dated_and_shared(self):
        self.a.days = {"fifi": 4}
        self.used["screen-back:2026-12-12:fifi"] = 0.0  # said before a restart today
        self.a.show("the terminal", "fifi")
        self.wait(600)
        self.assertIsNone(self.w.event())
        self.used.clear()
        ev = self.w.event()
        self.assertEqual(ev.keys, ("screen-back:2026-12-12:fifi",
                                   "screen:2026-12-12:Claude Code on fifi"))
        self.w.told(ev)
        self.assertEqual(set(self.used), set(ev.keys))

    def test_without_shared_cooldown_it_keeps_its_own(self):
        w = ScreenWatch(self.a, today=lambda: DAY)
        self.a.show("the terminal", "appy")
        self.wait(20 * 60)
        w.used(w.topic())
        self.assertIsNone(w.topic())


class RealActivityTests(unittest.TestCase):
    """With activity.Activity itself (review, 4.5 PR 5): the place and today's total come from
    one reading."""

    def test_a_tab_switch_to_another_project_isnt_given_the_old_ones_time(self):
        import tempfile

        from activity import Activity
        t = [1_800_000_000.0]
        project = ["appy"]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        a = Activity(tmp.name, clock=lambda: t[0],
                     procs=lambda: {100: (1, "konsole"), 200: (100, "claude")},
                     cwd_of=lambda pid: "/x", project_of=lambda cwd: project[0])
        a.event({"kind": "hello", "windows": [], "active": {
            "id": "w1", "cls": "org.kde.konsole", "df": "org.kde.konsole", "caption": "appy",
            "pid": 100}})
        w = ScreenWatch(a, today=lambda: DAY)
        for _ in range(80):                             # 40 min on appy
            t[0] += 30
            a.tick()
        project[0] = "fifi"                             # a Konsole tab switch
        for _ in range(80):                             # 40 min on fifi
            t[0] += 30
            a.tick()
        topic = w.topic()
        self.assertIn("Claude Code on fifi", topic.text)
        self.assertNotIn("today", topic.text)           # fifi has 40 min, not appy's 1 h 20
        self.assertRegex(topic.text, r"for the last (39|40) min$")  # within a tick
        t[0] += 60 * 60
        a.tick()
        self.assertIsNone(w.event())                    # 1 h 40 min, not 2 h 20 min


class BuildTests(unittest.TestCase):
    def test_build_switches(self):
        a = FakeActivity(lambda: 0.0)
        with redirect_stdout(io.StringIO()):
            self.assertIsNone(build(None, env={}))
            self.assertIsNone(build(a, env={"APPY_SCREEN_REMARKS": "0"}))
            self.assertIsNone(build(a, env={"APPY_OPENERS": "0"}))
            w = build(a, env={"APPY_SCREEN_APPS": "KiCad, FreeCAD"})
        self.assertIsInstance(w, ScreenWatch)
        self.assertEqual(w.notable, ("KiCad", "FreeCAD"))

    def test_notable_apps(self):
        self.assertEqual(notable_apps(""), screen.NOTABLE)
        self.assertEqual(notable_apps(" KiCad ,, FreeCAD"), ("KiCad", "FreeCAD"))
        for off in ("none", "None", "-", " - ", "0", "off"):  # review: a way to have none
            self.assertEqual(notable_apps(off), (), off)

    def test_no_notable_apps_no_opened_lines(self):
        t = [0.0]
        a = FakeActivity(lambda: t[0])
        with redirect_stdout(io.StringIO()):
            w = build(a, env={"APPY_SCREEN_APPS": "none"})
        a.show("Bambu Studio", opened=True)
        self.assertIsNone(w.event())
        t[0] += 91 * 60
        self.assertEqual(w.event().kind, "stretch")     # the rest still on
        self.assertEqual(screen.NOTABLE, ("Bambu Studio", "KiCad", "Dummy's app"))


if __name__ == "__main__":
    unittest.main()


class DetourAfterToldTests(ScreenBase):
    def test_a_detour_after_the_stretch_line_doesnt_say_it_again(self):
        # the simulated afternoon: each Firefox detour made the stretch line come again
        self.a.show("the terminal", "appy")
        self.wait(91 * 60)
        self.w.told(self.w.event())
        for _ in range(5):
            self.a.show("Firefox")
            self.assertIsNone(self.w.event())
            self.wait(60)
            self.a.show("the terminal", "appy")
            self.assertIsNone(self.w.event())
            self.wait(7 * 60)
