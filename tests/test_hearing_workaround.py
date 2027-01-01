"""HEARING-WORKAROUND(respeaker): the temporary rules for while the mic hears the music.
Delete this file with the workaround (see docs/hearing-workaround.md)."""
import os
import unittest
from unittest import mock

import hearing_workaround


class FakeRiff:
    def __init__(self, playing):
        self.playing = playing

    def is_playing(self):
        return self.playing


class HearingWorkaroundTests(unittest.TestCase):
    def env(self, value):
        env = {k: v for k, v in os.environ.items() if k != "APPY_MIC_HEARS_MUSIC"}
        if value is not None:
            env["APPY_MIC_HEARS_MUSIC"] = value
        return mock.patch.dict(os.environ, env, clear=True)

    def test_flag_off_means_no_cap_and_not_strict(self):
        for value in (None, "", "0"):
            with self.subTest(value=value), self.env(value):
                self.assertFalse(hearing_workaround.enabled())
                self.assertFalse(hearing_workaround.strict_music("voice", FakeRiff(True)))
                self.assertIsNone(hearing_workaround.utterance_cap(FakeRiff(True)))

    def test_flag_on_only_while_playing(self):
        with self.env("1"):
            self.assertTrue(hearing_workaround.enabled())
            self.assertTrue(hearing_workaround.strict_music("voice", FakeRiff(True)))
            self.assertEqual(hearing_workaround.utterance_cap(FakeRiff(True)), 15.0)
            self.assertFalse(hearing_workaround.strict_music("voice", FakeRiff(False)))
            self.assertIsNone(hearing_workaround.utterance_cap(FakeRiff(False)))

    def test_strict_only_for_voice(self):
        with self.env("1"):
            self.assertFalse(hearing_workaround.strict_music("text", FakeRiff(True)))


if __name__ == "__main__":
    unittest.main()


class NameWhileMusicTests(unittest.TestCase):
    # seen live: with music playing, the mic heard the song and Appy answered lyrics
    # ("Oh, my God.", "Bravas!", "Fifi, Sibiu.")
    def env(self, **values):
        env = {k: v for k, v in os.environ.items()
               if k not in ("APPY_MIC_HEARS_MUSIC", "APPY_MUSIC_NEEDS_NAME")}
        env.update(values)
        return mock.patch.dict(os.environ, env, clear=True)

    def judge(self, text, playing=True, source="voice", after_reply=None):
        return hearing_workaround.judge(source, FakeRiff(playing), text, after_reply)

    def test_unaddressed_speech_is_dropped_while_music_plays(self):
        with self.env(APPY_MIC_HEARS_MUSIC="1"):
            for text in ["Oh, my God.", "Bravas!", "Fifi, Sibiu.", "skip", "Happy birthday to you",
                         "I'm so happy tonight", "Happy go lucky", "Happy is the man",
                         "Happy, happy, joy", "So happy, no", "I am so happy, happy",
                         "Happy, no",
                         "Happy going out", "Happy going to see you",
                         "Happy going back to the start", "Happy go into the night"]:
                with self.subTest(text=text):
                    self.assertEqual(self.judge(text), "drop")

    def test_his_name_lets_it_through(self):
        with self.env(APPY_MIC_HEARS_MUSIC="1"):
            for text in ["Appy, skip.", "Hey Appy, what's playing?", "Happy what's playing.",
                         "Hey happy, pause", "skip it, Appy", "OK Appy play Karma Police",
                         "Skip it, Happy.", "Happy? What is playing", "Hi Happy, skip",
                         "Happy volume up", "Appie, pause", "Apy skip", "Abby, skip",
                         "Pause it, happy",
                         "Happy going to banter mode.", "Happy go back to the last song",
                         "Happy going to see it, Appy"]:
                with self.subTest(text=text):
                    self.assertEqual(self.judge(text), "ok")

    def test_an_answer_soon_after_his_reply_needs_no_name(self):
        # measured from when Tudor started speaking, not from when Whisper finished
        with self.env(APPY_MIC_HEARS_MUSIC="1"):
            self.assertEqual(self.judge("yes", after_reply=3.0), "follow_up")
            self.assertEqual(self.judge("yes", after_reply=-0.5), "follow_up")  # right as he stopped
            self.assertEqual(self.judge("yes", after_reply=hearing_workaround.FOLLOW_UP_S + 1), "drop")
            self.assertEqual(self.judge("Appy, yes", after_reply=3.0), "ok")

    def test_no_name_needed_while_the_board_cancels_the_music(self):
        # live, 31 Dec: with the cancelling on, a song never started the ear
        def judge(source, cancelling):
            return hearing_workaround.judge(source, FakeRiff(True), "skip this one", None,
                                            cancelling=cancelling)
        with self.env(APPY_MIC_HEARS_MUSIC="1"):
            self.assertEqual(judge("voice", True), "ok")
            self.assertEqual(judge("voice", False), "drop")  # its first 25 s, or the board is gone
        with self.env(APPY_MIC_HEARS_MUSIC="1", APPY_MUSIC_NEEDS_NAME="1"):
            self.assertEqual(judge("voice", True), "drop")

    def test_only_his_own_ear_is_cancelled(self):  # Dummy's mic hears the song as ever
        import inspect
        import main
        self.assertIn('cancelling=source == "voice" and echo_cancel.active()', inspect.getsource(main.main))

    def test_only_spoken_turns_while_music_plays_with_the_flag(self):
        with self.env(APPY_MIC_HEARS_MUSIC="1"):
            self.assertEqual(self.judge("skip", playing=False), "ok")
            self.assertEqual(self.judge("skip", source="text"), "ok")
        with self.env():
            self.assertEqual(self.judge("skip"), "ok")
        with self.env(APPY_MIC_HEARS_MUSIC="1", APPY_MUSIC_NEEDS_NAME="0"):
            self.assertEqual(self.judge("skip"), "ok")

    def test_do_me_alone_does_not_count_unless_it_is_a_stop(self):
        def judge(text):
            return hearing_workaround.judge("voice", FakeRiff(True), text, None, robots_too=True)

        with self.env(APPY_MIC_HEARS_MUSIC="1"):
            for text in ["Do me down", "Do me, come on", "Do me, go on", "Do me move up.", "hey do me dance"]:
                self.assertEqual(judge(text), "drop", text)
            for text in ["Do me stop", "Do me, no, stop!", "Do me please stop", "Do me stop, do me stop",
                         "Do me move up, Dummy", "Do me wave, Appy"]:
                self.assertEqual(judge(text), "ok", text)

    def test_a_robots_name_counts_when_asked_for(self):
        def judge(text, **more):
            return hearing_workaround.judge("voice", FakeRiff(True), text, None, **more)

        with self.env(APPY_MIC_HEARS_MUSIC="1"):
            self.assertEqual(judge("Dummy, wave", robots_too=True), "ok")
            self.assertEqual(judge("Dummy, wave"), "drop")
            self.assertEqual(judge("Oh, my God.", robots_too=True), "drop")
