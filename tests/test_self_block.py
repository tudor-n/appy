"""The block that says what he is and where he runs (self_block.py): each sentence goes with its
switch, in both Appys. Everything here is a fake: no camera, tablet or model."""
import inspect
import itertools
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from self_block import at_start, self_block

SWITCHES = ("board", "presence", "openers", "alarms", "printer", "claude", "handwriting", "lite_ready", "tablet",
            "whiteboard")
ON = {name: True for name in SWITCHES}

HEAD = "[You, right now]\n"
PLACES = ("You run in several places at once: your voice, hearing and overlay on Tudor's workstation, "
          "your brain on his Mac mini, and the lab board on the 60\" TV, where you're live too.")
NO_BOARD = ("You run in several places at once: your voice, hearing and overlay on Tudor's workstation "
            "and your brain on his Mac mini.")
SAME = " The lab board, the hub, the smart board and the dashboard are the same thing. It's built and in use."
SEE = "you see where Tudor is in the lab through the cameras"
START = "start conversations"
DUE = "say reminders when they're due"
TELL = "tell him about prints and Claude Code sessions"
UNASKED = f"Without being asked, {SEE}, {START}, {DUE}, and {TELL}."
WRITE = "He can also write to you by hand on the board."
TABLET = "The tablet on the workbench is your screen there."
READS = "You read the marker whiteboard on the wall through Dummy's camera."
TAKEOVER = ("When the workstation is off, a lite you takes over on the board. Unlike you, it can't see his screen or the room, "
            "open apps, or move Dummy.")
END = "These are finished. Never call them plans. Don't list them unless he asks."


def block(lite=False, **off):
    return self_block(lite=lite, **{**ON, **off})


def text(places=PLACES + SAME, unasked=UNASKED, write=WRITE, takeover=TAKEOVER, tablet=TABLET, reads=READS):
    lines = [places, " ".join(filter(None, (unasked, write, tablet, reads))), takeover, END]
    return HEAD + "\n".join(filter(None, lines))


def unasked(*items, last=", and "):
    return f"Without being asked, {', '.join(items[:-1])}{last}{items[-1]}."


class FifiTests(unittest.TestCase):
    def test_he_says_when_fifi_needs_charging(self):
        self.assertIn(f"{DUE}, {TELL}, and say when Fifi needs charging.", block(fifi=True))
        self.assertNotIn("Fifi", block())
        self.assertNotIn("Fifi", block(lite=True, fifi=True))  # the lite one only shows her card

    def test_it_goes_by_her_address(self):
        presence = SimpleNamespace(remarks=None)
        for url, said in (("", False), ("http://fifi.local", True)):
            got = at_start({"FIFI_URL": url}, presence=presence, printer=None, desk=None, mark=Path("/nope"))
            self.assertEqual("Fifi" in got, said)


class SwitchTests(unittest.TestCase):
    def test_everything_on(self):
        got = block()
        self.assertEqual(got, text())
        self.assertLessEqual(len(got.split()), 180)

    def test_the_board_off(self):
        # writing on it and the lite one taking it over go with it
        self.assertEqual(block(board=False), text(places=NO_BOARD, write="", takeover=""))

    def test_the_cameras_off(self):
        self.assertEqual(block(presence=False),
                         text(unasked=unasked("you " + START, DUE, TELL)))

    def test_openers_off(self):
        self.assertEqual(block(openers=False), text(unasked=unasked(SEE, DUE, TELL)))

    def test_alarms_off(self):
        self.assertEqual(block(alarms=False), text(unasked=unasked(SEE, START, TELL)))

    def test_the_printer_off(self):
        self.assertEqual(block(printer=False),
                         text(unasked=unasked(SEE, START, DUE, "tell him about Claude Code sessions")))

    def test_claude_off(self):
        self.assertEqual(block(claude=False),
                         text(unasked=unasked(SEE, START, DUE, "tell him about prints")))

    def test_handwriting_off(self):
        self.assertEqual(block(handwriting=False), text(write=""))

    def test_the_tablet_and_the_whiteboard_off(self):
        self.assertEqual(block(tablet=False), text(tablet=""))
        self.assertEqual(block(whiteboard=False), text(reads=""))

    def test_no_lite_to_take_over(self):
        self.assertEqual(block(lite_ready=False), text(takeover=""))

    def test_one_or_two_things_unasked(self):
        none = {name: False for name in ("presence", "openers", "alarms", "printer", "claude")}
        for on, said in (
                ({}, ""),
                ({"printer": True}, "Without being asked, you tell him about prints."),
                ({"alarms": True}, "Without being asked, you say reminders when they're due."),
                ({"presence": True}, f"Without being asked, {SEE}."),
                ({"alarms": True, "printer": True},
                 f"Without being asked, you {DUE} and tell him about prints."),
                ({"alarms": True, "printer": True, "claude": True},
                 f"Without being asked, you {DUE}, and {TELL}."),
                ({"openers": True, "alarms": True}, f"Without being asked, you {START} and {DUE}.")):
            with self.subTest(on=on):
                self.assertEqual(block(**{**none, **on}), text(unasked=said))

    def test_every_mix_reads_whole(self):
        for lite in (False, True):
            for values in itertools.product((False, True), repeat=len(SWITCHES)):
                got = self_block(lite=lite, **dict(zip(SWITCHES, values)))
                with self.subTest(lite=lite, values=values):
                    for bad in ("  ", "\n\n", "and and", " ,", ",,", " .", "..", "asked, ."):
                        self.assertNotIn(bad, got)
                    self.assertTrue(got.startswith(HEAD) and got.endswith("\n" + END), got)
                    for line in got.split("\n"):
                        self.assertEqual(line, line.strip())


class LiteTests(unittest.TestCase):
    PLACES = ("You're the lite you: you run on the lab board's laptop, on the 60\" TV, and your brain is on "
              "Tudor's Mac mini. The full you is on his workstation.")

    def test_everything_on(self):
        got = block(lite=True)
        self.assertEqual(got, text(places=self.PLACES + SAME, takeover="", tablet="", reads="",
                                   unasked=f"Without being asked, you {DUE} and tell him about prints."))
        self.assertIn("the lab board's laptop", got)
        self.assertIn("The full you is on his workstation", got)
        for never in ("cameras", "screen", "Claude Code", "Dummy"):
            self.assertNotIn(never, got)

    def test_each_of_its_own_switches(self):
        same = self.PLACES + SAME
        self.assertEqual(block(lite=True, alarms=False),
                         text(places=same, takeover="", tablet="", reads="",
                              unasked="Without being asked, you tell him about prints."))
        self.assertEqual(block(lite=True, printer=False),
                         text(places=same, takeover="", tablet="", reads="", unasked=f"Without being asked, you {DUE}."))
        self.assertEqual(block(lite=True, handwriting=False),
                         text(places=same, takeover="", tablet="", reads="", write="",
                              unasked=f"Without being asked, you {DUE} and tell him about prints."))

    def test_what_only_the_full_one_has_changes_nothing(self):
        for name in ("presence", "openers", "claude", "lite_ready", "tablet", "whiteboard"):
            self.assertEqual(block(lite=True, **{name: False}), block(lite=True), name)


class AtStartTests(unittest.TestCase):
    """main.py's switches, from the settings and objects the features themselves use."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mark = Path(tmp.name) / "board-asked"
        self.mark.touch()
        self.seeing = SimpleNamespace(remarks=SimpleNamespace(openers=object()))

    def start(self, env=None, **more):
        return at_start(env or {}, **{"presence": self.seeing, "printer": object(), "desk": object(),
                                      "mark": self.mark, **more})

    def test_everything_there(self):
        self.assertEqual(self.start(), block())

    def test_the_settings(self):
        for env, off in (({"APPY_LAB_HUB": "0"}, {"board": False}), ({"APPY_TABLET": "0"}, {"board": False, "tablet": False}),
                         ({"APPY_WHITEBOARD": "0"}, {"whiteboard": False}),
                         ({"APPY_ALARMS": "0"}, {"alarms": False}),
                         ({"APPY_CLAUDE_WATCH": " 0 "}, {"claude": False})):
            with self.subTest(env=env):
                self.assertEqual(self.start(env), block(**off))
        self.assertNotIn("lab board", self.start({"APPY_LAB_HUB": "0"}))

    def test_cameras_asked_for_but_not_running(self):
        self.assertEqual(self.start({"APPY_PRESENCE": "1"}, presence=SimpleNamespace(remarks=None)),
                         block(presence=False, openers=False))

    def test_openers_off(self):
        self.assertEqual(self.start(presence=SimpleNamespace(remarks=SimpleNamespace(openers=None))),
                         block(openers=False))

    def test_no_printer_and_no_desk(self):
        self.assertEqual(self.start(printer=None), block(printer=False))
        self.assertEqual(self.start(desk=None), block(alarms=False))  # reminders live on the desk

    def test_no_board_ever_asked_for_him(self):
        self.mark.unlink()
        self.assertEqual(self.start(), block(lite_ready=False))

    def test_main_builds_it_once_and_puts_it_in_the_fixed_part(self):
        import main
        src = inspect.getsource(main.main)
        self.assertIn("self_block=what_he_is", src)
        self.assertEqual(src.count("self_block.at_start("), 1)  # built once: the KV cache
