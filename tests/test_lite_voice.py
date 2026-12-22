"""The lite Appy's voice (lite_voice.py) and what lite does with it: no Mac, no sound card."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

import lite as lite_mod
from lite_voice import HOLD_EVERY_S, MAX_CHARS, RETRY_S, LiteVoice, NoOutput, NoVoice
from tests.fakes import capture_stdout, text_chunk
from tests.test_lite import FINISHED, LiteCase

ROOT = Path(__file__).resolve().parents[1]


class Mac:
    """The Mac's voice service: a line's audio is its own text, padded to whole samples."""

    def __init__(self):
        self.asked, self.holds, self.status, self.on_ask = [], 0, 200, lambda: None

    def __call__(self, request):
        if request.url.path == "/hold":
            self.holds += 1
            return httpx.Response(self.status, json={})
        self.asked.append(json.loads(request.content)["text"])
        self.on_ask()
        if self.status is None:
            raise httpx.ConnectError("no Mac")
        return httpx.Response(self.status, content=self.asked[-1].encode().ljust(400) * 20, headers={"X-Rate": "24000"})


class Tv:
    """The output: what was heard, and how each opening ended."""

    def __init__(self):
        self.opened, self.heard, self.ends, self.broken, self.on_write = [], [], [], False, lambda: None

    def __call__(self, name, rate):
        if self.broken:
            raise NoOutput("busy")
        self.opened.append((name, rate))
        return self

    def write(self, pcm):
        if pcm.strip(b"\0"):
            self.heard.append(pcm[:400].decode().strip())
            self.on_write()

    def close(self, now=False):
        self.ends.append("cut" if now else "done")

    @property
    def said(self):
        return list(dict.fromkeys(h for h in self.heard if h))


def make_voice(test):
    test.mac, test.tv, test.states = Mac(), Tv(), []
    http = httpx.Client(base_url="http://mac", transport=httpx.MockTransport(test.mac))
    voice = LiteVoice("http://mac", "k", http=http, output=lambda: "labhub", open_output=test.tv, clock=lambda: test.t)
    voice.here, voice.on_audio = lambda: True, test.states.append
    return voice


def pump(voice):
    while not voice._lines.empty():
        voice.fetch_once()
    while not voice._audio.empty():
        voice.play_once()


class VoiceTests(unittest.TestCase):
    def setUp(self):
        self.out, self.t = capture_stdout(self), 1000.0
        self.voice = make_voice(self)

    def test_sentences_in_order_in_one_go(self):
        self.voice.speak("Evening, sir.")
        self.voice.speak("It's 5.5 mm.")
        self.assertTrue(self.voice.talking)
        pump(self.voice)
        self.assertEqual(self.tv.said, ["Evening, sir.", "It's 5 point 5 millimeters."])  # as Kokoro needs it
        self.assertEqual((self.tv.opened, self.tv.ends), ([("labhub", 24000)], ["done"]))
        self.assertEqual(self.states, ["queued", "playing", "silent"])
        self.assertFalse(self.voice.talking)

    def test_a_cut_ends_it_mid_word_and_the_rest_of_the_reply_too(self):
        self.voice.speak("One.")
        self.voice.speak("Two.")
        self.tv.on_write = self.voice.cut
        pump(self.voice)
        self.voice.speak("Three.")  # the same reply, still coming
        pump(self.voice)
        self.assertEqual((self.tv.heard, self.tv.ends, self.states[-1]), (["One."], ["cut"], "silent"))
        self.tv.on_write = lambda: None
        self.voice.begin()
        self.voice.speak("Four.")
        pump(self.voice)
        self.assertEqual(self.tv.said, ["One.", "Four."])

    def test_a_cut_while_the_mac_makes_it(self):
        self.mac.on_ask = self.voice.cut
        self.voice.speak("One.")
        self.voice.speak("Two.")
        pump(self.voice)
        self.assertEqual((self.mac.asked, self.tv.opened, self.voice.talking), (["One."], [], False))

    def test_silent_when_he_isnt_there_or_its_off(self):
        self.voice.here = lambda: False
        self.voice.speak("One.")
        self.voice.here, self.voice.enabled = lambda: True, False
        self.voice.speak("Two.")
        self.voice.tick()
        pump(self.voice)
        self.assertEqual((self.mac.asked, self.mac.holds, self.states), ([], 0, []))

    def test_leaving_cuts_it(self):
        self.voice.speak("One.")
        self.voice.here = lambda: False
        self.voice.tick()
        pump(self.voice)
        self.assertEqual((self.mac.asked, self.voice.talking), ([], False))

    def test_no_mac_means_text_only_for_a_while(self):
        for status in (None, 503, 401):
            with self.subTest(status):
                self.mac.asked.clear()
                self.mac.status = status
                self.voice.begin()
                self.voice.speak("One.")
                self.voice.speak("Two.")
                pump(self.voice)
                self.assertEqual((self.mac.asked, self.voice.talking), (["One."], False))
                self.voice.begin()
                self.voice.speak("Three.")
                self.assertFalse(self.voice.talking)
                self.t += RETRY_S
                self.mac.status = 200
                self.voice.speak("Four.")
                pump(self.voice)
                self.assertEqual(self.tv.said[-1], "Four.")
        self.assertNotIn("One.", self.out.getvalue())

    def test_a_line_kokoro_cant_say_is_skipped_alone(self):
        self.mac.status = 422
        self.voice.speak("One.")
        self.voice.fetch_once()
        self.mac.status = 200
        self.voice.speak("Two.")
        pump(self.voice)
        self.assertEqual(self.tv.said, ["Two."])

    def test_the_tv_taken_by_something_else(self):
        self.tv.broken = True
        self.voice.speak("One.")
        self.voice.speak("Two.")
        pump(self.voice)
        self.assertEqual((self.tv.heard, self.voice.talking, self.states[-1]), ([], False, "silent"))

    def test_the_mac_keeps_it_loaded_only_while_its_wanted(self):
        for _ in range(5):
            self.voice.tick()
            pump(self.voice)
        self.assertEqual(self.mac.holds, 1)
        self.t += HOLD_EVERY_S
        self.voice.tick(), self.voice.tick()
        pump(self.voice)
        self.assertEqual(self.mac.holds, 2)

    def test_a_very_long_line_goes_in_parts(self):
        self.voice.speak("word " * 400)
        pump(self.voice)
        self.assertEqual(" ".join(self.mac.asked).split(), ["word"] * 400)
        self.assertLessEqual(max(map(len, self.mac.asked)), MAX_CHARS)

    def test_the_threads(self):
        self.voice.start()
        self.addCleanup(self.voice.stop)
        self.voice.speak("One.")
        self.voice.wait(5)
        self.assertEqual((self.tv.said, self.voice.talking), (["One."], False))

    def test_from_env(self):
        self.assertIsInstance(LiteVoice.from_env({"LITE_VOICE_URL": "http://mac"}), NoVoice)
        voice = LiteVoice.from_env({"LITE_VOICE_URL": "http://mac", "LITE_VOICE_TOKEN": "k", "SPEED": "fast"})
        self.assertEqual((voice._voice, voice._speed), ("am_puck", 1.08))


ALSA = '''
import sys; sys.path.insert(0, %r)
from lite_voice import AlsaOut, NoOutput
out = AlsaOut("tofile", 24000); out.write(b"\\x10\\x20" * 24000); out.close()
out = AlsaOut("tofile2", 24000); out.write(b"\\x10\\x20" * 100); out.close(now=True)
try: AlsaOut("nowhere", 24000)
except NoOutput as e: print("no output:", e)
'''


class AlsaTests(unittest.TestCase):
    def test_the_real_library_into_a_file(self):
        """ALSA's own null output behind a file: nothing is heard, no card is opened."""
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "asound.conf"
            conf.write_text("".join(f'pcm.{n} {{ type plug slave.pcm {{ type file file "{tmp}/{n}" format raw '
                                    f'slave.pcm {{ type null }} }} }}\n' for n in ("tofile", "tofile2")))
            r = subprocess.run([sys.executable, "-c", ALSA % str(ROOT)], capture_output=True, text=True, timeout=30,
                               env={**os.environ, "ALSA_CONFIG_PATH": str(conf)})
            if "libasound" in r.stderr + r.stdout:
                self.skipTest("no libasound here")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("no output: nowhere", r.stdout)
            data = (Path(tmp) / "tofile").read_bytes()
            self.assertGreaterEqual(data.count(b"\x10\x20"), 24000)


class LiteWithVoiceTests(LiteCase):
    def make(self, **kw):
        voice = make_voice(self)
        with mock.patch.object(lite_mod, "NoVoice", lambda: voice):
            super().make(**kw)
        self.voice = voice

    def test_he_says_his_answer_and_knows_he_can(self):
        self.role()
        self.run_for(1)
        self.type("hey")
        self.lite.step()
        pump(self.voice)
        self.assertEqual((self.said, self.tv.said), (["Sure thing."], ["Sure thing."]))
        self.assertIn("hears your answers from the TV", self.client.calls[-1]["messages"][0]["content"])

    def test_typing_cuts_him_and_the_new_answer_is_heard(self):
        self.role()
        self.run_for(1)
        self.type("hey")
        self.lite.step()
        self.type("and another")
        pump(self.voice)
        self.assertEqual(self.tv.said, [])
        self.lite.step()
        pump(self.voice)
        self.assertEqual(self.tv.said, ["Sure thing."])

    def test_stop_while_he_talks_only_silences_him(self):
        self.role()
        self.run_for(1)
        self.type("hey")
        self.lite.step()
        calls = len(self.client.calls)
        self.type("ok, stop please")
        self.lite.step()
        pump(self.voice)
        self.assertEqual((self.said[-1], self.tv.said, len(self.client.calls)), ("Okay.", [], calls))
        self.type("stop")  # he's silent: an ordinary message
        self.lite.step()
        self.assertEqual(len(self.client.calls), calls + 1)
        for text in ("stop the music", "stop the print", "enough about that, what's the time"):
            self.assertIsNone(lite_mod.HUSH.fullmatch(text), text)

    def test_the_screensaver_the_button_and_the_workstation_silence_him(self):
        for role in ({"here": False}, {"voice": False}, {"active": False}):
            with self.subTest(role):
                self.role(voice=True)
                self.run_for(1)
                self.type("hey")
                self.lite.step()
                self.assertTrue(self.voice.talking)
                self.role(**role)
                pump(self.voice)
                self.assertEqual((self.tv.said, self.voice.talking), ([], False))

    def test_print_news_is_said_too(self):
        self.client.responder = lambda kw: iter([text_chunk("[happy] The gripper's done.")])
        self.role()
        self.run_for(1)
        self.printer.on_event(FINISHED)
        self.run_for(3)
        pump(self.voice)
        self.assertEqual(self.tv.said, ["The gripper's done."])

    def test_a_goodbye_is_heard_before_the_board_sleeps(self):
        order = []
        self.tv.on_write = lambda: order.append("said")
        self.role()
        self.run_for(1)
        self.voice.start()
        self.addCleanup(self.voice.stop)
        with mock.patch("farewell.tell_board", lambda hub, why: order.append("sleep")):
            self.type("good night appy")
            self.lite.step()
        self.assertEqual(order[-1], "sleep")
        self.assertIn("said", order)

    def test_the_music_is_quieter_while_he_talks(self):
        self.lite.music = mock.Mock()
        for state in ("queued", "playing", "silent"):
            self.voice.on_audio(state)
        self.assertEqual([c[0] for c in self.lite.music.ducker.method_calls], ["hold", "release"])


if __name__ == "__main__":
    unittest.main()
