"""The lite Appy's voice service (appy_voice): when the voice is in memory, and its HTTP side. No
Kokoro here: a fake worker, and small child processes for the real Worker."""
import threading
import time
import unittest
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

from appy_voice import engine as eng
from appy_voice.engine import COOLDOWN_S, HOLD_S, Engine, Unavailable, Worker, to_pcm
from appy_voice.server import create_app


def child_echo(pipe, model, voices):
    pipe.send(("ready", None))
    while True:
        text, voice, speed = pipe.recv()
        if text == "die":
            return
        if text == "hang":
            time.sleep(60)
        pipe.send(("error", "bad line") if text == "bad" else ("audio", f"{text}|{voice}|{speed}".encode()))


def child_broken(pipe, model, voices):
    pipe.send(("error", "no such file"))


class FakeWorker:
    def __init__(self, load_error=None):
        self.stopped, self.dead, self.load_error, self.fail = False, False, load_error, None

    def wait_ready(self):
        if self.load_error:
            raise Unavailable(self.load_error)

    def say(self, text, voice, speed):
        if self.fail:
            raise self.fail
        return text.encode()

    def alive(self):
        return not self.dead

    def stop(self):
        self.stopped = True


class Rig(unittest.TestCase):
    def setUp(self):
        self.now, self.level, self.made, self.log = 1000.0, 1, [], []
        self.engine = Engine(self.make, lambda: self.level, lambda: self.now, self.log.append)

    def make(self):
        self.made.append(FakeWorker())
        return self.made[-1]


class EngineTests(Rig):
    def test_loads_once_and_leaves_a_minute_after_the_last_hold(self):
        self.engine.hold()
        self.now += HOLD_S - 1
        self.engine.hold()
        self.now += HOLD_S - 1
        self.engine.tick()
        self.assertTrue(self.engine.loaded())
        self.now += 1
        self.engine.tick()
        self.assertFalse(self.engine.loaded())
        self.assertTrue(self.made[0].stopped)
        self.assertEqual(len(self.made), 1)

    def test_speaking_loads_and_holds_it_too(self):
        self.assertEqual(self.engine.speak("Hi.", "am_puck", 1.0), b"Hi.")
        self.now += HOLD_S - 1
        self.engine.tick()
        self.assertTrue(self.engine.loaded())

    def test_memory_pressure_ends_it_and_keeps_it_away_a_while(self):
        self.engine.hold()
        self.level = 2
        self.engine.tick()
        self.assertTrue(self.made[0].stopped)
        self.level = 1
        self.now += COOLDOWN_S - 1
        with self.assertRaises(Unavailable):
            self.engine.speak("Hi.", "am_puck", 1.0)
        self.assertEqual(len(self.made), 1)
        self.now += 1
        self.engine.hold()
        self.assertEqual(len(self.made), 2)

    def test_a_dead_process_is_replaced(self):
        self.engine.hold()
        self.made[0].dead = True
        self.assertEqual(self.engine.speak("Hi.", "am_puck", 1.0), b"Hi.")
        self.assertEqual(len(self.made), 2)

    def test_a_stuck_voice_is_ended_but_a_bad_line_is_not(self):
        self.engine.hold()
        self.made[0].fail = ValueError("odd")
        with self.assertRaises(ValueError):
            self.engine.speak("?", "am_puck", 1.0)
        self.assertTrue(self.engine.loaded())
        self.made[0].fail = Unavailable("too long")
        with self.assertRaises(Unavailable):
            self.engine.speak("Hi.", "am_puck", 1.0)
        self.assertFalse(self.engine.loaded())
        self.assertTrue(self.made[0].stopped)

    def test_a_failed_load_leaves_nothing_behind(self):
        broken = FakeWorker("no file")
        engine = Engine(lambda: broken, lambda: 1, lambda: self.now, self.log.append)
        with self.assertRaises(Unavailable):
            engine.hold()
        self.assertFalse(engine.loaded())
        self.assertTrue(broken.stopped)


class WorkerTests(unittest.TestCase):
    def worker(self, target=child_echo):
        w = Worker("m", "v", target)
        self.addCleanup(w.stop)
        return w

    def test_a_real_process_speaks_fails_a_line_and_dies(self):
        w = self.worker()
        w.wait_ready()
        self.assertEqual(w.say("Hi.", "am_puck", 1.5), b"Hi.|am_puck|1.5")
        with self.assertRaises(ValueError):
            w.say("bad", "am_puck", 1.0)
        self.assertEqual(w.say("Still here.", "a", 1.0), b"Still here.|a|1.0")
        with self.assertRaises(Unavailable):
            w.say("die", "am_puck", 1.0)

    def test_a_load_that_fails_and_a_line_that_hangs(self):
        with self.assertRaisesRegex(Unavailable, "no such file"):
            self.worker(child_broken).wait_ready()
        w = self.worker()
        w.wait_ready()
        with mock.patch.object(eng, "SPEAK_TIMEOUT_S", 0.2), self.assertRaisesRegex(Unavailable, "too long"):
            w.say("hang", "am_puck", 1.0)

    def test_stopping_frees_a_line_in_progress(self):
        w = self.worker()
        w.wait_ready()
        threading.Timer(0.3, w.stop).start()
        start = time.monotonic()
        with self.assertRaises(Unavailable):
            w.say("hang", "am_puck", 1.0)
        self.assertLess(time.monotonic() - start, 5)

    def test_audio_is_16_bit_and_clipped(self):
        self.assertEqual(np.frombuffer(to_pcm([0, 1.0, -3.0]), "<i2").tolist(), [0, 32767, -32767])


class PhonemeTests(unittest.TestCase):
    def test_quicker_but_the_same(self):
        try:
            from kokoro_onnx.tokenizer import Tokenizer
        except ImportError:
            self.skipTest("no kokoro-onnx here")
        tokenizer = Tokenizer()
        quick = eng.quick_phonemes(tokenizer)
        for text in ("Hey.", "Evening, sir.", "Hi. What's on your mind?", "(Really?) Seebeeoo - yes: E S P 32...",
                     "It's 5 point 5 millimeters; the \"outer shell\" is done, 100 percent!", "One line.\nAnother one.",
                     "Caf\u00e9 na\u00efve \u2013 \u201cquoted\u201d, it\u2019s fine", " spaced  out ", "!!!"):
            self.assertEqual(quick(text), tokenizer.phonemize(text, "en-us"), text)


class ServerTests(Rig):
    def setUp(self):
        super().setUp()
        self.app = create_app(self.engine, "t0k")
        self.http = TestClient(self.app, headers={"Authorization": "Bearer t0k"})

    def test_everything_needs_the_token(self):
        for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "t0k"}):
            anon = TestClient(self.app, headers=headers)
            for method, path in (("GET", "/health"), ("POST", "/hold"), ("POST", "/speak")):
                self.assertEqual(anon.request(method, path, json={"text": "x"}).status_code, 401, path)
        self.assertEqual(self.made, [])

    def test_hold_speak_and_health(self):
        self.assertEqual(self.http.get("/health").json(), {"loaded": False})
        self.assertEqual(self.http.post("/hold").json(), {"loaded": True})
        r = self.http.post("/speak", json={"text": "Evening, sir."})
        self.assertEqual((r.status_code, r.content, r.headers["x-rate"]), (200, b"Evening, sir.", "24000"))
        self.assertEqual(self.http.get("/health").json(), {"loaded": True})

    def test_bad_requests_and_no_voice(self):
        for body in ({}, {"text": ""}, {"text": "x" * 1001}, {"text": "x", "voice": "../etc"},
                     {"text": "x", "speed": 9}):
            self.assertEqual(self.http.post("/speak", json=body).status_code, 422, body)
        self.assertEqual(self.made, [])
        self.level = 4
        self.assertEqual(self.http.post("/speak", json={"text": "x"}).status_code, 503)
        self.assertEqual(self.http.post("/hold").status_code, 503)

    def test_what_he_says_is_not_logged(self):
        self.http.post("/hold")
        self.made[0].fail = ValueError("odd")
        with mock.patch("builtins.print") as said:
            self.assertEqual(self.http.post("/speak", json={"text": "a secret"}).status_code, 422)
        self.assertNotIn("secret", str(said.call_args_list) + str(self.log))

    def test_the_watch_runs_and_stopping_the_service_ends_the_voice(self):
        with mock.patch("appy_voice.server.TICK_S", 0.02), TestClient(
                self.app, headers={"Authorization": "Bearer t0k"}) as http:
            http.post("/hold")
            self.now += HOLD_S
            for _ in range(100):
                if self.made[0].stopped:
                    break
                time.sleep(0.02)
            self.assertTrue(self.made[0].stopped)
            http.post("/hold")
        self.assertTrue(self.made[1].stopped)


if __name__ == "__main__":
    unittest.main()
