"""voice.Speaker paused, going on and cut off: real threads, a made-up voice and sound card."""
import contextlib
import io
import threading
import time
import unittest
from unittest import mock

import numpy as np

import voice
from speech_text import up_to
from tests.fakes import FakeKokoro, FakeStream, make_speaker


def quietly(case):
    out = io.StringIO()
    ctx = contextlib.redirect_stdout(out)
    ctx.__enter__()
    case.addCleanup(ctx.__exit__, None, None, None)
    return out


def until(check, seconds=5.0):
    end = time.monotonic() + seconds
    while not check():
        if time.monotonic() > end:
            raise AssertionError("it never came")
        time.sleep(0.002)


class PauseTests(unittest.TestCase):
    def setUp(self):
        self.out = quietly(self)
        self.states, self.texts, self.parts = [], [], []
        self.stream, self.kokoro = FakeStream(), FakeKokoro()
        self.speaker = make_speaker(self.stream, self.kokoro, on_audio=self.states.append,
                                    on_text=self.texts.append, on_part=self.parts.append)
        self.addCleanup(self.speaker.close)

    def at(self, samples, do):
        """`do` when the sound card has been given `samples` more."""
        self.stream.when(self.stream.total + samples, do)

    def held(self):
        until(lambda: self.speaker._waiting)

    def test_a_whole_line_comes_out_as_it_was_made(self):
        self.speaker.speak("one two three four")
        self.speaker.speak("five six")
        self.speaker.wait()
        want = np.concatenate([self.kokoro.audio("one two three four"), self.kokoro.audio("five six")])
        np.testing.assert_array_equal(self.stream.sound(), want)
        self.assertEqual(self.states, ["queued", "playing", "silent"])

    def test_it_is_written_in_blocks_of_a_few_ms(self):
        self.speaker.speak("one two three four")
        self.speaker.wait()
        self.assertLessEqual(max(map(len, self.stream.writes)), voice.RATE * 0.01)

    def test_paused_within_two_blocks_with_a_fade_and_nothing_lost(self):
        self.at(2000, self.speaker.hold)
        self.speaker.speak("one two three four")
        self.held()
        given = self.stream.total
        self.assertLessEqual(given - 2000, 2 * voice.BLOCK)
        tail = self.stream.writes[-1]
        self.assertLess(abs(tail[-1]), 0.01)  # it doesn't click
        time.sleep(0.15)
        self.assertEqual(self.stream.total, given)  # silent
        self.assertEqual(self.states, ["queued", "playing", "paused"])
        self.speaker.carry_on()
        self.speaker.wait()
        self.assertEqual(self.states, ["queued", "playing", "paused", "playing", "silent"])
        # the block that faded out comes again, fading in: all else is there once, in order
        full, sound = self.kokoro.audio("one two three four"), self.stream.sound()
        self.assertEqual(len(sound), len(full) + voice.BLOCK)
        cut = given - voice.BLOCK
        np.testing.assert_array_equal(sound[:cut], full[:cut])
        np.testing.assert_array_equal(sound[given + voice.BLOCK:], full[given:])

    def test_what_was_heard_is_told_and_the_whole_of_it_when_he_goes_on(self):
        self.at(2100, self.speaker.hold)  # of 4 words of 1000 samples
        self.speaker.speak("aaa bbb ccc ddd")
        self.held()
        self.assertEqual((self.texts, self.parts), (["aaa bbb ccc ddd"], ["aaa bbb ccc"]))
        self.speaker.carry_on()
        self.speaker.wait()
        self.assertEqual(self.parts, ["aaa bbb ccc", "aaa bbb ccc ddd"])

    def test_a_line_is_told_only_once_it_plays(self):
        self.speaker.hold()
        self.speaker.speak("one two")
        self.held()
        self.assertEqual(self.texts, [])
        self.assertEqual(self.states, ["queued"])
        self.speaker.carry_on()
        self.speaker.wait()
        self.assertEqual(self.texts, ["one two"])

    def test_paused_between_two_lines(self):
        self.at(2000, self.speaker.hold)  # the first line's very last sample
        self.speaker.speak("one two")
        self.speaker.speak("three")
        self.held()
        self.assertEqual(self.stream.total, 2000)
        self.assertEqual(self.states[-1], "paused")
        self.assertEqual(self.texts, ["one two"])
        self.speaker.carry_on()
        self.speaker.wait()
        self.assertEqual(self.texts, ["one two", "three"])

    def test_paused_and_let_go_again_at_once(self):
        def blink():
            self.speaker.hold()
            self.speaker.carry_on()
        self.at(1500, blink)
        self.speaker.speak("one two three")
        self.speaker.wait()
        self.assertEqual(self.states, ["queued", "playing", "paused", "playing", "silent"])
        np.testing.assert_array_equal(self.stream.sound(), self.kokoro.audio("one two three"))

    def test_cut_off_drops_the_rest_the_queue_and_what_is_being_made(self):
        making, go = threading.Event(), threading.Event()

        def slow(text):
            if text == "second line":
                making.set()
                go.wait(5)
        self.kokoro.before = slow
        self.at(1500, self.speaker.hold)
        self.speaker.speak("one two three")
        self.held()
        self.speaker.speak("second line")
        self.speaker.speak("third line")
        self.assertTrue(making.wait(5))
        self.speaker.cut()
        self.speaker.speak("still coming from the model")
        go.set()
        self.speaker.wait()
        self.assertEqual(self.texts, ["one two three"])
        self.assertEqual(self.states[-1], "silent")
        self.assertNotIn("third line", self.kokoro.made)  # not even made
        said = self.speaker.said()
        self.assertEqual([s.text for s in said], ["one two three", "second line", "third line"])
        self.assertAlmostEqual(said[0].share, 0.5, delta=0.05)
        self.assertEqual([s.share for s in said[1:]], [0, 0])

    def test_cut_off_without_a_pause_fades_too(self):
        self.at(1500, self.speaker.cut)
        self.speaker.speak("one two three")
        self.speaker.wait()
        self.assertLess(self.stream.total, 1500 + 2 * voice.BLOCK + 1)
        self.assertLess(abs(self.stream.writes[-1][-1]), 0.01)
        self.assertEqual(self.parts, ["one two"])

    def test_the_next_turn_speaks_again(self):
        self.speaker.cut()
        self.speaker.speak("not this")
        self.speaker.begin()
        self.speaker.speak("but this")
        self.speaker.wait()
        self.assertEqual(self.texts, ["but this"])
        self.assertEqual([(s.text, s.share) for s in self.speaker.said()], [("but this", 1.0)])

    def test_a_pause_reaches_into_the_next_turn(self):
        self.speaker.hold()
        self.speaker.begin()
        self.speaker.speak("wait for it")
        self.held()
        self.assertEqual(self.stream.total, 0)
        self.speaker.carry_on()
        self.speaker.wait()

    def test_ready_made_audio_too(self):
        self.at(500, self.speaker.hold)
        self.speaker.play(self.kokoro.audio("bye sir"), "bye sir")
        self.held()
        self.speaker.cut()
        self.speaker.wait()
        self.assertEqual(self.texts, ["bye sir"])
        self.assertAlmostEqual(self.speaker.said()[0].share, 0.25, delta=0.1)
        self.speaker.play(self.kokoro.audio("bye sir"), "bye sir")
        self.speaker.wait()
        self.assertEqual(self.texts, ["bye sir"])

    def test_whoever_holds_him_is_asked_while_it_lasts(self):
        asked = []

        def on_held():
            asked.append(1)
            if len(asked) == 3:
                self.speaker.carry_on()
        self.speaker.on_held = on_held
        self.at(1000, self.speaker.hold)
        self.speaker.speak("one two")
        self.speaker.wait()
        self.assertEqual(len(asked), 3)

    def test_never_held_for_good(self):
        self.speaker.on_held = lambda: 1 / 0  # whoever held him is broken: he goes on
        self.at(1000, self.speaker.hold)
        self.speaker.speak("one two")
        self.speaker.wait()
        self.speaker.on_held = None
        self.speaker.hold_max_s = 0.1
        self.speaker.hold()
        self.speaker.speak("three")
        self.speaker.wait()
        self.assertEqual(self.states[-1], "silent")

    def test_closed_he_is_silent_and_done_with_the_sound_card(self):
        # still writing to it while Python ends PortAudio is a crash (SIGSEGV), and seconds of core dump
        for held in (False, True):
            stream = FakeStream()
            speaker = make_speaker(stream)
            started = threading.Event()

            def write(samples, write=stream.write):
                started.set()
                time.sleep(0.005)
                write(samples)
            stream.write = write
            if held:
                stream.when(500, speaker.hold)
            speaker.speak("one two three four five six seven eight nine ten")
            speaker.speak("and this")
            self.assertTrue(started.wait(5))
            if held:
                until(lambda: speaker._waiting)
            speaker.close()
            self.assertTrue(stream.closed, f"held: {held}")
            self.assertLess(stream.total, 5000)

    def test_switched_off_a_line_is_written_whole(self):
        stream = FakeStream()
        speaker = make_speaker(stream, self.kokoro, quick=False)
        self.addCleanup(speaker.close)
        speaker.speak("one two three")
        speaker.wait()
        self.assertEqual(len(stream.writes), 1)


class BrokenSoundTests(unittest.TestCase):
    """The sound card goes, or isn't there: he's quiet for as long as that lasts, and no turn hangs."""

    def setUp(self):
        self.out = quietly(self)
        self.streams, self.states = [], []
        self.missing = 0  # how many more times it doesn't open
        patched = mock.patch("voice.REOPEN_S", 0.02)
        patched.start()
        self.addCleanup(patched.stop)

    def open(self):
        if self.missing:
            self.missing -= 1
            raise OSError("no output device")
        self.streams.append(FakeStream())
        return self.streams[-1]

    def speaker(self, **kwargs):
        from voice import Speaker
        speaker = Speaker(kokoro=FakeKokoro(), open_stream=self.open, on_audio=self.states.append, **kwargs)
        self.addCleanup(speaker.close)
        return speaker

    def wait(self, speaker):
        done = threading.Event()
        threading.Thread(target=lambda: (speaker.wait(), done.set()), daemon=True).start()
        self.assertTrue(done.wait(5), "wait() hangs")

    def test_it_goes_in_the_middle_of_a_line(self):
        speaker = self.speaker()
        until(lambda: self.streams)
        self.streams[0].when(1000, lambda: 1 / 0)
        speaker.speak("one two three")
        speaker.speak("four")
        self.wait(speaker)
        first, second = self.streams
        self.assertTrue(first.closed)
        self.assertEqual(second.total, 4000 - first.total + voice.BLOCK)  # on from there: none of it lost
        self.assertEqual(self.states[-1], "silent")
        self.assertEqual(speaker.said()[1].share, 1)

    def test_none_at_the_start_and_one_later(self):
        self.missing = 1
        speaker = self.speaker()
        until(lambda: not self.missing)
        time.sleep(0.05)
        speaker.speak("one two")
        self.wait(speaker)
        self.assertEqual(self.streams[0].total, 2000)

    def test_none_at_all(self):
        self.missing = 10**6
        speaker = self.speaker()
        for _ in range(2):
            speaker.speak("one two")
            speaker.speak("three")
            self.wait(speaker)
            self.assertEqual(self.states[-1], "silent")
        self.assertIn("no output device", self.out.getvalue())
        self.missing = 0
        time.sleep(0.05)
        speaker.speak("back again")
        self.wait(speaker)
        self.assertEqual(self.streams[0].total, 2000)

    def test_a_broken_listener_costs_neither_the_voice_nor_the_turn(self):
        def broken(*_):
            raise RuntimeError("the overlay is gone")
        from voice import Speaker
        speaker = Speaker(kokoro=FakeKokoro(), open_stream=self.open, on_audio=broken, on_text=broken, on_part=broken)
        self.addCleanup(speaker.close)
        for _ in range(2):
            speaker.speak("one two")
            self.wait(speaker)
        self.assertEqual(self.streams[0].total, 4000)

    def test_a_line_that_cant_be_made(self):
        speaker = self.speaker()
        speaker.kokoro.before = lambda text: 1 / 0 if text == "bad" else None
        speaker.speak("bad")
        speaker.speak("good")
        self.wait(speaker)
        self.assertEqual([s.share for s in speaker.said()], [0, 1])
        self.assertEqual(self.states[-1], "silent")


class LoadTests(unittest.TestCase):
    def test_one_espeak_for_every_line(self):
        # kokoro-onnx loads a new copy of it for each and never lets go: 6 MB a sentence, a gigabyte in 80 turns
        tokenizer = mock.Mock(normalize_text=str.strip, vocab=set("abc"))
        kokoro = mock.Mock(tokenizer=tokenizer)
        kokoro.sess.get_providers.return_value = []
        made, inside = [], []

        class Espeak:
            def __init__(self, lang, **_):
                time.sleep(0.02)
                made.append(lang)

            def phonemize(self, lines):  # espeak is one set of globals: never two at once
                inside.append(1)
                self.most = max(getattr(self, "most", 0), len(inside))
                time.sleep(0.005)
                inside.pop()
                most.append(self.most)
                return lines
        most = []
        with mock.patch.object(voice, "Kokoro", return_value=kokoro), mock.patch.object(voice.ort, "preload_dlls"), \
                mock.patch("phonemizer.backend.EspeakBackend", Espeak), mock.patch.dict("os.environ", ONNX_PROVIDER=""):
            loaded = voice.Speaker._load()
            threads = [threading.Thread(target=lambda: loaded.tokenizer.phonemize("abc", "en-us")) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
        self.assertEqual((made, len(most), max(most, default=0)), (["en-us"], 6, 1))


class UpToTests(unittest.TestCase):
    def test_the_words_that_had_begun(self):
        self.assertEqual(up_to("The print is done in ten minutes.", 0.0), "")
        self.assertEqual(up_to("The print is done in ten minutes.", 0.01), "The")
        self.assertEqual(up_to("The print is done in ten minutes.", 0.5), "The print is done")
        self.assertEqual(up_to("The print is done in ten minutes.", 1.0), "The print is done in ten minutes.")
        self.assertEqual(up_to("", 0.5), "")


if __name__ == "__main__":
    unittest.main()
