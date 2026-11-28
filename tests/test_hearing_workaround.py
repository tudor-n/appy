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

    def not_for_me(self, text, playing=True, source="voice", since_reply=None):
        return hearing_workaround.not_for_me(source, FakeRiff(playing), text, since_reply)

    def test_unaddressed_speech_is_dropped_while_music_plays(self):
        with self.env(APPY_MIC_HEARS_MUSIC="1"):
            for text in ["Oh, my God.", "Bravas!", "Fifi, Sibiu.", "skip", "Happy birthday to you",
                         "I'm so happy tonight"]:
                with self.subTest(text=text):
                    self.assertTrue(self.not_for_me(text))

    def test_his_name_lets_it_through(self):
        with self.env(APPY_MIC_HEARS_MUSIC="1"):
            for text in ["Appy, skip.", "Hey Appy, what's playing?", "Happy what's playing.",
                         "Hey happy, pause", "skip it, Appy", "OK Appy play Karma Police"]:
                with self.subTest(text=text):
                    self.assertFalse(self.not_for_me(text))

    def test_a_reply_right_after_his_needs_no_name(self):
        with self.env(APPY_MIC_HEARS_MUSIC="1"):
            self.assertFalse(self.not_for_me("yes", since_reply=3.0))
            self.assertTrue(self.not_for_me("yes", since_reply=hearing_workaround.FOLLOW_UP_S + 1))

    def test_only_spoken_turns_while_music_plays_with_the_flag(self):
        with self.env(APPY_MIC_HEARS_MUSIC="1"):
            self.assertFalse(self.not_for_me("skip", playing=False))
            self.assertFalse(self.not_for_me("skip", source="text"))
        with self.env():
            self.assertFalse(self.not_for_me("skip"))
        with self.env(APPY_MIC_HEARS_MUSIC="1", APPY_MUSIC_NEEDS_NAME="0"):
            self.assertFalse(self.not_for_me("skip"))
