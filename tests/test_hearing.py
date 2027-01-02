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
        # the next utterance often starts while Whisper is still on this one; the turn loop
        # judges each by its own start, not the latest
        ear = self.make_ear(lambda audio: "yes")
        ear._starts = {1: 12.5, 2: 20.0}
        ear._utterance = 2  # the next one has already begun
        ear._transcribe(None, 1)
        heard = ear.queue.get_nowait()
        self.assertEqual((heard, heard.began, heard.utterance, heard.whose), ("yes", 12.5, 1, None))
        self.assertEqual(ear.utterance, 2)
        self.assertNotIn(1, ear._starts)  # nothing piles up

    def test_every_utterance_that_comes_to_nothing_is_told_by_its_number(self):
        ear = self.make_ear(lambda audio: None)
        self.assertIsNone(ear.on_nothing)
        nothing = []
        ear.on_nothing = nothing.append
        ear._transcribe(None, 1)
        ear._utterance = 3
        ear._transcribe(None, 2)  # also once he's speaking again
        self.assertEqual((nothing, self.discarded), ([1, 2], 1))
        ear._recognize = lambda audio: "hello there"
        ear._transcribe(None, 3)
        self.assertEqual(nothing, [1, 2])

    def test_whose_voice_a_line_is_in(self):
        from hearing import Ear, Heard
        self.assertIsNone(Heard("hi").whose)
        self.assertEqual(Heard("hi", 1.0, 2, whose="tudor").whose, "tudor")
        self.assertIsNone(Ear.on_over_him)  # nobody listens until main does


@unittest.skipIf(filter_transcript is None, "hearing deps unavailable")
class SelfHearingTests(unittest.TestCase):
    """Appy must not hear (and answer) its own voice."""

    def test_one_word_over_and_over(self):
        from hearing import filter_transcript
        self.assertIsNone(filter_transcript("Tudor, Tudor, Tudor, Tudor, Tudor."))
        for real in ["Tudor, Tudor", "No, no, no, no!", "Stop, stop, stop, stop!",
                     "Stop! Stop! Stop! Stop! Stop! Stop! Stop!", "Dummy, stop, stop, stop, stop, stop, stop"]:
            self.assertEqual(filter_transcript(real), real)

    def test_the_ear_has_its_own_name_for_each_number_of_channels(self):
        """PipeWire keeps volumes by that name: with "parec", another program's mono recording muted the
        right channel, the one he hears words with."""
        from hearing import parec_cmd
        names = [next(a for a in parec_cmd(None, n) if a.startswith("--client-name=")) for n in (1, 2)]
        self.assertEqual(names, ["--client-name=appy-ear-1", "--client-name=appy-ear-2"])

    def test_parec_asks_for_low_latency(self):
        # parec's default buffer runs ~2s behind, so after Appy stops talking the pipe
        # would still be full of its own last sentence
        from hearing import parec_cmd

        cmd = parec_cmd(None)
        latency = [a for a in cmd if a.startswith("--latency-msec=")]
        self.assertEqual(len(latency), 1)
        self.assertLessEqual(int(latency[0].split("=")[1]), 100)
        self.assertNotIn("-d", cmd)
        self.assertIn("--channels=1", cmd)
        self.assertIn("--channels=2", parec_cmd(None, 2))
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

    def open_turn(self):
        """An ear over a turn of Appy's, its echo cancelled while self.cancelled."""
        ear = self.make_ear()
        ear.resume(now=0.0)
        self.cancelled = True
        ear.open_while = lambda: self.cancelled
        ear.pause()
        return ear

    def test_cancelled_echo_leaves_the_ear_open(self):
        ear = self.open_turn()
        self.assertTrue(ear.left_open)
        self.assertFalse(ear.is_deaf(now=100.0))
        ear.resume(grace=0.3, now=100.0)
        self.assertFalse(ear.is_deaf(now=100.1))  # he was never shut: no grace either
        self.assertFalse(ear.left_open)
        self.assertTrue(ear.stayed_open)  # until the next turn says otherwise
        ear.open_while = lambda: False
        ear.pause()
        self.assertFalse(ear.stayed_open)

    def test_cancelling_lost_mid_turn_shuts_it_until_the_end(self):
        ear = self.open_turn()
        self.assertTrue(ear.hears_appy)
        self.cancelled = False
        self.assertTrue(ear.is_deaf(now=50.0))
        self.assertFalse(ear.hears_appy)
        self.cancelled = True
        self.assertTrue(ear.is_deaf(now=60.0))
        self.assertTrue(ear.left_open)
        ear.resume(grace=0.3, now=100.0)
        self.assertTrue(ear.is_deaf(now=100.2))
        self.assertFalse(ear.is_deaf(now=100.31))
        self.cancelled = False  # between turns it changes nothing
        self.assertFalse(ear.is_deaf(now=101.0))

    def test_not_cancelling_at_the_start_shuts_it_as_always(self):
        ear = self.make_ear()
        ear.open_while = lambda: False
        ear.pause()
        self.assertFalse(ear.left_open)
        self.assertTrue(ear.is_deaf(now=1e12))
        ear.open_while = lambda: True  # back mid-turn: it opens at the end
        self.assertTrue(ear.is_deaf(now=1e12))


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

    def test_no_hotwords_by_default(self):
        ear = self.make_ear("Hello.")
        with contextlib.redirect_stdout(io.StringIO()):
            ear._recognize(self.audio)
        self.assertIsNone(self.calls[0].get("hotwords"))

    def test_prompt_echo_is_dropped(self):
        ear = self.make_ear("Tudor talking about Dummy, Fifi, Sibiu, Atlas, and Jarvis.")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(ear._recognize(self.audio))


RS = "alsa_input.usb-Seeed_Studio_reSpeaker_XVF3800_4-Mic_Array_1-00.analog-stereo"
CAM = "alsa_input.usb-Sonix_Camera-02.analog-stereo"
RS_LINE = f"485\t{RS}\tPipeWire\ts16le 2ch 16000Hz\tSUSPENDED"
CAM_LINE = f"62\t{CAM}\tPipeWire\ts16le 2ch 48000Hz\tRUNNING"


class FakeParec:
    """Delivers `chunks` chunks of silence, then ends (or at once when terminated)."""

    def __init__(self, cmd, chunks, on_read):
        self.device = cmd[cmd.index("-d") + 1] if "-d" in cmd else None
        self.stdout = self
        self.chunks, self.on_read = chunks, on_read
        self.terminated = False
        self.reads = []

    def read(self, size):
        if self.terminated or len(self.reads) >= self.chunks:
            return b""
        self.reads.append(size)
        self.on_read(self)
        return bytes(size)

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0


def hearing_threading():
    import hearing
    return hearing.threading


class FakeWhose:
    """The judge's answers set by the test: sure a person talks after `sure_after` chunks of a line."""

    def __init__(self, sure_after=None, sees=()):
        self.sure_after, self.sure = sure_after, False
        self.sees = sees  # the chunks (from 1) in which it sees a person
        self.heard_, self.labels, self.restarts, self.chunks = [], [], 0, 0

    def restart(self):
        self.restarts += 1

    def begin(self):
        self.sure, self.chunks = False, 0

    def heard(self, right, left, voice, at):
        self.heard_.append((float(right[0]), None if left is None else float(left[0]), voice))
        self.chunks += 1
        self.sure = self.sure or self.chunks == self.sure_after

    @property
    def person(self):
        return len(self.heard_) in self.sees

    talking = person

    def label(self, talking):
        self.labels.append(talking)
        return "tudor" if self.sure else "appy" if talking else "speakers"


@unittest.skipIf(filter_transcript is None, "hearing deps unavailable")
class MicSwitchTests(unittest.TestCase):
    """The ear's mic loop with a fake parec, source list and VAD: no real audio, no pactl."""

    def setUp(self):
        from types import SimpleNamespace
        from unittest import mock

        from hearing import Ear

        self.ear = ear = Ear.__new__(Ear)
        ear.running = True
        ear._deaf_until = 0.0
        ear._utterance = 0
        ear.utterance_cap = ear.on_speech_start = None
        self.discarded = 0
        ear.on_speech_discarded = lambda: setattr(self, "discarded", self.discarded + 1)
        self.samples = []

        def vad(audio, rate):
            self.samples.append(len(audio))
            return SimpleNamespace(item=lambda: 0.0)

        ear.vad = vad
        self.sources = f"{RS_LINE}\n{CAM_LINE}"
        self.procs = []
        self.opens = 1  # how many parecs before the ear is stopped
        self.on_read = lambda proc: None

        def popen(cmd, **kwargs):
            proc = FakeParec(cmd, 4, lambda p: self.on_read(p))
            self.procs.append(proc)
            return proc

        def sleep(seconds):
            if len(self.procs) >= self.opens:
                ear.running = False

        for target, fake in [("hearing.subprocess.Popen", popen), ("hearing.subprocess.run", mock.Mock()),
                             ("hearing.subprocess.check_output", mock.Mock(return_value="")),
                             ("mic.list_sources", lambda: self.sources),
                             ("hearing.time.sleep", sleep)]:
            patcher = mock.patch(target, fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        env = mock.patch.dict("os.environ", {"MIC_DEVICE": "", "MIC_CHANNEL": "0"})
        env.start()
        self.addCleanup(env.stop)

    def run_ear(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.ear._vad_loop()

    @property
    def opened(self):
        return [p.device for p in self.procs]

    def test_parec_end_reopens_on_the_next_mic(self):
        self.opens = 2
        self.on_read = lambda proc: setattr(self, "sources", CAM_LINE)
        self.run_ear()
        self.assertEqual(self.opened, [RS, None])

    def test_a_moved_stream_is_noticed(self):
        self.opens = 2

        def unplug(proc):
            if proc.device == RS:
                self.sources = CAM_LINE  # parec goes on delivering, from another mic
                self.ear._check_mic()

        self.on_read = unplug
        self.run_ear()
        self.assertTrue(self.procs[0].terminated)
        self.assertEqual(len(self.procs[0].reads), 1)
        self.assertEqual(self.opened, [RS, None])

    def check_while_on_the_camera(self, speaking):
        """The ReSpeaker comes back mid-stream; was parec terminated to switch to it?"""
        self.sources = CAM_LINE
        seen = []

        def plug_in(proc):
            self.sources = f"{RS_LINE}\n{CAM_LINE}"
            self.ear.speaking = speaking
            self.ear._check_mic()
            seen.append(proc.terminated)
            self.ear.speaking = False

        self.on_read = plug_in
        self.run_ear()
        return seen[0]

    def test_no_switch_back_in_the_middle_of_a_sentence(self):
        self.assertFalse(self.check_while_on_the_camera(speaking=True))

    def test_switches_back_between_sentences(self):
        self.assertTrue(self.check_while_on_the_camera(speaking=False))

    def test_a_cut_sentence_is_discarded(self):
        def cut(proc):
            self.ear.speaking = True
            self.sources = CAM_LINE
            self.ear._check_mic()  # gone, so it doesn't wait for the sentence to end

        self.on_read = cut
        nothing = []
        self.ear.on_nothing, self.ear._utterance = nothing.append, 5
        self.run_ear()
        self.assertEqual(nothing, [5])
        self.assertTrue(self.procs[0].terminated)
        self.assertEqual(self.discarded, 1)
        self.assertFalse(self.ear.speaking)

    def shut_mid_sentence(self, cancelling):
        self.ear.open_while = cancelling
        self.nothing = []
        self.ear.on_nothing = self.nothing.append
        self.ear._utterance = 5

        def shut(proc):
            if len(proc.reads) == 2:
                self.ear.speaking = True
                self.ear.pause()
                self.ear.open_while = lambda: False

        self.on_read = shut
        self.run_ear()
        self.assertFalse(self.ear.speaking)

    def test_a_sentence_cut_by_losing_the_cancelling_is_discarded(self):
        self.shut_mid_sentence(lambda: True)
        self.assertEqual(self.discarded, 1)  # the listening face goes
        self.assertEqual(self.nothing, [5])

    def test_a_sentence_cut_by_a_turn_is_not(self):  # that turn's own status takes over
        self.shut_mid_sentence(lambda: False)
        self.assertEqual(self.discarded, 0)
        self.assertEqual(self.nothing, [5])

    def test_the_mic_going_shuts_an_open_turn(self):
        self.ear.open_while = lambda: self.ear.on_respeaker()

        def talk(proc):
            if len(proc.reads) == 2:
                self.ear.pause()

        self.on_read = talk
        self.run_ear()
        self.ear.open_while = lambda: True  # plugged back in before the next look
        self.assertTrue(self.ear.is_deaf())

    def test_on_respeaker(self):
        from unittest import mock

        seen = []

        def look(proc):
            if len(proc.reads) == 2:  # the first chunk has been taken in
                seen.append(self.ear.on_respeaker())
                later = hearing.time.monotonic() + 2.1
                with mock.patch("hearing.time.monotonic", return_value=later):
                    seen.append(self.ear.on_respeaker())

        import hearing

        self.assertFalse(self.ear.on_respeaker())  # no mic yet
        self.on_read = look
        self.run_ear()
        self.assertEqual(seen, [True, False])
        self.assertFalse(self.ear.on_respeaker())  # parec has ended

    def test_another_mic_is_not_the_respeaker(self):
        self.sources = CAM_LINE
        seen = []
        self.on_read = lambda proc: seen.append(self.ear.on_respeaker())
        self.run_ear()
        self.assertEqual(seen, [False] * 4)

    def test_replugged_between_two_looks_is_reopened(self):
        self.opens = 2

        def replug(proc):
            if len(self.procs) == 1:  # PipeWire moved the recording; the board is back already
                self.sources = f"{RS_LINE.replace('485', '612')}\n{CAM_LINE}"
                self.ear._check_mic()

        self.on_read = replug
        self.run_ear()
        self.assertTrue(self.procs[0].terminated)
        self.assertEqual(self.opened, [RS, RS])
        self.assertEqual([len(p.reads) for p in self.procs], [1, 4])  # and only once

    def stall(self, seconds, at_read):
        """Was parec ended after `seconds` without audio, from its `at_read`th read on?"""
        from unittest import mock

        import hearing
        seen = []

        def look(proc):
            if len(proc.reads) == at_read:
                self.ear.speaking = True  # a sentence that gets no more audio never ends
                later = hearing.time.monotonic() + seconds
                with mock.patch("hearing.time.monotonic", return_value=later):
                    self.ear._check_mic()
                seen.append(proc.terminated)

        self.on_read = look
        self.run_ear()
        return seen[0]

    def test_a_stalled_stream_is_reopened(self):
        self.assertTrue(self.stall(5.5, at_read=3))

    def test_one_that_never_began_too(self):
        self.assertTrue(self.stall(5.5, at_read=1))

    def test_a_short_gap_is_no_stall(self):
        self.assertFalse(self.stall(4.0, at_read=3))

    def test_a_slow_start_is_no_stall(self):
        self.assertFalse(self.stall(4.0, at_read=1))

    def channels_heard(self, value):
        """What reached the VAD, the board's channels being all 1s and all 2s."""
        import os
        from unittest import mock

        import numpy as np
        heard = []
        vad = self.ear.vad
        self.ear.vad = lambda audio, rate: heard.append(set(audio.tolist())) or vad(audio, rate)
        frames = np.tile(np.array([1, 2], dtype=np.float32), 512).tobytes()
        with mock.patch.object(FakeParec, "read", lambda p, size: (
                p.reads.append(size), frames if len(p.reads) < 3 else b"")[1]), \
                mock.patch.dict(os.environ, {"MIC_CHANNEL": value}):
            self.run_ear()
        return heard

    def test_the_channel_setting_reaches_the_vad(self):
        self.assertEqual(self.channels_heard("0"), [{1.0}] * 2)
        self.ear.running, self.procs = True, []
        self.assertEqual(self.channels_heard("1"), [{2.0}] * 2)

    def test_unset_is_the_right_one_which_keeps_his_words_over_music(self):
        self.assertEqual(self.channels_heard(""), [{2.0}] * 2)

    def test_a_channel_that_is_no_number_is_the_right_one(self):
        self.assertEqual(self.channels_heard("left"), [{2.0}] * 2)

    def test_an_error_in_the_loop_reopens_the_mic_after_a_moment(self):
        import hearing
        self.opens = 2
        slept = []
        sleep = hearing.time.sleep
        hearing.time.sleep = lambda s: (slept.append(s), sleep(s))
        vad, self.ear.vad = self.ear.vad, lambda audio, rate: 1 / 0
        self.on_read = lambda proc: len(self.procs) == 2 and setattr(self.ear, "vad", vad)
        try:
            self.run_ear()
        finally:
            hearing.time.sleep = sleep
        self.assertEqual(self.opened, [RS, RS])
        self.assertTrue(self.procs[0].terminated)  # no parec left behind
        self.assertEqual(len(self.procs[1].reads), 4)
        self.assertEqual(slept, [hearing.MIC_RETRY_S] * 2)

    def test_parec_is_ended_whatever_fails(self):
        def fail():
            raise RuntimeError("ui gone")
        self.ear.open_while = fail  # asked in the clean-up too
        self.ear.left_open = True
        self.run_ear()
        self.assertTrue(self.procs[0].terminated)

    def hung_pactl(self):
        """Every pactl call hangs until its timeout; without one it would hang for good."""
        import subprocess
        asked = []

        def hang(cmd, **kwargs):
            asked.append(cmd[1])
            if not kwargs.get("timeout"):
                self.ear.running = False
                raise AssertionError(f"{cmd[:2]} has no timeout: he'd be deaf")
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        import hearing
        hearing.subprocess.run = hearing.subprocess.check_output = hang  # patched in setUp, put back after
        return asked

    def test_a_hung_pactl_doesnt_make_him_deaf(self):
        asked = self.hung_pactl()
        self.run_ear()
        self.assertEqual(asked, ["set-source-mute"])
        self.assertEqual(len(self.samples), 4)

    def test_nor_does_one_on_a_headset(self):
        asked = self.hung_pactl()
        self.sources = "90\tbluez_input.7D_DB\tPipeWire\ts16le 1ch 16000Hz\tIDLE"
        self.run_ear()
        self.assertEqual(asked, ["set-source-mute", "list"])
        self.assertEqual(len(self.samples), 4)

    def test_nor_leaving_one(self):
        asked = self.hung_pactl()
        self.ear._bt_card = "bluez_card.7D_DB"
        self.run_ear()
        self.assertEqual(asked, ["set-card-profile", "set-source-mute"])
        self.assertEqual(len(self.samples), 4)
        self.assertIsNone(self.ear._bt_card)

    def test_a_headset_whose_switch_hung_still_gets_its_sound_back(self):
        import subprocess
        from unittest import mock

        import hearing
        hearing.subprocess.check_output = lambda cmd, **kwargs: "7\tbluez_card.7D_DB\tmodule-bluez5-device.c"
        hearing.subprocess.run = mock.Mock(side_effect=subprocess.TimeoutExpired("pactl", 5))
        self.assertEqual(self.ear._set_bt_profile("headset-head-unit"), "bluez_card.7D_DB")

    def test_whisper_failing_three_times_is_no_ear(self):
        import numpy as np
        from types import SimpleNamespace

        import queue
        self.ear.queue = queue.Queue()
        self.ear.hotwords = None
        broken = [True]

        def transcribe(audio, **kwargs):
            if broken[0]:
                raise RuntimeError("cuda oom")
            return [SimpleNamespace(text="Hello there.")], None
        self.ear.asr = SimpleNamespace(transcribe=transcribe)
        loud, quiet = np.full(16000, 0.1, dtype=np.float32), np.zeros(16000, dtype=np.float32)
        seen = []

        def talk(proc):
            if len(proc.reads) != 2:
                return
            for audio, broken[0] in [(loud, True), (loud, True), (loud, False),  # one works: from the start
                                     (loud, True), (loud, True), (loud, True),
                                     (quiet, True), (loud, False)]:  # too quiet for Whisper: says nothing
                self.ear._transcribe(audio, 1)
                seen.append(self.ear.on_respeaker())

        self.on_read = talk
        self.run_ear()
        self.assertEqual(seen, [True] * 5 + [False, False, True])

    # ---------- whose voice (whose.py) ----------
    def judged(self, whose, probs, channels=2, left_open=True, sources=None):
        """Runs `probs` (the VAD's answers) past an ear with `whose`; what on_over_him was called with,
        and what each line was labelled."""
        import queue
        from types import SimpleNamespace
        from unittest import mock

        import numpy as np
        ear, self.sources = self.ear, sources or self.sources
        ear.whose, ear.queue, ear._starts, ear._labels, ear._ends = whose, queue.Queue(), {}, {}, {}
        ear.left_open = ear.stayed_open = left_open
        ear.open_while = lambda: True
        ear.on_over_him = lambda utterance: over.append(utterance)
        ear.turn_detector = SimpleNamespace(is_complete=lambda audio: (True, 0.9))
        self.audio = []
        ear._recognize = lambda audio: self.audio.append(len(audio)) or "hello there"
        over, answers = [], iter(probs)
        ear.vad = lambda audio, rate: SimpleNamespace(item=lambda: next(answers))
        frames = np.tile(np.arange(1, channels + 1, dtype=np.float32), 512).tobytes()
        real = hearing_threading().Thread

        class Now:  # a transcription is done before the ear goes on
            def __init__(self, target, args=(), daemon=None):
                self.start = lambda: target(*args)
        with mock.patch.object(FakeParec, "read", lambda p, size: (
                p.reads.append(size), frames if len(p.reads) <= len(probs) else b"")[1]), \
                mock.patch("hearing.threading.Thread", Now), mock.patch.dict("os.environ", {"MIC_CHANNEL": ""}):
            self.run_ear()
        self.assertIs(hearing_threading().Thread, real)
        lines, self.lines = [], []
        while not ear.queue.empty():
            self.lines.append(ear.queue.get_nowait())
            lines.append(self.lines[-1].whose)
        return over, lines

    def test_the_detector_gets_both_channels_and_every_chunk(self):
        whose = FakeWhose()
        self.judged(whose, [0.1, 0.9, 0.9, 0.9, 0.1])
        self.assertEqual(whose.heard_, [(2.0, 1.0, p) for p in (0.1, 0.9, 0.9, 0.9, 0.1)])
        self.assertEqual(whose.restarts, 1)

    def test_a_mic_with_one_channel_has_no_other(self):
        whose = FakeWhose()
        self.judged(whose, [0.1], channels=1, sources=CAM_LINE)
        self.assertEqual(whose.heard_, [(1.0, None, 0.1)])

    def test_the_detector_hears_with_the_ear_shut_too(self):
        # else it would lose count of the mic's samples; but nobody asked the VAD
        whose = FakeWhose()
        self.ear._deaf_until = float("inf")
        self.judged(whose, [0.9] * 3)
        self.assertEqual(whose.heard_, [(2.0, 1.0, None)] * 3)

    def test_talking_over_him_is_told_once_a_line(self):
        line = [0.9] * 8 + [0.1] * 8
        whose = FakeWhose(sure_after=5)
        over, lines = self.judged(whose, line * 2)
        self.assertEqual(over, [1, 2])
        self.assertEqual(lines, ["tudor", "tudor"])
        self.assertEqual(whose.labels, [True, True])

    def test_a_line_says_when_its_voice_ended(self):
        # not when the silence after it was long enough
        at = []
        whose = FakeWhose()
        whose.heard = lambda right, left, voice, when: at.append(when)
        self.judged(whose, [0.9] * 8 + [0.1] * 8 + [0.9] * 5 + [0.1] * 8)
        self.assertEqual([line.ended for line in self.lines], [at[7], at[20]])

    def test_nobody_is_told_when_he_isnt_talking(self):
        over, lines = self.judged(FakeWhose(sure_after=5), [0.9] * 8 + [0.1] * 8, left_open=False)
        self.assertEqual((over, lines), ([], ["tudor"]))

    def test_a_line_of_the_speakers_says_so(self):
        over, lines = self.judged(FakeWhose(), [0.9] * 8 + [0.1] * 8)
        self.assertEqual((over, lines), ([], ["appy"]))

    def test_a_line_the_voice_detector_misses_begins_on_the_detectors_word(self):
        # live over a song: Tudor at full loudness, and the VAD said 0.1 all along
        whose = FakeWhose(sees=range(4, 12))
        over, lines = self.judged(whose, [0.1] * 24)
        self.assertEqual(lines, ["appy"])
        self.assertEqual(self.ear._utterance, 1)
        self.assertEqual(self.audio, [(3 + 1 + 7 + 6) * 512])  # with what came just before it

    def test_no_line_begins_on_nothing(self):
        self.assertEqual(self.judged(FakeWhose(), [0.1] * 24), ([], []))

    def test_an_error_in_the_detector_costs_only_the_label(self):
        for broken in ("heard", "begin", "label", "restart"):
            whose = FakeWhose()
            setattr(whose, broken, lambda *a, **k: 1 / 0)
            self.ear.running, self.procs = True, []
            over, lines = self.judged(whose, [0.9] * 8 + [0.1] * 8)
            self.assertEqual((over, lines), ([], [None]), broken)
            self.assertIsNone(self.ear.whose, broken)

    def test_an_error_in_who_is_told_costs_nothing(self):
        whose = FakeWhose(sure_after=5)

        def listener(utterance):
            raise RuntimeError("ui gone")
        self.ear.__class__ = type("Loud", (type(self.ear),), {
            "on_over_him": property(lambda ear: listener, lambda ear, value: None)})
        over, lines = self.judged(whose, [0.9] * 8 + [0.1] * 8)
        self.assertEqual(lines, ["tudor"])

    def test_two_channels_are_read_whole(self):
        self.run_ear()
        self.assertEqual(self.procs[0].reads, [4096] * 4)
        self.assertEqual(self.samples, [512] * 4)


if __name__ == "__main__":
    unittest.main()
