"""Opening, closing and listing apps (apps.py). Fake .desktop folders, a fake launcher, a fake
KWin; nothing real is opened or closed."""
import json
import tempfile
import unittest
from pathlib import Path

import apps
from tests.fakes import capture_stdout

ENTRIES = {
    "com.bambulab.BambuStudio": "[Desktop Entry]\nType=Application\nName=BambuStudio\n"
                                "GenericName=3D Printing Software\nKeywords=3D;Printing;Slicer;gcode;\n"
                                "StartupWMClass=bambu-studio\n",
    "org.kde.konsole": "[Desktop Entry]\nType=Application\nName=Konsole\nName[de]=Konsole DE\n"
                       "GenericName=Terminal\nKeywords=terminal;console;shell;\n"
                       "[Desktop Action NewWindow]\nName=Open a New Window\n",
    "xterm": "[Desktop Entry]\nType=Application\nName=XTerm\nGenericName=Terminal\n",
    "firefox": "[Desktop Entry]\nType=Application\nName=Firefox\nGenericName=Web Browser\n"
               "Keywords=Internet;WWW;Browser;\n",
    "userapp-Firefox-U985Y3": "[Desktop Entry]\nType=Application\nName=Firefox\nNoDisplay=true\n",
    "org.kde.ktimer": "[Desktop Entry]\nType=Application\nName=KTimer\nGenericName=Countdown Launcher\n"
                      "Keywords=timer;countdown;\n",
    "dev.dummy.desktop": "[Desktop Entry]\nType=Application\nName=DUMMY\nGenericName=Robot arm\n",
    "a-link": "[Desktop Entry]\nType=Link\nName=Somewhere\n",
}


def win(wid, cls, pid, caption="", app=None, active=False, df=None):
    return {"id": wid, "cls": cls, "df": cls if df is None else df, "caption": caption, "pid": pid,
            "output": "eDP-1", "closeable": True, "app": app or cls, "active": active}


class FakeActivity:
    def __init__(self, windows=(), watching=True, found=1):
        self._windows, self.watching, self.found = list(windows), watching, found

    def windows(self):
        return [dict(w) for w in self._windows]

    def forget_done(self):
        pass

    def wait_done(self, action, timeout=2.0):
        return self.found


class FakeKWin:
    def __init__(self):
        self.ran = []

    def run_once(self, js, name, wait_s=1.0):
        self.ran.append((name, js))


def make_index(test):
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    folder = Path(tmp.name)
    for app_id, text in ENTRIES.items():
        (folder / f"{app_id}.desktop").write_text(text)
    return apps.AppIndex(dirs=[folder])


class ParseTests(unittest.TestCase):
    def test_entry_section_only(self):
        e = apps.parse_desktop(ENTRIES["org.kde.konsole"], "org.kde.konsole")
        self.assertEqual(e["name"], "Konsole")
        self.assertEqual(e["generic"], "Terminal")
        self.assertIn("shell", e["keywords"])

    def test_hidden_and_non_apps(self):
        self.assertIsNone(apps.parse_desktop(ENTRIES["userapp-Firefox-U985Y3"], "x"))
        self.assertIsNone(apps.parse_desktop(ENTRIES["a-link"], "x"))
        self.assertIsNone(apps.parse_desktop("[Desktop Entry]\nType=Application\nName=X\nHidden=true\n", "x"))


class FindTests(unittest.TestCase):
    def setUp(self):
        self.index = make_index(self)

    def best(self, name):
        entry, score, close = self.index.find(name)
        return entry and entry["id"]

    def test_names(self):
        for said, want in (("the slicer", "com.bambulab.BambuStudio"), ("bambu studio", "com.bambulab.BambuStudio"),
                           ("Bamboo Studio", "com.bambulab.BambuStudio"), ("bambu", "com.bambulab.BambuStudio"),
                           ("terminal", "org.kde.konsole"), ("the terminal", "org.kde.konsole"),
                           ("konsole", "org.kde.konsole"), ("a web browser", "firefox"),
                           ("Firefox", "firefox"), ("dummy's app", "dev.dummy.desktop")):
            self.assertEqual(self.best(said), want, said)

    def test_no_match_names_the_closest(self):
        entry, score, close = self.index.find("firefax browser thing zzz")
        entry, score, close = self.index.find("zzqx")
        self.assertIsNone(entry)
        self.assertLessEqual(len(close), 2)

    def test_confident_is_names_not_keywords(self):
        self.assertTrue(self.index.confident("the slicer"))
        self.assertTrue(self.index.confident("bambu studio"))
        self.assertFalse(self.index.confident("a timer"))
        self.assertFalse(self.index.confident("countdown"))
        self.assertFalse(self.index.confident("some music"))

    def test_name_for(self):
        self.assertEqual(self.index.name_for("com.bambulab.BambuStudio"), "BambuStudio")
        self.assertIsNone(self.index.name_for("nope"))


class AppsTests(unittest.TestCase):
    def setUp(self):
        capture_stdout(self)
        self.index = make_index(self)
        self.launched = []
        self.kwin = FakeKWin()

    def make(self, windows=(), watching=True, own=(), launch_ok=True, found=1):
        def launch(app_id):
            self.launched.append(app_id)
            return launch_ok
        self.activity = FakeActivity(windows, watching, found) if watching is not None else None
        return apps.Apps(self.index, activity=self.activity, kwin=self.kwin, launch=launch,
                         own_pids=lambda: set(own))

    def run_(self, a, action, name=""):
        return json.loads(a.run(action, name))

    def test_open(self):
        result = self.run_(self.make(), "open", "the slicer")
        self.assertEqual(self.launched, ["com.bambulab.BambuStudio"])
        self.assertEqual(result["opening"], "BambuStudio")

    def test_open_unknown(self):
        result = self.run_(self.make(), "open", "zzqx")
        self.assertIn("error", result)
        self.assertEqual(self.launched, [])

    def test_open_failing(self):
        self.assertIn("error", self.run_(self.make(launch_ok=False), "open", "firefox"))

    def test_open_what_is_open_brings_it_up(self):
        a = self.make([win("{b}", "bambu-studio", 50, "Untitled", app="Bambu Studio",
                           df="com.bambulab.BambuStudio")])
        result = self.run_(a, "open", "bambu studio")
        self.assertEqual(self.launched, [])
        self.assertEqual(self.kwin.ran[0][0], "appy-raise")
        self.assertIn('"{b}"', self.kwin.ran[0][1])
        self.assertIn("already_open", result)

    def test_close_one(self):
        a = self.make([win("{b}", "bambu-studio", 50, "Untitled", app="Bambu Studio",
                           df="com.bambulab.BambuStudio"),
                       win("{f}", "firefox", 60, "", app="Firefox", active=True)])
        result = self.run_(a, "close", "the slicer")
        self.assertEqual(result["closing"], "Bambu Studio")
        # QA 12 Dec: "restart it" closed the app and Appy said "it's back up": closing says it
        # isn't reopened, and how to restart
        self.assertIn("It isn't reopened", result["note"])
        self.assertIn("apps open", result["note"])
        name, js = self.kwin.ran[0]
        self.assertEqual(name, "appy-close")
        self.assertIn('["{b}"]', js)
        self.assertIn("closeWindow()", js)
        self.assertNotIn("kill", js.lower().replace("never kills", ""))

    def test_close_several_the_active_one(self):
        a = self.make([win("{k1}", "org.kde.konsole", 10, "appy : claude", app="the terminal"),
                       win("{k2}", "org.kde.konsole", 20, "fifi : bash", app="the terminal", active=True)])
        self.run_(a, "close", "the terminal")
        self.assertIn('["{k2}"]', self.kwin.ran[0][1])

    def test_close_several_asks_which(self):
        a = self.make([win("{k1}", "org.kde.konsole", 10, "appy : claude", app="the terminal"),
                       win("{k2}", "org.kde.konsole", 20, "fifi : bash", app="the terminal"),
                       win("{f}", "firefox", 60, "", app="Firefox", active=True)])
        result = self.run_(a, "close", "terminal")
        self.assertEqual(self.kwin.ran, [])
        self.assertEqual(sorted(result["which"]), ["appy : claude", "fifi : bash"])
        self.run_(a, "close", "fifi : bash")  # he names it by its title
        self.assertIn('["{k2}"]', self.kwin.ran[0][1])

    def test_never_appys_own_terminal_or_overlay(self):
        own = [win("{k1}", "org.kde.konsole", 10, "appy : python", app="the terminal", active=True),
               win("{o}", "dev.appy.overlay", 11, "", app="overlay")]
        a = self.make(own, own=[10])
        result = self.run_(a, "close", "the terminal")
        self.assertIn("running in", result["error"])
        self.assertIn("error", self.run_(a, "close", "overlay"))
        self.assertEqual(self.kwin.ran, [])
        # with another terminal open, that one is the one closed
        a = self.make(own + [win("{k2}", "org.kde.konsole", 20, "fifi : bash", app="the terminal")], own=[10])
        self.run_(a, "close", "the terminal")
        self.assertIn('["{k2}"]', self.kwin.ran[0][1])

    def test_close_nothing_open(self):
        result = self.run_(self.make([win("{f}", "firefox", 60, "", app="Firefox")]), "close", "bambu studio")
        self.assertIn("Nothing called", result["error"])
        self.assertEqual(self.kwin.ran, [])

    def test_close_gone_meanwhile(self):
        a = self.make([win("{f}", "firefox", 60, "", app="Firefox")], found=0)
        self.assertIn("error", self.run_(a, "close", "firefox"))

    def test_list(self):
        a = self.make([win("{k1}", "org.kde.konsole", 10, "a", app="the terminal"),
                       win("{k2}", "org.kde.konsole", 20, "b", app="the terminal"),
                       win("{f}", "firefox", 60, "", app="Firefox", active=True)])
        result = self.run_(a, "list")
        self.assertEqual(result["open"], ["Firefox", "the terminal (2 windows)"])
        self.assertEqual(result["in_front"], "Firefox")

    def test_without_the_watcher(self):
        a = self.make(watching=None)
        self.assertIn("error", self.run_(a, "list"))
        self.assertIn("error", self.run_(a, "close", "firefox"))
        self.assertIn("opening", self.run_(a, "open", "firefox"))

    def test_bad_action(self):
        self.assertIn("error", self.run_(self.make(), "explode", "x"))
        self.assertIn("error", self.run_(self.make(), "open", ""))

    # Review finding 1: the app's identity first, captions only among the app's windows or for a
    # title picked from a "which" answer
    def test_close_dummy_isnt_the_terminal_on_dummy(self):
        a = self.make([win("{k1}", "org.kde.konsole", 100, "appy : python — Konsole", app="the terminal"),
                       win("{k2}", "org.kde.konsole", 101, "dummy : claude — Konsole", app="the terminal",
                           active=True),
                       win("{d}", "dev.dummy.desktop", 300, "DUMMY", app="Dummy's app")], own=[100])
        self.assertEqual(self.run_(a, "close", "dummy")["closing"], "Dummy's app")
        self.assertIn('["{d}"]', self.kwin.ran[0][1])

    def test_close_code_isnt_the_file_manager_in_code(self):
        a = self.make([win("{f}", "org.kde.dolphin", 200, "code — Dolphin", app="the file manager", active=True),
                       win("{v}", "code", 400, "apps.py - appy - Visual Studio Code", app="VS Code")])
        self.assertEqual(self.run_(a, "close", "code")["closing"], "VS Code")
        self.assertIn('["{v}"]', self.kwin.ran[0][1])

    def test_close_slicer_isnt_kate_on_slicer_notes(self):
        kate = win("{k}", "org.kde.kate", 100, "slicer notes.md — Kate", app="Kate", active=True)
        bambu = win("{b}", "bambu-studio", 300, "Bambu Studio", app="Bambu Studio", df="com.bambulab.BambuStudio")
        for said in ("slicer", "the slicer"):
            self.kwin.ran.clear()
            self.assertEqual(self.run_(self.make([kate, bambu]), "close", said)["closing"], "Bambu Studio", said)
            self.assertIn('["{b}"]', self.kwin.ran[0][1])
            self.kwin.ran.clear()
            self.assertIn("Nothing called", self.run_(self.make([kate]), "close", said)["error"], said)
            self.assertEqual(self.kwin.ran, [], said)

    def test_a_window_known_by_its_wm_class_only(self):
        a = self.make([win("{b}", "bambu-studio", 300, "Bambu Studio", app="Bambu Studio")])
        self.assertTrue(a.is_open("the slicer"))
        self.assertEqual(self.run_(a, "close", "the slicer")["closing"], "Bambu Studio")

    def test_own_window_named_like_the_app_doesnt_stop_the_app_closing(self):
        a = self.make([win("{k2}", "org.kde.konsole", 101, "dummy : claude — Konsole", app="the terminal",
                           active=True),
                       win("{d}", "dev.dummy.desktop", 300, "Arm control", app="Dummy's app")], own=[101])
        self.assertEqual(self.run_(a, "close", "dummy")["closing"], "Dummy's app")

    def test_a_title_closes_only_after_asking_which(self):
        konsoles = [win("{k1}", "org.kde.konsole", 10, "appy : claude", app="the terminal"),
                    win("{k2}", "org.kde.konsole", 20, "fifi : bash", app="the terminal"),
                    win("{f}", "firefox", 60, "", app="Firefox", active=True)]
        self.assertIn("error", self.run_(self.make(konsoles), "close", "fifi"))
        self.assertEqual(self.kwin.ran, [])
        a = self.make(konsoles)
        self.assertIn("which", self.run_(a, "close", "the terminal"))
        self.assertEqual(self.run_(a, "close", "fifi")["closing"], "the terminal")
        self.assertIn('["{k2}"]', self.kwin.ran[0][1])

    def test_a_whole_title_closes_that_window(self):
        a = self.make([win("{k1}", "org.kde.konsole", 10, "appy : claude", app="the terminal"),
                       win("{k2}", "org.kde.konsole", 20, "fifi : bash", app="the terminal")])
        self.run_(a, "close", "fifi : bash")
        self.assertIn('["{k2}"]', self.kwin.ran[0][1])

    def test_is_open(self):
        a = self.make([win("{b}", "bambu-studio", 50, "", app="Bambu Studio", df="com.bambulab.BambuStudio")])
        self.assertTrue(a.is_open("the slicer"))
        self.assertFalse(a.is_open("firefox"))


# Review finding 2: a word that's only part of an app's name ("open the spec": Spectacle) isn't
# that app. Names from the real index on Tudor's laptop
MORE_ENTRIES = {
    "org.kde.spectacle": "Spectacle", "org.kde.bluedevilsendfile": "Bluetooth File Transfer",
    "org.kde.kdeconnect.app": "KDE Connect", "org.kde.kmenuedit": "Menu Editor",
    "apport-kde": "Report a problem...", "org.kde.drkonqi.coredump.gui": "Crashed Processes Viewer",
    "org.kde.partitionmanager": "KDE Partition Manager", "org.kubuntu.driver-manager": "Driver Manager",
    "org.kde.bluedevilwizard": "Add Bluetooth Device", "systemsettings": "System Settings",
    "org.kde.plasma-systemmonitor": "System Monitor", "org.kde.dolphin": "Dolphin", "info": "TeXInfo",
}
VAGUE = ("the info", "the spec", "the file", "the app", "the editor", "the menu", "the report", "the viewer",
         "the manager", "the drive", "the device", "the studio", "the system")


class VagueNameTests(unittest.TestCase):
    def setUp(self):
        capture_stdout(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        for app_id, text in ENTRIES.items():
            (folder / f"{app_id}.desktop").write_text(text)
        for app_id, name in MORE_ENTRIES.items():
            (folder / f"{app_id}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={name}\n")
        (folder / "com.microsoft.VSCode.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Visual Studio Code\nGenericName=Text Editor\n"
            "Keywords=vscode;\nStartupWMClass=com.microsoft.VSCode\n")
        self.index = apps.AppIndex(dirs=[folder])
        self.launched, self.kwin = [], FakeKWin()
        self.windows = [win("{s}", "systemsettings", 600, "Display Configuration — System Settings",
                            app="System Settings"),
                        win("{f}", "firefox", 300, "", app="Firefox", active=True)]
        self.apps = apps.Apps(self.index, activity=FakeActivity(self.windows), kwin=self.kwin,
                              launch=lambda i: self.launched.append(i) or True, own_pids=set)
        import tools
        self.tools = tools
        tools.set_apps(self.apps)
        self.addCleanup(tools.set_apps, None)

    def test_a_part_of_a_name_isnt_confident(self):
        for said in VAGUE:
            self.assertFalse(self.index.confident(said), said)
        for said in ("bambu studio", "the slicer", "firefox", "vs code", "konsole", "a terminal",
                     "spectacle", "visual studio code", "dolphin", "system settings"):
            self.assertTrue(self.index.confident(said), said)

    def test_the_route_leaves_them_to_the_model(self):
        for said in VAGUE:
            self.assertIsNone(self.tools.apps_call(f"open {said}"), said)
        for said in ("shut down the system", "kill the system", "close the system", "quit the manager"):
            self.assertIsNone(self.tools.apps_call(said), said)
        for said, name in (("open bambu studio", "bambu studio"), ("open the slicer", "the slicer"),
                           ("open firefox", "firefox"), ("open vs code", "vs code"),
                           ("open konsole", "konsole"), ("open a terminal", "a terminal")):
            self.assertEqual(self.tools.apps_call(said).fallback_args, {"action": "open", "name": name}, said)
        self.assertEqual(self.tools.apps_call("close firefox").fallback_args, {"action": "close", "name": "firefox"})
        self.assertEqual(self.tools.apps_call("close system settings").fallback_args["action"], "close")

    def test_a_misheard_whole_name_is_no_question(self):
        index = apps.AppIndex([])
        index.entries = {i: {"id": i, "name": n, "generic": "", "keywords": [], "wmclass": ""} for i, n in (
            ("com.bambulab.BambuStudio", "BambuStudio"), ("org.kde.spectacle", "Spectacle"), ("firefox", "Firefox"))}
        self.assertTrue(index.misheard("Bamboo Studio"))
        for name in ("spec", "studio", "fire", "visual studio"):
            self.assertFalse(index.misheard(name), name)

    def test_the_tool_asks_did_you_mean(self):
        result = json.loads(self.apps.run("open", "the spec"))
        self.assertEqual(result["did_you_mean"], "Spectacle")
        self.assertEqual(self.launched, [])
        result = json.loads(self.apps.run("close", "the system"))
        self.assertEqual(result["did_you_mean"], "System Settings")
        self.assertEqual(self.kwin.ran, [])
        self.assertIn("opening", json.loads(self.apps.run("open", "spectacle")))
        self.assertEqual(self.launched, ["org.kde.spectacle"])


if __name__ == "__main__":
    unittest.main()
