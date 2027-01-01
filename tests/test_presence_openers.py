import contextlib
import io
import random
import unittest

from presence.openers import KINDS, Kinds, OpenerClock


class ClockBase(unittest.TestCase):
    def setUp(self):
        self.t = 1000.0
        self.c = OpenerClock(clock=lambda: self.t, rng=random.Random(7))

    def wait_due(self, limit=100000.0, step=1.0):
        """Seconds until an opener comes due."""
        start = self.t
        while not self.c.opener_due():
            self.t += step
            if self.t - start > limit:
                self.fail("no opener came due")
        return self.t - start


class OpenerClockTests(ClockBase):
    def test_first_gap_is_within_4_to_15_min(self):
        for seed in range(30):
            self.t = 1000.0
            self.c = OpenerClock(clock=lambda: self.t, rng=random.Random(seed))
            waited = self.wait_due()
            self.assertGreaterEqual(waited, 240)
            self.assertLessEqual(waited, 901)

    def test_gap_grows_after_each_opener(self):
        gaps = []
        for _ in range(4):
            gaps.append(self.wait_due())
            self.c.said("opener")
        for before, after in zip(gaps, gaps[1:]):
            self.assertGreaterEqual(after, before * 1.5 - 1)
            self.assertLessEqual(after, before * 2.5 + 1)

    def test_his_turn_resets_to_a_fresh_first_gap(self):
        for _ in range(3):
            self.wait_due()
            self.c.said("opener")
        self.c.his_turn()
        waited = self.wait_due()
        self.assertGreaterEqual(waited, 240)
        self.assertLessEqual(waited, 901)

    def test_speech_resets_without_music_not_with_it(self):
        self.t += 200
        self.c.heard(music=True)   # lyrics: the quiet goes on
        self.assertLessEqual(self.wait_due(), 901 - 200)
        self.c.said("opener")
        self.c.his_turn()          # back to a first gap
        self.t += 200
        self.c.heard(music=False)  # someone talking (a call, a visitor): the quiet starts over
        self.assertGreaterEqual(self.wait_due(), 240)

    def test_two_ignored_make_backoff_due(self):
        self.wait_due()
        self.c.said("opener")
        self.t += 181
        self.assertFalse(self.c.backoff_due())
        self.c.said("event")
        self.t += 179
        self.assertFalse(self.c.backoff_due())  # not ignored yet: he has till 180 s
        self.t += 2
        self.assertTrue(self.c.backoff_due())

    def test_an_answer_resets_the_ignored_count(self):
        self.wait_due()
        self.c.said("opener")
        self.t += 200                           # one ignored
        self.wait_due()
        self.c.said("opener")
        self.t += 60
        self.c.his_turn()                       # answered
        self.t += 300
        self.assertFalse(self.c.backoff_due())
        self.wait_due()
        self.c.said("opener")
        self.t += 200                           # one ignored again, not two
        self.assertFalse(self.c.backoff_due())

    def test_a_turn_after_the_reply_window_is_not_an_answer(self):
        self.c.said("event")
        self.t += 200                           # ignored
        self.c.his_turn()                       # talks later: not an answer, but a fresh start
        self.c.said("event")
        self.t += 200
        self.assertFalse(self.c.backoff_due())  # his turn spoke first: the count starts over

    def test_backoff_silences_openers_and_events_for_an_hour(self):
        self.c.said("event")
        self.t += 181
        self.c.said("event")
        self.t += 181
        self.assertTrue(self.c.backoff_due())
        self.c.said("backoff")
        self.assertFalse(self.c.backoff_due())
        for _ in range(59):
            self.t += 60
            self.assertFalse(self.c.opener_due())
            self.assertFalse(self.c.event_ok())
        self.t += 61
        self.assertTrue(self.c.event_ok())
        self.wait_due()                         # openers come back, after a gap of their own

    def test_speaking_first_lifts_the_backoff(self):
        self.c.said("event")
        self.t += 181
        self.c.said("event")
        self.t += 181
        self.c.said("backoff")
        self.t += 600
        self.assertFalse(self.c.event_ok())
        self.c.his_turn()
        self.assertTrue(self.c.event_ok())
        waited = self.wait_due()
        self.assertGreaterEqual(waited, 240)
        self.assertLessEqual(waited, 901)

    def test_skip_opener_waits_the_grown_gap_without_awaiting(self):
        first = self.wait_due()
        self.c.skip_opener()
        self.assertFalse(self.c.opener_due())
        second = self.wait_due()
        self.assertGreaterEqual(second, first * 1.5 - 1)
        self.c.skip_opener()
        self.t += 10000
        self.assertFalse(self.c.backoff_due())  # nothing was said: nothing ignored

    def test_backoff_line_itself_isnt_awaited(self):
        self.c.said("event")
        self.t += 181
        self.c.said("event")
        self.t += 181
        self.c.said("backoff")
        self.t += 4000
        self.assertFalse(self.c.backoff_due())


class ReviewFixTests(ClockBase):
    """4.4 PR 3 review."""

    def test_pushed_keeps_openers_4_min_after_any_line(self):
        self.wait_due()
        self.c.pushed()                                 # a remark, a hello, an alarm was said
        self.assertFalse(self.c.opener_due())
        self.t += 239
        self.assertFalse(self.c.opener_due())
        self.t += 2
        self.assertTrue(self.c.opener_due())

    def test_pushed_never_brings_one_closer(self):
        self.c.pushed()
        self.assertGreaterEqual(self.wait_due(), 240)

    def test_leaving_forgets_the_ignored_lines(self):
        self.c.said("opener")
        self.t += 200
        self.c.said("opener")
        self.t += 200
        self.assertTrue(self.c.backoff_due())
        self.c.left()                                   # he walked out: no "no mood" on return
        self.assertFalse(self.c.backoff_due())

    def test_a_statement_isnt_waiting_for_an_answer(self):
        self.c.said("opener", asks=False)               # "Remember when Fifi..."
        self.t += 200
        self.c.said("event", asks=False)                # "The sun's been down for hours."
        self.t += 200
        self.assertFalse(self.c.backoff_due())


class KindsTests(unittest.TestCase):
    def test_kinds_rotate_without_repeats(self):
        kinds = Kinds(random.Random(3))
        n = len(KINDS)  # seven since 4.4 PR 4's loose_end and 4.5 PR 5's screen
        picks = [kinds.pick(list(KINDS)) for _ in range(10 * n)]
        for start in range(0, 10 * n, n):  # every round has each kind once
            self.assertEqual(sorted(picks[start:start + n]), sorted(KINDS))
        for a, b in zip(picks, picks[1:]):
            self.assertNotEqual(a, b)

    def test_kinds_skip_missing_material(self):
        kinds = Kinds(random.Random(1))
        picks = [kinds.pick(["room", "idea"]) for _ in range(10)]
        self.assertEqual(set(picks), {"room", "idea"})
        self.assertIsNone(kinds.pick([]))
        self.assertEqual(kinds.pick(["memory"]), "memory")  # one kind left: it comes again
        self.assertEqual(kinds.pick(["memory"]), "memory")


class ScreenAfternoonTests(unittest.TestCase):
    """Appy 4.5 PR 5: the simulated afternoon with screen events, through the real say() and
    kind rotation (remarks_for(sync=True)) on a fake clock. 4 h:
    - 0-100 min: Claude Code on appy, with a 1-min Firefox detour every 7 min;
    - 100-120 min: Bambu Studio, just opened;
    - 120-240 min: Claude Code on fifi (5 days away), with the same detours;
    - 150-180 min of those: at the workbench (the laptop still shows fifi).
    Lines per hour, screen lines per window switch, repeated kinds, the back-off (spec 2c; the
    4.4 design's "Checking it")."""

    def run_afternoon(self, seed, answer):
        from datetime import date

        import presence
        from presence.screen import ScreenWatch
        from presence.topics import Topic
        from tests.fakes import FakeActivity
        t = [0.0]
        where = ["desk"]
        lines: list[tuple[float, str, str]] = []  # (t, what, where he was)
        answers: list[float] = []
        a = FakeActivity(lambda: t[0])
        a.days = {"fifi": 5, "appy": 0}

        class Topics:  # 4.4's journal and note material: always something
            def kinds(self):
                return ["moment", "idea"]

            def pick(self, kind, *_):
                return Topic(f"{kind}:{t[0]}", kind, f"the {kind} thing")

            def render(self, topic):
                return topic.text

        def queue(source, text):
            kind = r._pending[0]
            if kind == "event":
                ev = r.screen_event()
                what = f"screen:{ev.kind}:{ev.place}" if ev else r._event
            elif kind == "opener":
                what = next((k for k in ("moment", "idea") if f"the {k} thing" in text),
                            "opener?")
                if what == "opener?" and "The thing: " in text and told:
                    what = f"screen:opener:{told[-1].key.split(':', 2)[2]}"
            else:
                what = kind
            lines.append((t[0], what, where[0]))
            r.turn_started()
            r.result(True, "Line?")
            r.turn_done()
            if answer(what):
                answers.append(t[0] + 40)

        with contextlib.redirect_stdout(io.StringIO()):
            r = presence.remarks_for(queue, lambda: "banter", lambda place: {}, {},
                                     clock=lambda: t[0], hour=lambda: 15,
                                     rng=random.Random(seed), sync=True)
        r._log = lambda line: None
        r.topics = Topics()
        r.screen = ScreenWatch(a, today=lambda: date(2026, 12, 12))
        told = []  # the screen openers' topics, to name the place they were about
        used = r.screen.used
        r.screen.used = lambda topic: (told.append(topic), used(topic))
        a.show("the terminal", "appy")
        while t[0] < 4 * 3600:
            t[0] += 1
            minute, second = divmod(int(t[0]), 60)
            if second == 0:
                if minute == 100:
                    a.show("Bambu Studio", opened=True)
                elif minute == 120:
                    a.show("the terminal", "fifi")
                elif not 100 <= minute < 120 and not 150 <= minute < 180 and minute % 8 == 7:
                    a.show("Firefox")
                elif not 100 <= minute < 120 and not 150 <= minute < 180 and minute % 8 == 0 \
                        and a.app == "Firefox":
                    a.show("the terminal", "fifi" if minute > 120 else "appy")
                where[0] = "workbench" if 150 <= minute < 180 else "desk"
            if answers and t[0] >= answers[0]:
                answers.pop(0)
                r.turn_started()
                r.replied("yeah")
                r.turn_done()
            r.tick(where[0])
        return lines, a.switches

    @staticmethod
    def proactive(lines):
        return [(at, what, place) for at, what, place in lines
                if what not in ("remark", "break", "back")]

    def test_answered_afternoon(self):
        for seed in range(20):
            lines, switches = self.run_afternoon(seed, lambda what: True)
            got = self.proactive(lines)
            screen = [what for _, what, _ in got if what.startswith("screen")]
            self.assertEqual(screen.count("screen:opened:Bambu Studio"), 1, (seed, got))
            # he answers the break line 40 s after he opens fifi: no "welcome back" minutes later
            self.assertEqual(screen.count("screen:back:Claude Code on fifi"), 0, (seed, got))
            # the stretch line still comes when an opener had appy first, half an hour after it
            # at the least (review: the opener said "for the last 50 min", then the 90-min
            # line came minutes later), and nothing about a place after its event line
            self.assertEqual(screen.count("screen:stretch:Claude Code on appy"), 1, (seed, got))
            about: dict = {}
            for at, what, _ in got:
                if what.startswith("screen"):
                    kind, place = what.split(":", 2)[1:]
                    if place in about:
                        self.assertEqual(about[place][1], "opener", (seed, got))
                        self.assertGreaterEqual(at - about[place][0], 1800, (seed, got))
                    about[place] = (at, kind)
            # fifi: 30 min at the desk, 30 at the workbench, 60 at the desk: no 90-min stretch
            # (review: it was said at ~210 min, counting the workbench)
            self.assertNotIn("screen:stretch:Claude Code on fifi", screen, (seed, got))
            self.assertLessEqual(len(screen), 6, (seed, got))
            self.assertGreaterEqual(switches, 25)               # many switches, few lines
            self.assertEqual([g for g in got if g[1].startswith("screen")
                              and g[2] != "desk"], [], seed)    # never away from the desk
            for hour in range(4):
                in_hour = [g for g in got if hour * 3600 <= g[0] < (hour + 1) * 3600]
                # he answers everything, so 4.4 starts the gap over each time: ~6 an hour
                self.assertLessEqual(len(in_hour), 10, (seed, hour, got))
                self.assertLessEqual(len([g for g in in_hour if g[1].startswith("screen")]), 3,
                                     (seed, hour, got))
            kinds = ["screen" if what.startswith("screen:opener") else what
                     for _, what, _ in got if what in ("moment", "idea")
                     or what.startswith("screen:opener")]
            for k1, k2 in zip(kinds, kinds[1:]):
                self.assertNotEqual(k1, k2, (seed, got))
            for (a, _, _), (b, _, _) in zip(got, got[1:]):
                self.assertGreaterEqual(b - a, 30, (seed, got))  # the quiet pause

    def test_ignored_afternoon_backs_off(self):
        for seed in range(20):
            lines, _ = self.run_afternoon(seed, lambda what: False)
            got = self.proactive(lines)
            kinds = [what for _, what, _ in got]
            self.assertIn("backoff", kinds, (seed, got))
            first = kinds.index("backoff")
            self.assertEqual(first, 2, (seed, got))             # after two ignored lines
            at = got[first][0]
            after = [g for g in got[first + 1:] if g[0] < at + 3600]
            self.assertEqual(after, [], (seed, got))            # an hour of quiet, screen too
            for hour in range(4):
                self.assertLessEqual(len([g for g in got if hour * 3600 <= g[0]
                                          < (hour + 1) * 3600]), 4, (seed, hour, got))


if __name__ == "__main__":
    unittest.main()


class SimulatedAfternoonTests(unittest.TestCase):
    """Review focus 2: 4 h at the desk with no speech but his answers to the first two lines.
    Every due line is reported said. Openers stay rare and spaced, and he's left alone after two
    ignored ones (spec, "Checking it": lines per hour, repeated kinds, back-offs)."""

    def run_afternoon(self, seed):
        from presence.remarks import LIVELY, Remarks
        t = [0.0]
        lines: list[tuple[float, str]] = []
        answers = {"left": 2, "at": []}
        clock = OpenerClock(clock=lambda: t[0], rng=random.Random(seed))

        def on_due(kind, place, minutes, *rest):
            lines.append((t[0], kind))
            r.turn_started()
            r.result(True)
            r.turn_done()
            if kind in ("opener", "event") and answers["left"]:
                answers["left"] -= 1
                answers["at"].append(t[0] + 40)

        r = Remarks(on_due, lambda: "banter", LIVELY, clock=lambda: t[0], log=lambda line: None,
                    openers=clock, hour=lambda: 15)
        while t[0] < 4 * 3600:
            t[0] += 1
            if answers["at"] and t[0] >= answers["at"][0]:
                answers["at"].pop(0)
                r.turn_started()
                r.replied("yeah, it's holding up fine")
                r.turn_done()
            r.tick("desk")
        return lines

    def test_simulated_afternoon(self):
        for seed in range(20):
            lines = self.run_afternoon(seed)
            openers = [at for at, kind in lines if kind == "opener"]
            self.assertLessEqual(len(openers), 8, (seed, lines))
            self.assertGreaterEqual(len(openers), 3, (seed, lines))
            for a, b in zip(openers, openers[1:]):
                self.assertGreaterEqual(b - a, 240, (seed, lines))
            kinds = [kind for _, kind in lines]
            self.assertIn("backoff", kinds, (seed, lines))
            first = kinds.index("backoff")
            self.assertEqual(kinds[:first].count("opener"), 4, (seed, lines))  # 2 answered, 2 not
            backoffs = [at for at, kind in lines if kind == "backoff"]
            after = [at for at in openers if at > backoffs[0]]
            self.assertTrue(not after or after[0] - backoffs[0] >= 3600, (seed, lines))
