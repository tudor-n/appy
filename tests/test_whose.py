"""whose.py on made-up sounds: a voice is a buzz with a moving pitch and moving formants, the room a
delay with a tail. No mic, no parec, no models. How well it does on real sound: dev/whose_eval.py."""
import contextlib
import io
import queue
import threading
import time
import unittest

import numpy as np

from whose import CHUNK, RATE, Limits, Reference, Whose


def talk(seconds, seed, pitch=110.0):
    """Something like speech, about -20 dB while it sounds."""
    rng = np.random.default_rng(seed)
    n = int(seconds * RATE)
    knots = int(seconds * 5) + 2
    at = np.linspace(0, knots - 1, n)

    def moving(low, high):
        return np.interp(at, np.arange(knots), rng.uniform(low, high, knots))
    phase = 2 * np.pi * np.cumsum(pitch * moving(0.8, 1.35)) / RATE
    formants = [(moving(300, 800), 120), (moving(900, 2200), 200), (moving(2300, 3000), 300)]
    out = np.zeros(n)
    for h in range(1, 30):
        f = h * pitch
        size = sum(np.exp(-((f - centre) / width) ** 2) for centre, width in formants) + 0.03
        out += np.sin(h * phase) * size
    syllables = np.clip(np.sin(2 * np.pi * 2.2 * np.arange(n) / RATE + rng.uniform(0, 6)) + 0.6, 0, 1)
    out *= syllables
    return (out * 0.1 / np.sqrt(np.mean(out ** 2) + 1e-12)).astype(np.float32)


def silence(seconds):
    return np.zeros(int(seconds * RATE), dtype=np.float32)


def room(played, gain_db, seed=0, delay=0.045):
    """What a mic hears of `played`: later, with a tail, and quieter or louder in each band."""
    rng = np.random.default_rng(seed)
    n = int(0.2 * RATE)
    h = rng.normal(0, 0.1, n) * 10 ** (-3 * np.arange(n) / n)
    h[0] = 1
    h = np.concatenate([np.zeros(int(delay * RATE)), h])
    size = 1 << int(np.ceil(np.log2(len(played) + len(h))))
    return np.fft.irfft(np.fft.rfft(played, size) * np.fft.rfft(h, size), size)[:len(played)] * 10 ** (gain_db / 20)


class Scene:
    """Plays a whole take through a Whose, chunk by chunk, as the ear and the reference's thread do."""

    def __init__(self, whose=None, left=True):
        self.whose, self.left, self.now = whose or Whose(), left, 100.0
        self.rng = np.random.default_rng(7)

    def run(self, played, mic, voiced, left_db=-20.0, reference=True, ppm=0.0, own=None):
        """`mic`: the echo in the right channel (the left has it `left_db` lower); `own`: a person in the
        room (6 dB lower on the left). `voiced`: the voice detector's answer all along, or one a chunk.
        Returns the seconds until it was sure it's a person (None: it never was)."""
        own = np.zeros_like(mic) if own is None else own
        hiss = self.rng.normal(0, 0.0004, (2, len(mic)))
        right = (mic + own + hiss[0]).astype(np.float32)
        left = (mic * 10 ** (left_db / 20) + own * 0.5 + hiss[1]).astype(np.float32)
        if ppm:  # the reference's clock is slow: fewer samples, each a little later
            played = np.interp(np.arange(0, len(played) - 1, 1 + ppm / 1e6), np.arange(len(played)), played)
        sure, start = None, self.now
        for i in range(len(right) // CHUNK):
            part = slice(i * CHUNK, (i + 1) * CHUNK)
            self.now += CHUNK / RATE
            if reference and len(played[part]) == CHUNK:
                self.whose.played(played[part].astype(np.float32), start + (self.now - start) * (1 + ppm / 1e6))
            voice = voiced if np.isscalar(voiced) or voiced is None else voiced[i]
            self.whose.heard(right[part], left[part] if self.left else None, voice, self.now)
            if sure is None and self.whose.sure:
                sure = (i + 1) * CHUNK / RATE
        return sure

    def learn(self, gain_db=-15.0, seconds=12.0, **more):
        """Some of Appy's talk that the voice detector doesn't take for a voice, and a pause."""
        played = talk(seconds, 1)
        self.run(played, room(played, gain_db), 0.1, **more)
        self.run(silence(1.0), silence(1.0), 0.0, **more)
        return self


class WhoseTests(unittest.TestCase):
    def test_what_is_left_of_appys_voice_is_his(self):
        scene = Scene().learn()
        scene.whose.begin()
        played = talk(3, 2)
        self.assertIsNone(scene.run(played, room(played, -15), 0.9))
        self.assertEqual(scene.whose.label(talking=True), "appy")
        self.assertEqual(scene.whose.label(talking=False), "speakers")

    def test_his_voice_as_loud_as_a_person_is_still_his(self):
        # live, 31 Dec: 2.8 s of him came through as loud as Tudor
        for seed in range(2, 8):
            scene = Scene().learn()
            scene.whose.begin()
            played = talk(3, seed)
            self.assertIsNone(scene.run(played, room(played, 2), 0.9, left_db=-8), seed)
            self.assertEqual(scene.whose.label(talking=True), "appy", seed)

    def test_tudor_over_him_is_noticed_soon(self):
        for seed in range(2, 8):
            scene = Scene().learn()
            scene.run(played := talk(1, seed + 20), room(played, -15), 0.1)
            scene.whose.begin()
            played = talk(3, seed)
            sure = scene.run(played, room(played, -15), 0.9, own=talk(3, seed + 50, pitch=140) * 0.8)
            self.assertIsNotNone(sure, seed)
            self.assertLess(sure, 0.8, seed)
            self.assertEqual(scene.whose.label(talking=True), "tudor", seed)

    def test_too_short_to_tell_but_nobody_else_in_it(self):
        # live, 1 Jan: "Skip." of his "It's skipped.", too little of it to match, skipped a song
        def line(person=0, reference=True, own=None):
            scene = Scene().learn()
            scene.whose.begin()
            played = talk(0.5, 2)
            voiced = [0.9] * 4 + [0.1] * 20
            scene.run(played, room(played, -15), voiced, reference=reference, own=own)
            scene.whose._most = max(scene.whose._most, person)
            return scene.whose
        self.assertEqual(line().label(talking=True), "appy?")
        self.assertIsNone(line().label(talking=False))  # nobody asks that of a song's
        most = Limits().maybe_person_chunks
        self.assertEqual(line(person=most).label(talking=True), "appy?")
        self.assertIsNone(line(person=most + 1).label(talking=True))  # Tudor's had 3 or more, 31 Dec
        self.assertIsNone(line(reference=False).label(talking=True))  # nothing to compare with
        self.assertNotIn(line(own=talk(0.5, 60, pitch=150)).label(talking=True), ("appy", "appy?"))

    def test_not_even_maybe_his_before_anything_was_compared(self):
        whose = Whose()
        self.assertIsNone(whose.label(talking=True))

    def test_why_it_cant_say(self):
        scene = Scene().learn()
        scene.whose.begin()
        played = talk(0.5, 2)
        scene.run(played, room(played, -15), [0.9] * 4 + [0.1] * 20)
        self.assertRegex(scene.whose.why, r"^4 chunks of a voice, a person's in 0 of 9 \(\d is sure\), like what's "
                                          r"played -?\d\.\d\d, compared 100 %$")

    def test_tudor_the_voice_detector_hardly_notices(self):
        # live over a song it answers 0.1 or 0.2 to Tudor at full loudness, and 0 to the song
        for voice, there in ((0.15, True), (0.0, False)):
            scene = Scene().learn()
            scene.whose.begin()
            played = talk(3, 4)
            sure = scene.run(played, room(played, -15), voice, own=talk(3, 60, pitch=150))
            self.assertEqual(sure is not None, there, voice)

    def test_it_takes_more_until_the_canceller_has_learned(self):
        # live: Appy's first lines come through 10 dB louder than all later ones
        limits = Limits()
        for seconds, need in ((3, limits.need_new), (2 * limits.new_chunks * CHUNK / RATE, limits.need)):
            scene = Scene()
            played = talk(seconds, 1)
            scene.run(played, room(played, -15), 0.1)
            self.assertEqual(scene.whose.need, need)
        scene.whose.lost()  # a new recording: maybe a board that was plugged in just now
        scene.run(played := talk(1, 2), room(played, -15), 0.1)
        self.assertEqual(scene.whose.need, limits.need_new)

    def test_silence_teaches_the_canceller_nothing(self):
        scene = Scene()
        scene.run(silence(30), silence(30), 0.0)
        scene.run(played := talk(1, 2), room(played, -15), 0.1)
        self.assertEqual(scene.whose.need, Limits().need_new)

    def test_talking_is_only_while_he_does(self):
        scene = Scene().learn()
        scene.whose.begin()
        scene.run(silence(2), silence(2), 0.9, own=talk(2, 5))
        scene.run(silence(1), silence(1), 0.0)
        self.assertTrue(scene.whose.sure)
        self.assertFalse(scene.whose.talking or scene.whose.person)

    def test_tudor_over_a_loud_rest_of_him(self):
        scene = Scene().learn()
        scene.whose.begin()
        played = talk(4, 3)
        self.assertIsNotNone(scene.run(played, room(played, -6), 0.9, own=talk(4, 60, pitch=150) * 1.5))
        self.assertEqual(scene.whose.label(talking=True), "tudor")

    def test_tudor_with_nothing_playing(self):
        scene = Scene().learn()
        scene.whose.begin()
        self.assertIsNotNone(scene.run(silence(2), silence(2), 0.9, own=talk(2, 5)))
        self.assertEqual(scene.whose.label(talking=False), "tudor")

    def test_the_next_line_starts_from_nothing(self):
        scene = Scene().learn()
        scene.whose.begin()
        scene.run(silence(2), silence(2), 0.9, own=talk(2, 5))
        scene.run(silence(1), silence(1), 0.0)
        scene.whose.begin()
        self.assertFalse(scene.whose.sure)
        played = talk(3, 2)
        self.assertIsNone(scene.run(played, room(played, -15), 0.9))
        self.assertEqual(scene.whose.label(talking=True), "appy")

    def test_knocks_over_him_are_nobody(self):
        scene = Scene().learn()
        scene.whose.begin()
        played, knocks = talk(3, 2), silence(3)
        rng = np.random.default_rng(3)
        for at in range(4000, len(knocks) - 4000, 5200):
            knocks[at:at + 2000] += (rng.normal(0, 0.3, 2000) * np.exp(-np.arange(2000) / 300)).astype(np.float32)
        self.assertIsNone(scene.run(played, room(played, -15), 0.9, own=knocks))
        self.assertNotEqual(scene.whose.label(talking=True), "tudor")

    # ---------- when it can't say ----------
    def test_no_reference_is_dont_know(self):
        scene = Scene().learn(reference=False)
        scene.whose.begin()
        self.assertIsNone(scene.run(silence(2), silence(2), 0.9, own=talk(2, 5), reference=False))
        self.assertIsNone(scene.whose.label(talking=True))

    def test_a_reference_that_stops_is_dont_know(self):
        scene = Scene().learn()
        scene.whose.begin()
        played = talk(3, 2)
        self.assertIsNone(scene.run(played, room(played, 2), 0.9, reference=False))
        self.assertIsNone(scene.whose.label(talking=True))

    def test_one_that_comes_back_is_used_again(self):
        scene = Scene().learn()
        scene.run(played := talk(3, 2), room(played, -15), 0.1, reference=False)
        scene.whose.lost()  # as the thread that records it says
        scene.learn()
        scene.whose.begin()
        self.assertIsNone(scene.run(played := talk(3, 4), room(played, -15), 0.9))
        self.assertEqual(scene.whose.label(talking=True), "appy")

    def test_nothing_learned_yet_is_dont_know(self):
        scene = Scene()
        scene.whose.begin()
        played = talk(1, 2)
        self.assertIsNone(scene.run(played, room(played, -15), 0.9, own=talk(1, 60, pitch=150)))
        self.assertIsNone(scene.whose.label(talking=True))

    def test_a_shut_ear_learns_nothing(self):
        # voice None: nobody asked the voice detector, so Tudor may be talking
        scene = Scene()
        played = talk(12, 1)
        scene.run(played, room(played, -15), None)
        self.assertFalse(scene.whose.learned)

    def test_tudor_is_never_learned_as_echo(self):
        scene = Scene().learn()
        before = scene.whose.ceiling.copy()
        played = talk(20, 9)
        scene.run(played, room(played, -15), 0.9, own=talk(20, 61, pitch=150))
        self.assertLess(np.nanmax(np.abs(scene.whose.ceiling - before)), 4)

    # ---------- what changes ----------
    def test_a_canceller_that_leaves_nothing_to_line_up_by_changes_nothing(self):
        # live: between its lapses there's only the room in the mic, and the match fades away
        scene = Scene().learn()
        played = talk(40, 3)
        scene.run(played, silence(40), 0.1)
        self.assertTrue(scene.whose.aligned)
        scene.whose.begin()
        self.assertIsNone(scene.run(played := talk(3, 4), room(played, 2), 0.9))
        self.assertEqual(scene.whose.label(talking=True), "appy")

    def test_a_reference_that_is_something_else_never_lines_up(self):
        scene = Scene()
        scene.run(talk(30, 3), room(talk(30, 77, pitch=170), -5), 0.1)
        self.assertFalse(scene.whose.aligned)

    def test_the_speakers_turned_up_is_learned(self):
        scene = Scene().learn(-20).learn(-8, seconds=25)
        scene.whose.begin()
        self.assertIsNone(scene.run(played := talk(3, 2), room(played, -8), 0.9))
        self.assertEqual(scene.whose.label(talking=True), "appy")

    def test_clocks_that_drift_apart(self):
        scene = Scene()
        quiet, loud = talk(120, 1), talk(3, 2)  # 200 ppm: 24 ms by then
        chunks = len(quiet) // CHUNK
        scene.whose.begin()
        self.assertIsNone(scene.run(
            np.concatenate([quiet, loud]), np.concatenate([room(quiet, -15), room(loud, 2)]),
            [0.1] * chunks + [0.9] * (len(loud) // CHUNK + 1), left_db=-8, ppm=200))
        self.assertEqual(scene.whose.label(talking=True), "appy")

    def test_speakers_far_behind_are_still_lined_up(self):
        # a TV's, or a longer APPY_ECHO_LATENCY_MS: his own voice was then taken for a person's
        played = talk(16.0, 3)
        scene = Scene()
        scene.run(played, room(played, -15.0, delay=0.4), True)
        self.assertTrue(scene.whose.aligned)
        self.assertAlmostEqual(scene.whose.lag_ms, 400, delta=60)

    def test_one_broken_sample_doesnt_blind_him(self):
        for broken in ("played", "mic"):
            played = talk(16.0, 3)
            mic = room(played, -15.0)
            (played if broken == "played" else mic)[20000] = np.nan
            scene = Scene()
            scene.run(played, mic, True)
            self.assertTrue(scene.whose.aligned, broken)
            self.assertTrue(np.isfinite(scene.whose._lag_sums).all() and np.isfinite(scene.whose._echo).all(), broken)

    def test_a_mic_with_one_channel(self):
        scene = Scene(left=False).learn()
        scene.whose.begin()
        self.assertIsNone(scene.run(played := talk(3, 2), room(played, 2), 0.9))
        self.assertEqual(scene.whose.label(talking=True), "appy")
        scene.whose.begin()
        self.assertIsNotNone(scene.run(played := talk(3, 4), room(played, -15), 0.9, own=talk(3, 60, pitch=150)))
        self.assertEqual(scene.whose.label(talking=True), "tudor")


class FakeParec:
    """Hands over what `say` puts in; ends when told to, or when terminated."""

    def __init__(self, cmd, deaf=False):
        self.cmd, self.deaf, self.stdout = cmd, deaf, self
        self.said, self.ended, self.killed, self.waited = queue.Queue(), threading.Event(), False, 0

    def say(self, value=0.5):
        self.said.put(np.full(CHUNK, value, np.float32).tobytes())

    def read(self, size):
        return self.said.get(timeout=5)

    def end(self):
        self.ended.set()
        self.said.put(b"")

    def terminate(self):
        if not self.deaf:
            self.end()

    def kill(self):
        self.killed = True
        self.end()

    def poll(self):
        return 0 if self.ended.is_set() else None

    def wait(self, timeout=None):
        self.waited += 1
        if not self.ended.is_set():
            import subprocess
            raise subprocess.TimeoutExpired("parec", timeout)
        return 0


class ReferenceTests(unittest.TestCase):
    """The recording of what's played, on a fake parec."""

    def setUp(self):
        self.source, self.procs, self.came, self.lost, self.now = ("out.monitor", 1), [], [], 0, 50.0
        self.deaf = False
        self.reference = Reference(lambda: self.source, lambda audio, at: self.came.append((audio[0], at)),
                                   self.on_lost, popen=self.popen, clock=lambda: self.now, look_s=0.005)
        self.addCleanup(self.end)

    def end(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.reference.stop()

    def on_lost(self):
        self.lost += 1

    def popen(self, cmd, **kwargs):
        self.procs.append(FakeParec(cmd, self.deaf))
        return self.procs[-1]

    def until(self, true):
        end = time.monotonic() + 3
        while not true():
            self.assertLess(time.monotonic(), end, "it never came")
            time.sleep(0.002)

    def start(self):
        self.reference.start()
        self.until(lambda: self.procs)

    def test_what_is_played_reaches_the_judge(self):
        self.start()
        self.procs[0].say(0.25)
        self.until(lambda: self.came)
        self.assertEqual(self.came, [(0.25, 50.0)])
        cmd = self.procs[0].cmd
        self.assertIn("--device=out.monitor", cmd)
        self.assertIn("--rate=16000", cmd)
        self.assertIn("--channels=1", cmd)
        # with its output gone, PipeWire would record something else instead: the mic, say, and then
        # everything Tudor says is "what was played"
        self.assertIn("--property=node.dont-reconnect=true", cmd)

    def test_nothing_runs_while_nothing_is_cancelled(self):
        self.source = None
        self.reference.start()
        time.sleep(0.05)
        self.assertEqual(self.procs, [])

    def test_it_ends_with_the_cancelling_and_comes_back(self):
        self.start()
        self.source = None
        self.until(lambda: self.lost == 1)
        self.assertTrue(self.procs[0].ended.is_set())
        self.assertEqual(self.procs[0].waited, 1)
        self.source = ("out.monitor", 2)
        self.until(lambda: len(self.procs) == 2)

    def test_the_same_output_made_anew_is_recorded_anew(self):
        self.start()
        self.source = ("out.monitor", 2)
        self.until(lambda: len(self.procs) == 2)
        self.assertTrue(self.procs[0].ended.is_set())

    def test_one_that_ends_is_started_again(self):
        self.start()
        self.procs[0].end()
        self.until(lambda: len(self.procs) == 2)
        self.assertEqual(self.lost, 1)

    def test_one_that_stalls_is_started_again(self):
        self.start()
        self.procs[0].say()
        self.until(lambda: self.came)
        self.now += 4
        time.sleep(0.03)
        self.assertEqual(len(self.procs), 1)
        self.now += 2
        with contextlib.redirect_stdout(io.StringIO()):
            self.until(lambda: len(self.procs) == 2)

    def test_stop_leaves_no_process(self):
        self.start()
        self.reference.stop()
        self.assertTrue(self.procs[0].ended.is_set())
        time.sleep(0.03)
        self.assertEqual(len(self.procs), 1)
        self.reference.stop()  # again does nothing

    def test_one_that_wont_end_is_killed(self):
        self.deaf = True
        self.start()
        self.reference.stop()
        self.assertTrue(self.procs[0].killed)

    def listen_in(self, value, on=True):
        from types import SimpleNamespace
        from unittest import mock

        import whose
        ear, cancel = SimpleNamespace(whose=None), SimpleNamespace(on=on, playing=("out.monitor", "7"))
        with mock.patch.dict("os.environ", {"APPY_WHOSE": value}):
            return ear, cancel, whose.listen_in(ear, cancel, popen=self.popen, look_s=0.005)

    def test_the_ear_gets_a_judge_that_hears_what_is_played(self):
        for value in ("", "1"):
            ear, cancel, reference = self.listen_in(value)
            self.addCleanup(reference.stop)
            self.until(lambda: self.procs)
            self.procs[-1].say()
            self.until(lambda: ear.whose._came)
            ear.whose = None  # it failed: nothing left to record for
            self.until(lambda: self.procs[-1].ended.is_set())
            reference.stop()

    def test_switched_off_or_with_nothing_cancelled_there_is_none(self):
        for ear, _, reference in (self.listen_in("0"), self.listen_in("", on=False)):
            self.assertIsNone(ear.whose)
            reference.stop()  # does nothing
        self.assertEqual(self.procs, [])

    def test_parec_missing_is_tried_again_and_told_once(self):
        def popen(cmd, **kwargs):
            tries.append(cmd)
            raise FileNotFoundError("parec")
        tries, out = [], io.StringIO()
        self.reference._popen = popen
        with contextlib.redirect_stdout(out):
            self.reference.start()
            self.until(lambda: len(tries) > 2)
            self.reference.stop()
        self.assertEqual(out.getvalue().count("[whose]"), 1)


if __name__ == "__main__":
    unittest.main()
