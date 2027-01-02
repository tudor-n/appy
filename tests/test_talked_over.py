"""Appy talked over: what shows while he's paused, and who decides whether he goes on
(talked_over.py). Real threads and the real speaker, on made-up hardware."""
import contextlib
import io
import queue
import threading
import time
import unittest
from unittest import mock
from types import SimpleNamespace

import talked_over
from speech_text import Spoken
from status import StatusTracker
from talked_over import GIVE_UP_S, HIM, HUSH, OTHERS, TalkedOver, is_hush, put_next, told
from tests.fakes import FakeKokoro, FakeStream, make_speaker


def quietly(case):
    ctx = contextlib.redirect_stdout(io.StringIO())
    out = ctx.__enter__()
    case.addCleanup(ctx.__exit__, None, None, None)
    return out


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.shown = []
        self.status = StatusTracker(self.shown.append)
        self.status.begin_turn(queued=False)
        self.status.set_phase("replying")
        self.status.set_audio("queued")
        self.status.set_audio("playing")
        self.assertEqual(self.shown, ["thinking", "speaking"])
        self.shown.clear()

    def test_paused_he_listens_and_then_speaks_again(self):
        self.status.interrupted()  # the UI is sent a "wake" with it
        self.status.set_audio("paused")
        self.status.set_phase("idle")  # the model is done: he's only waiting to go on
        self.status.speech_discarded()  # another utterance was noise
        self.assertEqual(self.shown, [])  # nothing over the listening face
        self.status.carry_on()
        self.status.set_audio("playing")
        self.assertEqual(self.shown, ["speaking"])
        self.status.set_audio("silent")
        self.assertEqual(self.shown, ["speaking", "idle"])

    def test_paused_while_he_thinks(self):
        self.status.set_audio("silent")
        self.status.set_phase("thinking")
        self.shown.clear()
        self.status.interrupted()
        self.status.carry_on()
        self.assertEqual(self.shown, ["thinking"])

    def test_cut_off_for_his_next_line_never_shows_idle_or_speaking(self):
        self.status.interrupted()
        self.status.set_audio("paused")
        self.status.cut_off()
        self.status.set_audio("silent")
        self.status.set_phase("idle")
        self.assertEqual(self.shown, [])
        self.status.begin_turn(queued=False)
        self.assertEqual(self.shown, ["thinking"])
        self.status.set_phase("replying")
        self.status.set_audio("playing")
        self.assertEqual(self.shown, ["thinking", "speaking"])

    def test_cut_off_with_a_tool_running(self):
        self.status.set_phase("thinking")
        self.status.interrupted()
        self.status.set_audio("paused")
        self.shown.clear()
        self.status.cut_off()
        self.status.set_audio("silent")
        self.assertEqual(self.shown, ["thinking"])

    def test_a_bubble_that_comes_while_hes_paused(self):
        # the overlay's mouth moves with a reply's bubble, whatever the state was
        self.status.reply_shown()
        self.assertEqual(self.shown, [])  # he's speaking: nothing to put right
        self.status.interrupted()
        self.status.set_audio("paused")
        self.status.reply_shown()
        self.assertEqual(self.shown, ["listening"])
        self.status.cut_off()
        self.status.reply_shown()
        self.assertEqual(self.shown, ["listening"] * 2)
        self.status.set_audio("silent")
        self.status.begin_turn(queued=False)
        self.assertEqual(self.shown[-1], "thinking")

    def test_hushed_he_ends_idle(self):
        self.status.interrupted()
        self.status.set_audio("paused")
        self.status.cut_off()
        self.status.set_audio("silent")
        self.status.set_phase("idle")
        self.status.speech_discarded()
        self.assertEqual(self.shown, ["idle"])
        self.status.set_audio("playing")  # a bye has no begin_turn
        self.assertEqual(self.shown, ["idle", "speaking"])


class HushTests(unittest.TestCase):
    def test_only_a_hush(self):
        for line in ["Stop.", "stop", "Appy, stop!", "Stop, Appy.", "Stop, stop, stop!", "Shh.", "Shhhh!", "Sh.",
                     "Quiet.", "Be quiet, please.", "Okay, okay.", "OK OK OK", "Okay, okay, Appy.", "That's enough.",
                     "That\u2019s enough, Appy.", "Alright, that's enough.", "Enough!", "Shut up.",
                     "Oh, shut up, Appy.", "Never mind.", "Nevermind.", "Appy, never mind.", "Stop talking.",
                     "Please stop talking now.", "No, no, stop.", "Wait.", "Wait, wait.", "Hold on a second.",
                     "Hang on.", "Hush.", "Silence!", "Okay, stop it.", "Happy, stop.", "Everyone, stop!", "Freeze!",
                     "Hold up.", "Hold up, hold up, hold up."]:
            self.assertTrue(is_hush(line), line)

    def test_a_line_that_says_more_is_a_turn(self):
        for line in ["", "Appy.", "Okay.", "Stop the music.", "Dummy, stop!", "Fifi, stop.", "Do me stop.",
                     "Stop, what's the weather?", "Yes, stop.", "Yeah, stop it.", "Never mind the lamp.",
                     "Quiet the fan.", "Is that enough?", "Stop?", "Wait, what time is it?", "Don't stop.",
                     "That's enough light.", "Thank you.", "No.", "Skip it.", "Be quieter.", "Enough about Dummy.",
                     "Stop the robot arm!", "Play Quiet by Lights.", "Hold up the lamp."]:
            self.assertFalse(is_hush(line), line)


class ToldTests(unittest.TestCase):
    def test_most_of_its_first_real_sentence(self):
        def heard(*lines):
            return [Spoken(text, share) for text, share in lines]
        alarm = "Time to take the laundry out."
        self.assertFalse(told([]))
        self.assertFalse(told(heard((alarm, 0.1))))
        self.assertFalse(told(heard((alarm, 0.5))))
        self.assertTrue(told(heard((alarm, 0.8))))
        self.assertFalse(told(heard(("Sir.", 1), ("Heads up, sir.", 1), (alarm, 0.2))))
        self.assertTrue(told(heard(("Heads up, sir.", 1), (alarm, 1), ("It's been an hour already.", 0.1))))

    def test_news_that_comes_after_a_hello(self):
        lines = [Spoken("Welcome back to the lab, sir.", 1), Spoken("The print finished while you were out.", 0.3)]
        self.assertTrue(told(lines))
        self.assertFalse(told(lines, lead=1))
        lines[1].share = 0.9
        self.assertTrue(told(lines, lead=1))


class PutNextTests(unittest.TestCase):
    def test_his_line_comes_before_what_appy_would_say_by_himself(self):
        def order(*waiting):
            q = queue.Queue()
            for source in waiting:
                q.put((source, "x"))
            put_next(q, ("voice", "new"), {"presence", "alarm", "redo"})
            return [q.get_nowait()[:2] for _ in range(q.qsize())]
        new = ("voice", "new")
        self.assertEqual(order(), [new])
        self.assertEqual(order("presence", "alarm"), [new, ("presence", "x"), ("alarm", "x")])
        self.assertEqual(order("voice", "redo"), [("voice", "x"), new, ("redo", "x")])  # his own in order
        self.assertEqual(order("alarm", "text"), [("alarm", "x"), ("text", "x"), new])

    def test_whoever_waits_for_it_wakes_up(self):
        q, got = queue.Queue(), []
        t = threading.Thread(target=lambda: got.append(q.get(timeout=5)))
        t.start()
        time.sleep(0.02)
        put_next(q, ("voice", "new"), set())
        t.join(5)
        self.assertEqual(got, [("voice", "new")])


def until(check, seconds=5.0):
    end = time.monotonic() + seconds
    while not check():
        if time.monotonic() > end:
            raise AssertionError("it never came")
        time.sleep(0.002)


class Rig:
    """The real speaker, status and TalkedOver, wired as main.py wires them; the ear, the clock and
    the sound card are made up."""

    def __init__(self, case, words="one two three four", **how):
        quietly(case)
        self.shown, self.lost, self.hushes, self.withdrawn = [], [], 0, []
        self.status = StatusTracker(self.shown.append)
        self.stream = FakeStream()
        self.kokoro = FakeKokoro()
        self.speaker = make_speaker(self.stream, self.kokoro, on_audio=self.status.set_audio)
        case.addCleanup(self.speaker.close)
        self.now, self.talking, self.queued = 100.0, False, []
        self.over = TalkedOver(self.speaker, lambda: self.talking, on_pause=self.paused,
                               on_carry_on=self.status.carry_on, on_cut=self.status.cut_off,
                               on_hushed=self.hushed, on_lost=self.lost.append,
                               on_taken_back=self.withdrawn.extend, clock=lambda: self.now, **how)
        self.speaker.on_held = self.over.tick
        self.words = words

    def paused(self):
        self.status.interrupted()
        self.shown.append("listening")

    def hushed(self, line):
        self.hushes += 1
        self.status.speech_discarded()

    def start(self, *lines, pause_at=None, utterance=1):
        """A turn that says `lines` (else four words), talked over after `pause_at` samples."""
        self.over.turn_started()
        self.status.begin_turn(queued=False)
        self.status.set_phase("replying")
        if pause_at is not None:
            self.stream.when(self.stream.total + pause_at, lambda: self.over.over_him(utterance))
        for line in lines or (self.words,):
            self.speaker.speak(line)
        self.status.set_phase("idle")
        if pause_at is not None:
            self.held()

    def held(self):
        until(lambda: self.speaker._waiting)
        until(lambda: self.over._paused_at is None or self.over._talked_at is not None)  # and it's been looked at

    def end(self):
        done = threading.Event()
        threading.Thread(target=lambda: (self.speaker.wait(), done.set()), daemon=True).start()
        if not done.wait(5):
            raise AssertionError("the turn never ended")
        cut = self.over.cut.is_set()
        self.over.turn_over()
        return cut

    def hear(self, utterance, verdict, line="x"):
        self.over.heard(utterance, line, lambda: verdict,
                        lambda verdict: self.queued.append(line) if verdict != HUSH else None)


class TalkedOverTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(self)

    def test_his_line_ends_the_turn_and_is_queued_first(self):
        rig = self.rig
        rig.start("one two three four", "five six", pause_at=1500)
        self.assertEqual(rig.shown[-1], "listening")
        cut_when_queued = []
        rig.over.heard(1, "x", lambda: HIM, lambda verdict: cut_when_queued.append((verdict, rig.over.cut.is_set())))
        self.assertEqual(cut_when_queued, [(HIM, False)])  # there before the turn's end looks for it
        self.assertTrue(rig.end())
        self.assertLess(rig.stream.total, 1700)
        self.assertEqual(rig.shown, ["thinking", "speaking", "listening"])  # never idle
        self.assertEqual(rig.hushes, 0)

    def test_not_for_him_and_he_goes_on(self):
        for what in ("nothing", OTHERS):
            rig = Rig(self)
            rig.start(pause_at=1500)
            if what == "nothing":
                rig.over.nothing(1)
            else:
                rig.hear(1, OTHERS)
                self.assertEqual(rig.queued, ["x"])  # for a robot: it's still handled, after the turn
            self.assertFalse(rig.end())
            self.assertGreaterEqual(rig.stream.total, 4000)
            self.assertEqual(rig.shown, ["thinking", "speaking", "listening", "speaking", "idle"])

    def test_a_hush_ends_it_and_isnt_answered(self):
        rig = self.rig
        rig.start(pause_at=1500)
        rig.hear(1, HUSH)
        self.assertEqual(rig.hushes, 0)
        self.assertTrue(rig.end())
        self.assertEqual((rig.queued, rig.hushes), ([], 1))
        self.assertEqual(rig.shown[-1], "idle")
        rig.start()  # and only that turn
        self.assertFalse(rig.end())
        self.assertEqual(rig.hushes, 1)

    def test_an_error_in_judging_loses_neither_the_line_nor_the_reply(self):
        rig = self.rig
        rig.start(pause_at=1500)
        rig.over.heard(1, "x", lambda: 1 / 0, lambda verdict: rig.queued.append("x"))
        self.assertFalse(rig.end())
        self.assertEqual(rig.queued, ["x"])

    def test_a_long_line_while_he_thinks(self):
        # nobody looks whether Tudor is still talking until he has something to hold back
        rig = Rig(self)
        rig.over.turn_started()
        rig.status.begin_turn(queued=False)
        rig.over.over_him(1)
        rig.talking = True
        rig.now += 2 * GIVE_UP_S
        rig.talking = False  # it's over, and with Whisper
        rig.speaker.speak("one two three")
        rig.held()
        time.sleep(0.2)  # a tick or two
        rig.now += 0.3
        rig.hear(1, HUSH)
        self.assertTrue(rig.end())
        self.assertEqual((rig.stream.total, rig.lost), (0, []))

    def test_a_long_second_line_reaches_into_the_answer_to_the_first(self):
        rig = Rig(self)
        rig.start(pause_at=1000)
        rig.hear(1, HIM, "first")
        rig.over.speech(2)  # while that turn's tool finishes
        rig.now += 2 * GIVE_UP_S
        rig.end()  # it's said, and with Whisper
        before = rig.stream.total
        rig.start("the answer to the first")
        rig.held()
        self.assertEqual(rig.stream.total, before)
        rig.hear(2, HIM, "second")
        self.assertTrue(rig.end())

    def test_without_a_signal_nothing_changes(self):
        rig = self.rig
        rig.start()
        rig.over.speech(1)
        rig.hear(1, HUSH)  # not even judged: queued as ever
        rig.over.nothing(2)
        self.assertFalse(rig.end())
        self.assertEqual(rig.queued, ["x"])
        self.assertEqual(rig.shown, ["thinking", "speaking", "idle"])

    def test_only_stop_words_and_one_ends_his_turn_with_no_pause_before_it(self):
        rig = Rig(self, only_stop=True)
        rig.over.turn_started()
        rig.status.begin_turn(queued=False)
        rig.status.set_phase("replying")
        rig.over.speech(1)  # anything the ear hears: his own voice too
        heard = []
        rig.stream.when(rig.stream.total + 1500, lambda: (heard.append(rig.shown[-1]), rig.hear(1, HUSH, "Stop.")))
        rig.speaker.speak(rig.words)
        rig.status.set_phase("idle")
        self.assertTrue(rig.end())
        self.assertLess(rig.stream.total, 1800)
        self.assertEqual((heard, rig.queued, rig.hushes), (["speaking"], [], 1))
        self.assertEqual(rig.shown[-1], "idle")

    def test_only_stop_words_and_any_other_line_waits_for_his_turn_to_end(self):
        rig = Rig(self, only_stop=True)
        rig.over.turn_started()
        rig.over.speech(1)  # said while he was thinking
        rig.speaker.speak(rig.words)
        rig.hear(1, HIM, "Play some music.")
        self.assertFalse(rig.end())
        self.assertGreaterEqual(rig.stream.total, 4000)
        self.assertEqual(rig.queued, ["Play some music."])

    def test_only_stop_words_and_one_that_comes_once_hes_done_isnt_the_musics(self):
        rig = Rig(self, only_stop=True)
        rig.start()
        rig.over.speech(1)
        rig.end()
        rig.hear(1, HUSH, "Stop.")
        self.assertEqual((rig.queued, rig.hushes), ([], 1))
        rig.over.speech(2)  # again, with him quiet: a turn like any other
        rig.hear(2, HUSH, "Stop.")
        self.assertEqual((rig.queued, rig.hushes), (["Stop."], 1))

    def test_no_word_from_the_ear_and_he_goes_on(self):
        rig = self.rig
        rig.start(pause_at=1500)
        time.sleep(0.25)
        self.assertTrue(rig.speaker._waiting)
        rig.now += talked_over.GIVE_UP_S + 1
        self.assertFalse(rig.end())
        self.assertEqual(rig.lost, [1])
        rig.hear(1, HIM)  # late, but not lost
        self.assertEqual(rig.queued, ["x"])

    def test_a_long_sentence_is_waited_for_but_not_for_ever(self):
        rig = self.rig
        rig.start(pause_at=1500)
        rig.talking = True
        for _ in range(3):
            rig.now += talked_over.GIVE_UP_S - 0.5
            time.sleep(0.15)
        self.assertTrue(rig.speaker._waiting)
        rig.now += talked_over.MAX_PAUSE_S
        self.assertFalse(rig.end())

    def test_two_at_once_the_first_still_being_transcribed(self):
        rig = self.rig
        rig.start(pause_at=1500)
        rig.over.speech(2)  # he's paused, so nobody signals this one: it counts all the same
        rig.over.nothing(1)
        time.sleep(0.15)
        self.assertTrue(rig.speaker._waiting)
        rig.hear(2, HIM)
        self.assertTrue(rig.end())

    def test_the_second_is_nothing(self):
        rig = self.rig
        rig.start(pause_at=1500)
        rig.over.over_him(2)
        rig.over.nothing(2)
        time.sleep(0.15)
        self.assertTrue(rig.speaker._waiting)
        rig.over.nothing(1)
        self.assertFalse(rig.end())

    def test_talked_over_twice_in_one_reply(self):
        rig = self.rig
        rig.start("one two three four", pause_at=1000)
        rig.stream.when(rig.stream.total + 1500, lambda: rig.over.over_him(2))
        rig.over.nothing(1)
        until(lambda: rig.stream.total > 2400)
        rig.held()
        rig.hear(2, HIM)
        self.assertTrue(rig.end())

    def test_his_second_line_reaches_into_the_answer_to_the_first(self):
        rig = self.rig
        rig.start(pause_at=1000)
        rig.over.over_him(2)
        rig.hear(1, HIM, "first")
        self.assertTrue(rig.end())
        given = rig.stream.total
        rig.start("the answer to the first")
        rig.held()  # Tudor is still talking: it waits
        self.assertFalse(rig.over.cut.is_set())
        rig.hear(2, HIM, "second")
        self.assertTrue(rig.end())
        self.assertEqual(rig.stream.total, given)
        self.assertEqual(rig.queued, ["first", "second"])

    def test_paused_while_he_thinks(self):
        rig = self.rig
        rig.over.turn_started()
        rig.status.begin_turn(queued=False)
        rig.over.over_him(1)
        rig.speaker.speak("the answer")
        rig.held()
        self.assertEqual(rig.stream.total, 0)
        rig.over.nothing(1)
        self.assertFalse(rig.end())
        self.assertEqual(rig.shown[:3], ["thinking", "listening", "thinking"])
        self.assertEqual(rig.stream.total, 2000)

    def test_in_the_last_moment_of_it(self):
        rig = self.rig
        rig.start()
        rig.speaker.wait()
        rig.over.over_him(1)  # all of it is out, but the turn isn't over yet
        self.assertFalse(rig.end())
        self.assertNotEqual(rig.shown[-1], "idle")  # Tudor is talking
        rig.hear(1, HIM)
        self.assertEqual(rig.queued, ["x"])
        rig.start()
        self.assertFalse(rig.end())  # not held, nor cut off by a line that's done with

    def test_a_hush_after_he_was_done(self):
        rig = self.rig
        rig.start()
        rig.speaker.wait()
        rig.over.over_him(1)
        rig.end()
        rig.hear(1, HUSH)
        self.assertEqual((rig.queued, rig.hushes), ([], 1))

    def test_between_turns_nobody_is_paused(self):
        rig = self.rig
        rig.over.over_him(1)
        rig.start()
        self.assertFalse(rig.end())

    def test_a_signal_after_its_line_is_too_late(self):
        rig = self.rig
        rig.start()
        rig.hear(1, HIM)
        rig.over.over_him(1)
        rig.over.nothing(2)
        rig.over.over_him(2)
        self.assertFalse(rig.end())

    def test_an_utterance_lost_long_ago_holds_nobody_up(self):
        rig = self.rig
        rig.start()
        rig.speaker.wait()
        rig.over.over_him(1)
        rig.end()
        rig.now += 60
        rig.start()
        self.assertFalse(rig.end())
        self.assertNotIn("listening", rig.shown[-2:])

    def test_a_second_line_while_the_first_ones_turn_winds_down(self):
        rig = self.rig
        rig.start(pause_at=1000)
        rig.hear(1, HIM, "first")
        rig.over.over_him(2)  # e.g. a tool is still running
        rig.hear(2, HIM, "second")
        self.assertTrue(rig.end())
        self.assertEqual(rig.queued, ["first", "second"])
        rig.start()
        self.assertFalse(rig.end())

    def test_never_mind_takes_back_the_line_he_was_cut_off_by(self):
        for hush, taken_back in (("Never mind.", True), ("Appy, stop.", True), ("Shut up.", True),
                                 ("Wait.", False), ("Okay, okay.", False), ("Freeze!", False)):
            with self.subTest(hush=hush):
                rig = Rig(self)
                rig.start(pause_at=1000)
                rig.hear(1, HIM, "turn on the printer light")
                rig.over.speech(2)  # a tool of the first turn still runs
                rig.hear(2, HUSH, hush)
                rig.hear(3, None, "said before he spoke")
                self.assertTrue(rig.end())
                self.assertEqual(rig.withdrawn, [1] if taken_back else [])
                self.assertEqual(rig.over.hush, hush if taken_back else "")
                self.assertEqual(rig.hushes, int(taken_back))
                rig.start()  # the next turn's own line isn't this one's to take back
                rig.end()
                rig.hear(4, HUSH, "Never mind.")
                self.assertEqual(rig.withdrawn, [1] if taken_back else [])

    def test_it_takes_back_only_what_was_said_before_it(self):
        rig = Rig(self)
        rig.start(pause_at=1000)
        rig.over.speech(2)
        rig.hear(2, HIM, "turn on the printer light")
        rig.hear(1, HUSH, "Never mind.")  # said first, and longer with Whisper
        self.assertTrue(rig.end())
        self.assertEqual(rig.withdrawn, [])

    def test_and_just_after_that_turn(self):
        rig = Rig(self)
        rig.start(pause_at=1000)
        rig.hear(1, HIM, "turn on the printer light")
        rig.over.speech(2)
        rig.end()
        rig.hear(2, HUSH, "Never mind.")
        self.assertEqual(rig.withdrawn, [1])

    def test_every_order_of_events_ends_with_nobody_paused(self):
        # a storm of signals, lines and noises from several threads, over many short turns
        rig = self.rig
        stop = threading.Event()
        counter = iter(range(1, 10_000_000))

        def ear(n):
            verdicts = (HIM, HUSH, OTHERS, None)
            while not stop.is_set():
                u = next(counter)
                rig.over.speech(u)
                if u % 3:
                    rig.over.over_him(u)
                time.sleep(0.0005 * (u % 4))
                verdict = verdicts[(u * 7 + n) % 4]
                rig.over.nothing(u) if verdict is None else rig.hear(u, verdict)
        ears = [threading.Thread(target=ear, args=(n,), daemon=True) for n in range(3)]
        for t in ears:
            t.start()
        for _ in range(60):
            rig.over.turn_started()
            rig.status.begin_turn(queued=False)
            for line in ("one two", "three", "four five six"):
                rig.speaker.speak(line)
            rig.status.set_phase("idle")
            rig.end()
        stop.set()
        for t in ears:
            t.join(5)
        rig.start()
        self.assertFalse(rig.end())
        self.assertFalse(rig.speaker._held)
        self.assertEqual(rig.shown[-1], "idle")


class MusicTests(unittest.TestCase):
    """The music's holds, with the real Ducker and OverHim: whatever comes of it, none is left."""

    def setUp(self):
        import main
        from dj import Ducker

        class Ear:
            left_open = stayed_open = False
            utterance = 0
        self.rig, self.ear = Rig(self), Ear()
        self.ducker = Ducker(mock.Mock(players=[]))
        self.over_him = main.OverHim(self.ear, lambda: self.ducker.release("user"), lambda: None)
        rig, status_audio = self.rig, self.rig.status.set_audio

        def on_audio(state):  # as main.py's
            status_audio(state)
            if state == "silent":
                self.ducker.release("appy")
            elif state != "paused":
                self.ducker.hold("appy")
                self.over_him.release_user()
        rig.speaker._activity._on_change = on_audio
        rig.over.on_pause = lambda: (self.ducker.hold("user"), rig.paused())
        rig.over.on_hushed = lambda line: None if self.over_him.talking() else self.ducker.release("user")
        rig.over.on_lost = self.over_him.settled

    def holds(self):
        self.ducker.flush()
        return set(self.ducker._reasons)

    def talked_over(self):
        self.ear.left_open = self.ear.stayed_open = True
        self.ear.utterance = 1
        self.rig.start(pause_at=1500)
        self.assertEqual(self.holds(), {"appy", "user"})

    def end(self):
        self.rig.end()
        self.ear.left_open = False
        self.over_him.release_user()

    def test_noise(self):
        self.talked_over()
        self.over_him.settled(1)
        self.ducker.release("user")  # the ear's on_speech_discarded
        self.rig.over.nothing(1)
        self.end()
        self.assertEqual(self.holds(), set())

    def test_no_word_from_the_ear(self):
        self.talked_over()
        self.rig.now += GIVE_UP_S + 1
        self.end()
        self.assertEqual(self.holds(), set())

    def test_a_hush(self):
        self.talked_over()
        self.over_him.settled(1)
        self.rig.hear(1, HUSH)
        self.end()
        self.assertEqual(self.holds(), set())

    def test_his_line_keeps_it_down_until_its_own_turn_is_over(self):
        self.talked_over()
        self.rig.hear(1, HIM)
        self.end()
        self.assertEqual(self.holds(), {"user"})
        self.over_him.settled(1)  # taken off the queue
        self.rig.start("the answer")
        self.end()
        self.assertEqual(self.holds(), set())


class WhoForTests(unittest.TestCase):
    """main.who_for: a line said over him, sorted before its turn comes."""

    def who_for(self, line, mode="banter", music="ok"):
        import main
        from robots.router import Router
        return main.who_for(line, music, Router(lambda: mode).peek)

    def test_his_line_a_hush_or_neither(self):
        for line, verdict in (("What's the weather?", HIM), ("Appy, stop.", HUSH), ("Whoa, stop!", HUSH),
                              ("Hold it.", HUSH), ("Appy.", HIM), ("Dummy, stop!", OTHERS), ("Stop moving.", OTHERS),
                              ("Stop the music.", HIM), ("Yes, do that.", HIM)):
            self.assertEqual(self.who_for(line), verdict, line)

    def test_in_focus_a_line_begun_before_his_turn_isnt_an_answer_to_it(self):
        import main
        from robots.router import Router
        now = [100.0]
        router = Router(lambda: "focus", clock=lambda: now[0])
        began, now[0] = now[0], 101.0  # to somebody else, and then an alarm goes off
        router.turn_started()
        now[0] = 103.0
        line = "I'll call you back about the parts tomorrow."
        self.assertEqual(main.who_for(line, "ok", router.peek, 103.0, began), OTHERS)
        self.assertEqual(main.who_for(line, "ok", router.peek, 103.0, 102.0), HIM)

    def test_a_lyric_isnt_his(self):
        self.assertEqual(self.who_for("Stop.", music="drop"), OTHERS)
        self.assertEqual(self.who_for("Baby, come back.", music="drop"), OTHERS)

    def test_in_focus_a_line_for_a_robot_isnt_his(self):
        self.assertEqual(self.who_for("Dummy, wave.", mode="focus"), OTHERS)
        self.assertEqual(self.who_for("Appy, what's next?", mode="focus"), HIM)
        self.assertEqual(self.who_for("Shh.", mode="focus"), HUSH)


class HushedTests(unittest.TestCase):
    """main.hushed: a hush is never a turn, so what Tudor's turns do has to be done for it."""

    def test_a_question_he_was_asking_is_withdrawn(self):
        import main
        import tools
        question = "Delete the whole Gripper project?"
        self.addCleanup(tools.forget_question)

        def then_okay():
            tools.new_turn("Okay.")
            return tools.forced_call("Okay.", frozenset(), last_reply=question)
        tools._ask_first("desk", {"action": "delete_project", "project": "gripper"}, question)
        self.assertIsNotNone(then_okay())  # what it would do
        tools._ask_first("desk", {"action": "delete_project", "project": "gripper"}, question)
        main.hushed("Never mind.", mock.Mock())
        self.assertIsNone(then_okay())

    def test_shut_up_over_a_remark_gives_an_hour_of_quiet(self):
        import main
        from presence.remarks import LIVELY, Remarks
        for line, most in (("Shut up.", 1), ("Shh.", 2)):
            with self.subTest(line=line):
                now, due = [1000.0], []

                def on_due(kind, place, *_):  # main.py's turn: it's cut off by the hush
                    due.append(round(now[0] - 1000))
                    remarks.turn_started()
                    said = main.got_across("remark", "You have been", line, [Spoken("You have been here a while, sir.", 0.4)])
                    remarks.appy_spoke("remark")
                    remarks.turn_done()
                    remarks.result(said, "You have been")
                    main.hushed(line, mock.Mock(replied=remarks.replied))
                remarks = Remarks(on_due, lambda: "banter", LIVELY, clock=lambda: now[0], log=lambda s: None)
                for place, seconds in (("desk", 300), ("workbench", 1800)):
                    for _ in range(seconds):
                        now[0] += 1
                        remarks.tick(place)
                self.assertTrue(1 <= len(due) <= most, due)

    def test_what_counts_as_said(self):
        import main
        half, most = [Spoken("The print has finished, sir.", 0.4)], [Spoken("The print has finished, sir.", 0.9)]
        self.assertTrue(main.got_across("printer", None, "", half))  # not cut off at all
        for hush in ("", "Shh."):
            self.assertFalse(main.got_across("printer", "The print", hush, half))
            self.assertTrue(main.got_across("printer", "The print has finished", hush, most))
            self.assertFalse(main.got_across("presence", "Welcome back", hush, most))  # its news comes after
        self.assertFalse(main.got_across("remark", "The print", "", half))
        self.assertTrue(main.got_across("remark", "", "Shh.", []))  # enough of that one, heard or not


class DropQueuedTests(unittest.TestCase):
    def test_only_that_source(self):
        import main
        turns = queue.Queue()
        for item in (("redo", "a"), ("voice", "b"), ("redo", "c"), ("alarm", "d")):
            turns.put(item)
        main.drop_queued(turns, "redo")
        self.assertEqual([turns.get_nowait()[1] for _ in range(turns.qsize())], ["b", "d"])

    def test_the_lines_he_took_back_but_never_a_robots_stop(self):
        import main
        turns = queue.Queue()
        for item in (("voice", "lamp on", None, 3), ("voice", "Dummy, stop!", None, 4), ("voice", "and?", None, 5),
                     ("text", "typed", 1.0), ("voice", "hello", None, 2)):
            turns.put(item)
        main.take_back(turns, [3, 4, 5])
        self.assertEqual([turns.get_nowait()[1] for _ in range(turns.qsize())], ["Dummy, stop!", "typed", "hello"])


class WiringTests(unittest.TestCase):
    """main.py's side, read from its source: main() can't run in a test."""

    def setUp(self):
        import inspect

        import main
        self.src = inspect.getsource(main.main)

    def test_every_turn_can_be_talked_over(self):
        src = self.src
        self.assertEqual(src.count("talked_over.turn_started()"), 4)  # a ready line, bye, his own, Tudor's
        self.assertEqual(src.count("talked_over.turn_over()"), 4)
        for turn in src.split("talked_over.turn_started()")[1:]:
            order = [turn.index(step) for step in ("ear.pause()", "speaker.wait()", "cut_off()",
                                                   "over_him.turn_over()", "talked_over.turn_over()")]
            self.assertEqual(order, sorted(order))
        self.assertIn("talked_over.turn_over", src[src.index("def recover():"):src.index("def one_turn():")])

    def test_the_ear_the_speaker_and_the_agent_are_told(self):
        for line in ("speaker.on_held = talked_over.tick", "ear.on_nothing = talked_over.nothing",
                     "ear.on_over_him = talked_over.over_him", "agent.cut = talked_over.cut",
                     "talked_over.speech(ear.utterance)", "on_part=own_words.part", "quick=fall_silent"):
            self.assertIn(line, self.src)
        self.assertIn('robots.peek, getattr(spoken, "queued", None), began)', self.src)

    def test_one_switch_turns_it_off(self):
        self.assertIn('fall_silent = os.getenv("APPY_FALL_SILENT", "1").strip() != "0"', self.src)
        for line, switch in (("        ear.on_over_him = ", "if fall_silent and not only_stop:"),
                             ("        agent.cut = ", "if fall_silent:")):
            before = self.src[:self.src.index(line)].rstrip().splitlines()[-1]
            self.assertIn(switch, before)

    def test_only_stop_words_unless_asked_for_all(self):
        self.assertIn('only_stop = fall_silent and os.getenv("APPY_TALK_OVER", "stop").strip().lower() != "all"', self.src)
        self.assertIn("sort_heard(spoken, own_words, robots.heard_now, only_stop)", self.src)
        self.assertIn("only_stop=only_stop", self.src[self.src.index("talked_over = "):self.src.index("speaker.on_held")])

    def test_paused_the_music_stays_down(self):
        audio = self.src[self.src.index("def on_audio("):self.src.index("speaker = Speaker(")]
        self.assertIn('elif state != "paused":', audio)

    def test_a_hush_is_seen_to(self):
        self.assertIn("hushed(line, presence)", self.src[self.src.index("def on_hushed("):self.src.index("talked_over = ")])

    def test_what_was_cut_off_isnt_told(self):
        src = self.src
        self.assertIn("said = got_across(source, heard, talked_over.hush, speaker.said())", src)
        self.assertEqual(src.count("result(said, cut=heard is not None, hushed=bool(talked_over.hush))"), 2)
        self.assertEqual(src.count("hello_result(said, hushed=bool(talked_over.hush))"), 2)
        own = src[src.index("said, heard = False, None"):]  # the hush's quiet hour comes after what it hushed
        self.assertLess(own.index("claude_news.hello_result("), own.index("talked_over.turn_over()"))
        self.assertIn('elif source == "startup" and starts and heard is None', src)
        self.assertIn('if heard is None and not his_next_waits(turn_queue, "presence")', src)


if __name__ == "__main__":
    unittest.main()
