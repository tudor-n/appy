import contextlib
import io
import unittest

try:
    from hearing import filter_transcript
except ImportError as e:  # heavy audio deps (torch, faster-whisper) not installed
    filter_transcript = None
    _skip_reason = str(e)


@unittest.skipIf(filter_transcript is None, "hearing deps unavailable")
class FilterTranscriptTests(unittest.TestCase):
    def test_keeps_normal_speech(self):
        self.assertEqual(filter_transcript("  What's the weather?  "), "What's the weather?")

    def test_drops_too_short(self):
        self.assertIsNone(filter_transcript("a"))

    def test_drops_junk_phrases(self):
        self.assertIsNone(filter_transcript("Thank you."))
        self.assertIsNone(filter_transcript(" you "))

    def test_drops_repetition(self):
        self.assertIsNone(filter_transcript("go go go go go go go go"))


@unittest.skipIf(filter_transcript is None, "hearing deps unavailable")
class DiscardCallbackTests(unittest.TestCase):
    def make_ear(self, recognize):
        import queue
        from hearing import Ear

        ear = Ear.__new__(Ear)  # skip model loading
        ear.queue = queue.Queue()
        ear._utterance = 1
        self.discarded = 0
        ear.on_speech_discarded = lambda: setattr(self, "discarded", self.discarded + 1)
        ear._recognize = recognize
        return ear

    def test_reports_discard_for_latest_utterance(self):
        ear = self.make_ear(lambda audio: None)
        ear._transcribe(None, 1)
        self.assertEqual(self.discarded, 1)

    def test_ignores_discard_if_user_spoke_again(self):
        ear = self.make_ear(lambda audio: None)
        ear._transcribe(None, 0)
        self.assertEqual(self.discarded, 0)

    def test_crash_counts_as_discard(self):
        def boom(audio):
            raise RuntimeError("cuda oom")
        ear = self.make_ear(boom)
        with contextlib.redirect_stdout(io.StringIO()):
            ear._transcribe(None, 1)
        self.assertEqual(self.discarded, 1)

    def test_real_text_is_queued(self):
        ear = self.make_ear(lambda audio: "hello there")
        ear._transcribe(None, 1)
        self.assertEqual(ear.queue.get_nowait(), "hello there")
        self.assertEqual(self.discarded, 0)

    def test_text_carries_when_its_own_speech_began(self):
        # HEARING-WORKAROUND(respeaker): the next utterance often starts while Whisper is
        # still on this one; the turn loop judges each by its own start, not the latest
        ear = self.make_ear(lambda audio: "yes")
        ear._starts = {1: 12.5, 2: 20.0}
        ear._utterance = 2  # the next one has already begun
        ear._transcribe(None, 1)
        heard = ear.queue.get_nowait()
        self.assertEqual((heard, heard.began, heard.utterance), ("yes", 12.5, 1))
        self.assertEqual(ear.utterance, 2)
        self.assertNotIn(1, ear._starts)  # nothing piles up


@unittest.skipIf(filter_transcript is None, "hearing deps unavailable")
class SelfHearingTests(unittest.TestCase):
    """Appy must not hear (and answer) its own voice."""

    def test_parec_asks_for_low_latency(self):
        # parec's default buffer runs ~2s behind, so after Appy stops talking the pipe
        # would still be full of its own last sentence
        from hearing import parec_cmd

        cmd = parec_cmd(None)
        latency = [a for a in cmd if a.startswith("--latency-msec=")]
        self.assertEqual(len(latency), 1)
        self.assertLessEqual(int(latency[0].split("=")[1]), 100)
        self.assertNotIn("-d", cmd)
        self.assertEqual(parec_cmd("bluez_input.x")[-2:], ["-d", "bluez_input.x"])

    def make_ear(self):
        from hearing import Ear

        ear = Ear.__new__(Ear)
        ear.pause()
        return ear

    def test_deaf_while_paused(self):
        ear = self.make_ear()
        self.assertTrue(ear.is_deaf(now=1e12))

    def test_resume_keeps_ear_shut_through_grace(self):
        ear = self.make_ear()
        ear.resume(grace=0.3, now=100.0)
        self.assertTrue(ear.is_deaf(now=100.2))
        self.assertFalse(ear.is_deaf(now=100.31))

    def test_resume_without_grace_listens_immediately(self):
        ear = self.make_ear()
        ear.resume(now=100.0)
        self.assertFalse(ear.is_deaf(now=100.0))


if __name__ == "__main__":
    unittest.main()


@unittest.skipIf(filter_transcript is None, "hearing deps unavailable")
class UtteranceCapTests(unittest.TestCase):
    """HEARING-WORKAROUND(respeaker): delete with the workaround."""

    def test_over_cap(self):
        from hearing import over_cap

        self.assertFalse(over_cap(468, 15.0))
        self.assertTrue(over_cap(469, 15.0))  # 469 x 512 / 16000 >= 15 s
        self.assertFalse(over_cap(10_000, None))


@unittest.skipIf(filter_transcript is None, "hearing deps unavailable")
class PromptEchoTests(unittest.TestCase):
    """Whisper repeats its prompt when it can't make out the audio (seen live over music:
    "Tudor talking about Dummy, Fifi, Sibiu, Atlas, and Jarvis.")."""

    def test_prompt_echoes_are_recognised(self):
        from hearing import WHISPER_PROMPT, is_prompt_echo

        self.assertTrue(is_prompt_echo("Tudor talking about Dummy, Fifi, Sibiu, Atlas, and Jarvis.",
                                       WHISPER_PROMPT))
        self.assertTrue(is_prompt_echo("this is Tudor talking", WHISPER_PROMPT))
        self.assertTrue(is_prompt_echo("Radiohead, Prince, Kiss.", WHISPER_PROMPT,
                                       hotwords="Radiohead, Prince, Kiss, Scorpions"))
        for real in ["Hey Appy.", "Play Karma Police.", "Can you pause it?", "Play Kiss."]:
            with self.subTest(real=real):
                self.assertFalse(is_prompt_echo(real, WHISPER_PROMPT, hotwords="Kiss, Prince"))

    def test_the_prompt_names_claude(self):
        # QA 13 Dec: without it, "How's my Claude usage?" came out "How's my clawed usage?"
        from hearing import WHISPER_PROMPT, is_prompt_echo

        self.assertIn("Claude", WHISPER_PROMPT)
        self.assertTrue(is_prompt_echo("Jarvis, and Claude Code.", WHISPER_PROMPT))
        self.assertFalse(is_prompt_echo("How's my Claude usage?", WHISPER_PROMPT))

    def test_library_names_said_alone_are_real_speech(self):
        # "Which artist?" "The Rolling Stones." must not be thrown away as an echo
        from hearing import WHISPER_PROMPT, is_prompt_echo

        hot = "Rage Against the Machine, The Rolling Stones, Of Monsters and Men, Queen, Prince"
        for real in ["The Rolling Stones.", "Rage Against the Machine.", "bring me the stones",
                     "the queen and the prince", "Of Monsters and Men"]:
            with self.subTest(real=real):
                self.assertFalse(is_prompt_echo(real, WHISPER_PROMPT, hotwords=hot))
        self.assertTrue(is_prompt_echo("The Rolling Stones, Of Monsters and Men, Queen.",
                                       WHISPER_PROMPT, hotwords=hot))


@unittest.skipIf(filter_transcript is None, "hearing deps unavailable")
class HotwordTests(unittest.TestCase):
    def make_ear(self, text):
        import numpy as np
        from types import SimpleNamespace

        from hearing import Ear

        ear = Ear.__new__(Ear)
        ear.hotwords = None
        self.calls = []

        def transcribe(audio, **kwargs):
            self.calls.append(kwargs)
            return [SimpleNamespace(text=text)], None

        ear.asr = SimpleNamespace(transcribe=transcribe)
        self.audio = np.full(16000, 0.1, dtype=np.float32)
        return ear

    def test_hotwords_reach_whisper(self):
        ear = self.make_ear("Play Kiss.")
        ear.set_hotwords("Kiss, Prince, Radiohead")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ear._recognize(self.audio), "Play Kiss.")
        self.assertEqual(self.calls[0]["hotwords"], "Kiss, Prince, Radiohead")

    def test_recognize_is_serialised(self):
        import threading
        import time
        from types import SimpleNamespace
        ear = self.make_ear("Hello.")
        events, lock = [], threading.Lock()

        def transcribe(audio, **kwargs):
            with lock:
                events.append("in")
            time.sleep(0.05)
            with lock:
                events.append("out")
            return [SimpleNamespace(text="Hello.")], None

        ear.asr = SimpleNamespace(transcribe=transcribe)
        threads = [threading.Thread(target=ear.recognize, args=(self.audio,)) for _ in range(2)]
        with contextlib.redirect_stdout(io.StringIO()):
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(events, ["in", "out", "in", "out"])

    def test_no_hotwords_by_default(self):
        ear = self.make_ear("Hello.")
        with contextlib.redirect_stdout(io.StringIO()):
            ear._recognize(self.audio)
        self.assertIsNone(self.calls[0].get("hotwords"))

    def test_prompt_echo_is_dropped(self):
        ear = self.make_ear("Tudor talking about Dummy, Fifi, Sibiu, Atlas, and Jarvis.")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(ear._recognize(self.audio))
