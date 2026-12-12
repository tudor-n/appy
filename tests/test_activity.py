"""The activity model (activity.py): what Tudor is in, Claude Code, today's time, privacy.
Fake process trees and a fake clock; never the real /proc, bus or KWin."""
import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

import activity
from tests.fakes import capture_stdout

# Wall clock: 12 Dec 2026, 14:00 local
T0 = datetime(2026, 12, 12, 14, 0).timestamp()


def win(wid, cls, pid, caption="", df=None, output="eDP-1", normal=True):
    return {"id": wid, "cls": cls, "df": cls if df is None else df, "caption": caption, "pid": pid,
            "output": output, "normal": normal, "closeable": True}


KONSOLE = win("{k1}", "org.kde.konsole", 100, "appy : claude — Konsole")
KONSOLE2 = win("{k2}", "org.kde.konsole", 200, "RobotArmControl : claude — Konsole", output="HDMI-A-3")
FIREFOX = win("{f1}", "firefox", 300, "Secret project — Mozilla Firefox")
SCREENS = [{"name": "eDP-1", "x": 0, "y": 216, "w": 1536, "h": 864, "scale": 1.25},
           {"name": "HDMI-A-3", "x": 1536, "y": 0, "w": 1920, "h": 1080, "scale": 1}]

# pid -> (ppid, comm): konsole 100 -> bash 101 -> claude 102 (cwd /x/appy);
# konsole 200 -> bash 201 -> claude 202 (/x/RobotArmControl)
PROCS = {100: (1, "konsole"), 101: (100, "bash"), 102: (101, "claude"),
         200: (1, "konsole"), 201: (200, "bash"), 202: (201, "claude"), 300: (1, "firefox")}
CWDS = {102: "/x/appy", 202: "/x/RobotArmControl"}


class Base(unittest.TestCase):
    def setUp(self):
        capture_stdout(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.now = [T0]
        self.procs = dict(PROCS)
        self.cwds = dict(CWDS)
        self.counting = [True]

    def make(self, **kw):
        kw.setdefault("entries", lambda df: {"dev.dummy.desktop": "DUMMY"}.get(df))
        return activity.Activity(self.root, clock=lambda: self.now[0], procs=lambda: self.procs,
                                 cwd_of=self.cwds.get, project_of=lambda cwd: Path(cwd).name,
                                 counting=lambda: self.counting[0], **kw)

    def hello(self, a, active=KONSOLE, windows=(KONSOLE, KONSOLE2, FIREFOX)):
        a.event({"kind": "hello", "windows": list(windows), "active": active, "screens": SCREENS})

    def later(self, a, seconds, ticks=True):
        """Move the clock on, ticking every 30 s as the watcher's thread does."""
        while seconds > 0:
            step = min(30, seconds)
            self.now[0] += step
            seconds -= step
            if ticks:
                a.tick()


class FriendlyTests(Base):
    def test_names(self):
        a = self.make()
        self.assertEqual(a.friendly("org.kde.konsole", "org.kde.konsole"), "the terminal")
        self.assertEqual(a.friendly("bambu-studio", ""), "Bambu Studio")
        self.assertEqual(a.friendly("dev.dummy.desktop", "dev.dummy.desktop"), "Dummy's app")
        self.assertEqual(a.friendly("some.Thing", "some.thing"), "Thing")
        b = self.make(entries=lambda df: "Kalk" if df == "org.kde.kalk" else None)
        self.assertEqual(b.friendly("org.kde.kalk", "org.kde.kalk"), "Kalk")

    def test_kicads_editors_are_kicad(self):
        # review (4.5 PR 5): opening the PCB editor on its own should count as KiCad
        a = self.make()
        for cls, df in (("pcbnew", ""), ("org.kicad.pcbnew", "org.kicad.pcbnew"),
                        ("eeschema", ""), ("", "org.kicad.eeschema"), ("gerbview", ""),
                        ("pcb_calculator", ""), ("pl_editor", ""), ("org.kicad.kicad", "")):
            self.assertEqual(a.friendly(cls, df), "KiCad", (cls, df))


class CurrentTests(Base):
    def test_claude_code_in_the_terminal(self):
        a = self.make()
        self.hello(a)
        cur = a.current()
        self.assertEqual(cur["app"], "the terminal")
        self.assertTrue(cur["claude"])
        self.assertEqual(cur["project"], "appy")
        self.assertIn("Claude Code on appy", a.hint())
        self.later(a, 40 * 60)
        self.assertIn("Claude Code on appy, 40 min", a.hint())
        self.later(a, 40 * 60)
        self.assertIn("1 h 20 min", a.hint())
        self.assertEqual(a.active_output(), "eDP-1")
        self.assertEqual(a.screens(), SCREENS)

    def test_claude_started_after_the_window_is_found_on_a_tick(self):
        del self.procs[102]
        a = self.make()
        self.hello(a)
        self.assertFalse(a.current()["claude"])
        self.assertIn("the terminal", a.hint())
        self.procs[102] = (101, "claude")
        a.tick()
        self.assertTrue(a.current()["claude"])

    def test_events_before_hello(self):
        a = self.make()
        a.event({"kind": "activated", "window": KONSOLE2})
        self.assertEqual(a.current()["project"], "RobotArmControl")
        self.assertEqual(a.active_output(), "HDMI-A-3")
        a.event({"kind": "activated", "window": win("{p}", "plasmashell", 50, normal=False)})  # a panel
        self.assertEqual(a.current()["project"], "RobotArmControl")

    def test_the_overlay_and_panels_dont_change_the_current_app(self):
        a = self.make()
        self.hello(a)
        a.event({"kind": "activated", "window": win("{o}", "dev.appy.overlay", 900, normal=False)})
        a.event({"kind": "activated", "window": win("{o2}", "dev.appy.overlay", 900)})
        self.assertEqual(a.current()["app"], "the terminal")
        self.assertNotIn("{o2}", [w["id"] for w in a.windows()])

    # Review finding 6: a closed window, or nothing active, isn't still "VS Code, 40 min"
    def test_closing_the_current_window_clears_it(self):
        a = self.make()
        vscode = win("{v}", "code", 400, "x - Visual Studio Code")
        self.hello(a, active=vscode, windows=(vscode, FIREFOX))
        self.later(a, 30)
        a.event({"kind": "removed", "window": vscode})
        self.later(a, 2400)
        self.assertIsNone(a.current())
        self.assertEqual(a.hint(), "")
        self.assertAlmostEqual(a.today()["apps"]["VS Code"], 30, delta=1)
        self.assertNotIn("{v}", [w["id"] for w in a.windows()])
        self.assertFalse(any(w["active"] for w in a.windows()))

    def test_closing_another_window_keeps_the_current_one(self):
        a = self.make()
        self.hello(a)
        a.event({"kind": "removed", "window": FIREFOX})
        self.assertEqual(a.current()["app"], "the terminal")

    def test_nothing_active_or_the_bare_desktop_clears_it(self):
        desktop = {**win("{d}", "plasmashell", 50, normal=False), "desktop": True}
        for gone in (None, desktop):
            a = self.make()
            self.hello(a)
            self.later(a, 60)
            a.event({"kind": "activated", "window": gone})
            self.later(a, 600)
            self.assertIsNone(a.current(), gone)
            self.assertEqual(a.hint(), "", gone)
            self.assertAlmostEqual(a.today()["apps"]["the terminal"], 60, delta=1)

    def test_a_moment_on_the_desktop_keeps_the_stretch_and_counts_the_switch(self):
        a = self.make()
        self.hello(a)
        self.later(a, 1800)
        a.event({"kind": "activated", "window": None})
        self.later(a, 30)
        a.event({"kind": "activated", "window": KONSOLE})
        self.assertGreaterEqual(a.stretch()[1], 1830)
        a.event({"kind": "activated", "window": None})
        a.event({"kind": "activated", "window": FIREFOX})
        self.assertEqual(a.today()["switches"], 1)

    def test_no_hint_before_anything_is_known(self):
        self.assertEqual(self.make().hint(), "")


class PrivacyTests(Base):
    def test_browser_titles_are_never_kept(self):
        a = self.make()
        self.hello(a)
        a.event({"kind": "activated", "window": FIREFOX})
        a.event({"kind": "caption", "window": {**FIREFOX, "caption": "Another secret"}})
        self.assertEqual(a.current()["app"], "Firefox")
        listed = {w["id"]: w for w in a.windows()}
        self.assertEqual(listed["{f1}"]["caption"], "")
        self.assertNotIn("secret", json.dumps(a.current()).lower())
        self.assertNotIn("secret", a.hint().lower())

    def test_messenger_titles_are_never_kept(self):
        a = self.make()
        a.event({"kind": "added", "window": win("{z}", "com.rtosta.zapzap", 401, "Mum")})
        self.assertEqual(a.windows()[0]["caption"], "")

    def test_private_windows_and_password_managers_are_dropped(self):
        for w in (win("{p}", "firefox", 301, "Mozilla Firefox Private Browsing"),
                  win("{p}", "google-chrome", 302, "New Tab - Google Chrome (Incognito)"),
                  win("{p}", "org.keepassxc.KeePassXC", 303, "Passwords.kdbx")):
            a = self.make()
            self.hello(a)
            self.later(a, 60)
            a.event({"kind": "activated", "window": w})
            self.assertIsNone(a.current(), w)
            self.assertEqual(a.hint(), "")
            self.assertNotIn("{p}", [x["id"] for x in a.windows()])
            self.later(a, 600)
            a.save()
            data = json.loads((self.root / "2026-12-12.json").read_text())
            self.assertEqual(set(data["apps"]), {"the terminal"}, w)
            self.assertNotIn("Passwords", json.dumps(data))
            (self.root / "2026-12-12.json").unlink()

    def test_a_window_turning_private_is_dropped(self):
        a = self.make()
        self.hello(a)
        a.event({"kind": "activated", "window": FIREFOX})
        a.event({"kind": "caption", "window": {**FIREFOX, "caption": "x — Private Browsing"}})
        self.assertIsNone(a.current())
        self.assertNotIn("{f1}", [x["id"] for x in a.windows()])

    def test_the_private_list(self):
        a = self.make(private="Discord, zapzap")
        self.hello(a)
        for w in (win("{d}", "discord", 400, "#general"), win("{z}", "com.rtosta.zapzap", 401, "Mum")):
            a.event({"kind": "added", "window": w})
            a.event({"kind": "activated", "window": w})
            self.assertIsNone(a.current())
            self.assertNotIn(w["id"], [x["id"] for x in a.windows()])


class TimeTests(Base):
    def test_todays_totals(self):
        a = self.make()
        self.hello(a)
        self.later(a, 600)
        a.event({"kind": "activated", "window": FIREFOX})
        self.later(a, 300)
        a.save()
        data = json.loads((self.root / "2026-12-12.json").read_text())
        self.assertAlmostEqual(data["apps"]["the terminal"], 600, delta=1)
        self.assertAlmostEqual(data["apps"]["Firefox"], 300, delta=1)
        self.assertAlmostEqual(data["projects"]["appy"], 600, delta=1)
        self.assertEqual(data["switches"], 1)
        # a new Activity (Appy restarted) carries on with today's totals
        b = self.make()
        self.hello(b, active=FIREFOX)
        self.later(b, 60)
        b.save()
        data = json.loads((self.root / "2026-12-12.json").read_text())
        self.assertAlmostEqual(data["apps"]["Firefox"], 360, delta=1)

    def test_nothing_counts_while_hes_away(self):
        a = self.make()
        self.hello(a)
        self.counting[0] = False
        self.later(a, 600)
        a.save()
        data = json.loads((self.root / "2026-12-12.json").read_text())
        self.assertEqual(data["apps"].get("the terminal", 0), 0)

    def test_a_suspend_gap_isnt_counted(self):
        a = self.make()
        self.hello(a)
        self.later(a, 3 * 3600, ticks=False)  # asleep: no ticks
        a.tick()
        a.save()
        data = json.loads((self.root / "2026-12-12.json").read_text())
        self.assertLess(data["apps"].get("the terminal", 0), 120)

    def test_the_day_starts_at_five(self):
        self.now[0] = datetime(2026, 12, 13, 2, 0).timestamp()
        a = self.make()
        self.hello(a)
        self.later(a, 120)
        a.save()
        self.assertTrue((self.root / "2026-12-12.json").exists())
        self.assertFalse((self.root / "2026-12-13.json").exists())

    def test_days_away(self):
        for day, projects in (("2026-12-01", {"dummy": 50}), ("2026-12-09", {"dummy": 10}),
                              ("2026-12-11", {"appy": 10})):
            (self.root / f"{day}.json").write_text(json.dumps({"date": day, "apps": {}, "projects": projects}))
        a = self.make()
        self.assertEqual(a.days_away("dummy", today=date(2026, 12, 12)), 3)
        self.assertEqual(a.days_away("appy", today=date(2026, 12, 12)), 1)
        self.assertIsNone(a.days_away("fifi", today=date(2026, 12, 12)))


class EventsTests(Base):
    def test_a_short_detour_keeps_the_stretch(self):
        a = self.make()
        self.hello(a)
        self.later(a, 1800)
        a.event({"kind": "activated", "window": FIREFOX})
        self.later(a, 60)
        a.event({"kind": "activated", "window": KONSOLE})
        place, seconds = a.stretch()
        self.assertEqual(place, "Claude Code on appy")
        self.assertGreaterEqual(seconds, 1860)
        a.event({"kind": "activated", "window": FIREFOX})
        self.later(a, 600)
        a.event({"kind": "activated", "window": KONSOLE})
        self.assertLess(a.stretch()[1], 60)

    def test_away_from_the_laptop_ends_the_stretch(self):
        # review (4.5 PR 5): 30 min on appy, out of the room an hour with the window still in
        # front, back: not "1 h 30 min straight"
        a = self.make()
        self.hello(a)
        self.later(a, 1800)
        self.counting[0] = False
        self.later(a, 3600)
        self.counting[0] = True
        self.later(a, 60)
        place, seconds = a.stretch()
        self.assertEqual(place, "Claude Code on appy")
        self.assertLessEqual(seconds, 90)
        self.assertNotRegex(a.hint(), r"\d h")

    def test_a_short_absence_keeps_the_stretch(self):
        a = self.make()
        self.hello(a)
        self.later(a, 1800)
        self.counting[0] = False
        self.later(a, 90)
        self.counting[0] = True
        self.later(a, 30)
        self.assertGreaterEqual(a.stretch()[1], 1900)

    def test_a_suspend_ends_the_stretch(self):
        # review (4.5 PR 5): an overnight suspend isn't "10 h straight"
        a = self.make()
        self.hello(a)
        self.later(a, 1800)
        self.later(a, 10 * 3600, ticks=False)  # asleep: no ticks
        self.later(a, 60)
        self.assertLessEqual(a.stretch()[1], 90)

    def test_a_new_project_in_the_same_window_is_a_new_stretch(self):
        # review (4.5 PR 5): a Konsole tab switch only changes the caption; the tick finds the
        # other Claude, and the stretch has to follow, or "Claude Code on fifi" got appy's time
        a = self.make()
        self.hello(a)
        self.later(a, 40 * 60)
        self.cwds[102] = "/x/fifi"
        self.later(a, 60)
        place, seconds = a.stretch()
        self.assertEqual(place, "Claude Code on fifi")
        self.assertLessEqual(seconds, 60)
        now = a.on_screen()
        self.assertEqual((now["place"], now["current"]["project"]), ("Claude Code on fifi", "fifi"))
        self.assertAlmostEqual(now["seconds"], seconds)
        self.assertLessEqual(now["total"], 60)          # fifi's time today, not appy's
        self.assertAlmostEqual(a.today()["projects"]["appy"], 40 * 60, delta=31)

    def test_claude_starting_in_the_terminal_moves_the_stretch(self):
        del self.procs[102]
        a = self.make()
        self.hello(a)
        self.later(a, 600)
        self.assertEqual(a.stretch()[0], "the terminal")
        self.procs[102] = (101, "claude")
        self.later(a, 30)
        self.assertEqual(a.stretch()[0], "Claude Code on appy")
        self.assertEqual(a.on_screen()["place"], "Claude Code on appy")

    def test_on_screen(self):
        a = self.make()
        self.assertIsNone(a.on_screen())
        self.hello(a, active=FIREFOX)
        self.later(a, 300)
        now = a.on_screen()
        self.assertEqual((now["place"], now["current"]["app"]), ("Firefox", "Firefox"))
        self.assertAlmostEqual(now["seconds"], 300)
        self.assertAlmostEqual(now["total"], 300, delta=1)

    def test_opened_and_switch_events(self):
        a = self.make()
        got = []
        a.subscribe(lambda kind, data: got.append((kind, data)))
        self.hello(a)
        self.assertEqual([k for k, _ in got if k == "opened"], [])  # what was open at the start
        bambu = win("{b}", "bambu-studio", 500, "Bambu Studio", df="com.bambulab.BambuStudio")
        a.event({"kind": "added", "window": bambu})
        a.event({"kind": "added", "window": win("{b2}", "bambu-studio", 500, "Prefs")})
        self.assertEqual([d["app"] for k, d in got if k == "opened"], ["Bambu Studio"])
        self.assertEqual([n for _, n in a.recent_opened()], ["Bambu Studio"])
        a.event({"kind": "activated", "window": bambu})
        self.assertIn(("switch", {"place": "Bambu Studio", "from": "Claude Code on appy"}), got)
        a.event({"kind": "removed", "window": bambu})
        self.assertNotIn("{b}", [w["id"] for w in a.windows()])

    def test_a_failing_listener_doesnt_break_events(self):
        a = self.make()
        a.subscribe(lambda kind, data: 1 / 0)
        self.hello(a)
        a.event({"kind": "activated", "window": FIREFOX})
        self.assertEqual(a.current()["app"], "Firefox")


class LookingAtTests(Base):
    def test_by_pid(self):
        a = self.make()
        self.hello(a)
        self.assertTrue(a.is_looking_at(pid=102))
        self.assertFalse(a.is_looking_at(pid=202))
        a.event({"kind": "activated", "window": KONSOLE2})
        self.assertTrue(a.is_looking_at(pid=202))
        a.event({"kind": "activated", "window": FIREFOX})
        self.assertFalse(a.is_looking_at(pid=202))

    def test_by_cwd(self):
        a = self.make()
        self.hello(a)
        self.assertTrue(a.is_looking_at(cwd="/x/appy"))
        self.assertTrue(a.is_looking_at(cwd="/x/appy/tests"))  # Claude cd'd into a folder
        self.assertFalse(a.is_looking_at(cwd="/x/RobotArmControl"))
        self.assertFalse(a.is_looking_at())

    def test_two_sessions_in_one_window_the_caption_decides(self):
        self.procs.update({103: (100, "bash"), 104: (103, "claude")})
        self.cwds[104] = "/x/RobotArmControl"
        a = self.make()
        self.hello(a, active=KONSOLE)  # caption "appy : claude": the appy tab is in front
        self.assertTrue(a.is_looking_at(cwd="/x/appy"))
        self.assertFalse(a.is_looking_at(cwd="/x/RobotArmControl"))
        self.assertEqual(a.current()["project"], "appy")

    def test_nothing_active(self):
        self.assertFalse(self.make().is_looking_at(cwd="/x/appy", pid=102))


class BuildTests(unittest.TestCase):
    def test_off(self):
        capture_stdout(self)
        self.assertIsNone(activity.build(env={"APPY_ACTIVITY": "0"}))

    def test_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = activity.build(env={"APPY_ACTIVITY_PRIVATE": "discord"}, root=Path(tmp))
            self.assertIsInstance(a, activity.Activity)
            self.assertTrue(a.is_private({"cls": "discord", "df": "", "caption": ""}))


if __name__ == "__main__":
    unittest.main()


class StartTests(Base):
    class Service:
        def __init__(self, ok=True):
            self.ok, self.stopped = ok, False

        def start(self):
            return self.ok

        def stop(self):
            self.stopped = True

    class Scripts:
        def __init__(self, fail=False, run_fails=False):
            self.fail, self.run_fails, self.ran, self.unloaded = fail, run_fails, [], []

        def load(self, path, name):
            if self.fail:
                raise OSError("no KWin")
            return 5

        def run(self, script_id):
            if self.run_fails:
                raise OSError("run failed")
            self.ran.append(script_id)

        def unload(self, name):
            self.unloaded.append(name)
            return True

    def test_starts_and_stops_cleanly(self):
        a, scripts, service = self.make(), self.Scripts(), self.Service()
        self.assertTrue(a.start(scripts=scripts, service=service))
        self.assertEqual(scripts.ran, [5])
        self.assertTrue(a.watching)
        a.stop()
        self.assertEqual(scripts.unloaded, ["appy-activity"])
        self.assertTrue(service.stopped)

    def test_a_taken_name_means_no_watcher(self):
        a = self.make()
        self.assertFalse(a.start(scripts=self.Scripts(), service=self.Service(ok=False)))
        self.assertFalse(a.watching)

    def test_kwin_failing_lets_go_of_the_name(self):
        a, service = self.make(), self.Service()
        self.assertFalse(a.start(scripts=self.Scripts(fail=True), service=service))
        self.assertTrue(service.stopped)
        self.assertFalse(a.watching)

    # Review finding 7: a script loaded but not run isn't left in KWin
    def test_a_script_that_wont_run_is_unloaded(self):
        a, scripts, service = self.make(), self.Scripts(run_fails=True), self.Service()
        self.assertFalse(a.start(scripts=scripts, service=service))
        self.assertEqual(scripts.unloaded, ["appy-activity"])
        self.assertTrue(service.stopped)
        self.assertFalse(a.watching)

    def test_done_events(self):
        a = self.make()
        a.event({"kind": "done", "action": "close", "found": 1})
        self.assertEqual(a.wait_done("close", timeout=0.1), 1)
        self.assertIsNone(a.wait_done("close", timeout=0.05))
