import contextlib
import io
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from phone.hub import Phone
from phone.media import MediaError
from phone.turns import PhoneTurn, photo_message

NOW = datetime(2026, 12, 19, 14, 2, 5)


def jpeg():
    ok, buf = cv2.imencode(".jpg", np.full((8, 8, 3), 120, np.uint8))
    return buf.tobytes()


def wav(level):
    pcm = (np.full(1600, level) * 32767).astype("<i2")
    import wave
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(pcm.tobytes())
    return b.getvalue()


class FakeBoard:
    def __init__(self, busy=False):
        self.busy, self.calls = busy, []

    def start_with(self, frame, project, done):
        self.calls.append((frame, project, done))
        return not self.busy


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "photos"
        self.turns, self.clock = [], [0.0]
        self.board = FakeBoard()
        self.renders = []
        self.projects = lambda: None
        self.describe = lambda b: "a cat on a bench"
        self.render = lambda t: (self.renders.append(t), np.zeros(240, np.float32))[1]
        self.heard = []

    def make(self, **kw):
        args = dict(pairing=None, submit=self.turns.append,
                    recognize=lambda a: (self.heard.append(a), "hello")[1],
                    describe=self.describe, render=self.render, whiteboard=self.board,
                    projects=lambda: self.projects(), photos_dir=self.dir,
                    run=lambda fn, *a: fn(*a), clock=lambda: self.clock[0], now=lambda: NOW)
        args.update(kw)
        return Phone(**args)

    def meta(self, **kw):
        return {"mode": "text", "project": None, "text": "hi", "voice": False,
                "thread": "t1", **kw}

    def msgs(self, p):
        return p.wait(0, 0)


class SendTests(Case):
    def test_text_mode_submits_a_user_turn(self):
        p = self.make()
        mid = p.send(self.meta(voice=True), None)
        self.assertEqual(self.turns, [PhoneTurn("user", "hi", mid, "t1", True)])

    def test_photo_mode_describes_then_submits(self):
        p = self.make()
        p.send(self.meta(mode="photo", text="what's this?"), jpeg())
        self.assertEqual(self.turns[0].text, photo_message("a cat on a bench", "what's this?"))
        self.assertEqual([(m["kind"], m["text"]) for m in self.msgs(p)], [("status", "Looking…")])

    def test_photo_mode_describe_failing_still_submits(self):
        def boom(b):
            raise RuntimeError("x")
        p = self.make(describe=boom)
        with contextlib.redirect_stdout(io.StringIO()):
            p.send(self.meta(mode="photo", text="hm"), jpeg())
        self.assertEqual(self.turns[0].text, photo_message(None, "hm"))
        self.assertIn("couldn't be made out", self.turns[0].text)

    def test_text_submit_failing_raises(self):
        def boom(t):
            raise RuntimeError("x")
        p = self.make(submit=boom)
        with self.assertRaises(RuntimeError):
            p.send(self.meta(), None)

    def test_photo_submit_failing_posts_an_error(self):
        def boom(t):
            raise RuntimeError("x")
        p = self.make(submit=boom)
        with contextlib.redirect_stdout(io.StringIO()):
            p.send(self.meta(mode="photo"), jpeg())
        m = self.msgs(p)[-1]
        self.assertEqual((m["kind"], m["text"], m["thread"]),
                         ("error", "Appy couldn't answer that.", "t1"))

    def test_whiteboard_mode_starts_the_job(self):
        p = self.make()
        mid = p.send(self.meta(mode="whiteboard", project="fifi", voice=True), jpeg())
        frame, project, done = self.board.calls[0]
        self.assertEqual((frame.shape, project), ((8, 8, 3), "fifi"))
        self.assertEqual(self.msgs(p)[0]["text"], "Reading the board…")
        done("the board says x")
        t = self.turns[0]
        self.assertEqual((t.kind, t.text, t.thread, t.voice), ("result", "the board says x", "t1", True))
        self.assertNotEqual(t.id, mid)

    def test_whiteboard_done_never_raises(self):
        def boom(t):
            raise RuntimeError("x")
        p = self.make(submit=boom)
        p.send(self.meta(mode="whiteboard"), jpeg())
        with contextlib.redirect_stdout(io.StringIO()):
            self.board.calls[0][2]("line")  # must not raise
        m = self.msgs(p)[-1]
        self.assertEqual((m["kind"], m["thread"]), ("error", "t1"))

    def test_whiteboard_busy(self):
        self.board.busy = True
        p = self.make()
        p.send(self.meta(mode="whiteboard"), jpeg())
        self.assertEqual([m["text"] for m in self.msgs(p)], ["Still reading the last one."])
        self.assertEqual(self.turns, [])

    def test_results_for_a_turn_go_to_its_thread(self):
        # the whiteboard tool, called from a phone turn: its line comes back to that thread
        p = self.make()
        done = p.results_for(PhoneTurn("user", "read the whiteboard", "m1", "t7", True))
        done("the board says x")
        t = self.turns[0]
        self.assertEqual((t.kind, t.text, t.thread, t.voice), ("result", "the board says x", "t7", True))
        self.assertNotEqual(t.id, "m1")

    def test_results_for_never_raises(self):
        def boom(t):
            raise RuntimeError("x")
        p = self.make(submit=boom)
        with contextlib.redirect_stdout(io.StringIO()):
            p.results_for(PhoneTurn("user", "w", "m1", "t7", False))("line")
        m = self.msgs(p)[-1]
        self.assertEqual((m["kind"], m["thread"]), ("error", "t7"))

    def test_whiteboard_off(self):
        p = self.make(whiteboard=None)
        p.send(self.meta(mode="whiteboard"), jpeg())
        m = self.msgs(p)[-1]
        self.assertEqual((m["kind"], m["text"]), ("error", "The whiteboard reader is off."))

    def test_bad_meta(self):
        p = self.make()
        for meta, photo in [(self.meta(mode="x"), None), (self.meta(mode="photo"), None),
                            (self.meta(mode="whiteboard"), None), (self.meta(text=""), None),
                            (self.meta(text="  "), None)]:
            with self.assertRaises(ValueError):
                p.send(meta, photo)
        with self.assertRaises(MediaError):
            p.send(self.meta(mode="whiteboard"), b"junk")
        self.assertEqual(self.turns, [])


class ReplyTests(Case):
    def turn(self, voice):
        return PhoneTurn("user", "q", "i", "t1", voice)

    def test_reply_with_voice_has_audio(self):
        p = self.make()
        p.reply(self.turn(True), "Hello")
        m = self.msgs(p)[0]
        self.assertEqual(self.renders, ["Hello"])
        self.assertEqual(m["audio"], f"/api/phone/audio/{m['id']}.wav")
        self.assertEqual(p.audio(m["id"])[:4], b"RIFF")

    def test_reply_without_voice_has_none(self):
        p = self.make()
        p.reply(self.turn(False), "Hello")
        self.assertIsNone(self.msgs(p)[0]["audio"])
        self.assertEqual(self.renders, [])

    def test_render_failing_still_replies(self):
        def boom(t):
            raise RuntimeError("x")
        p = self.make(render=boom)
        with contextlib.redirect_stdout(io.StringIO()):
            p.reply(self.turn(True), "Hello")
        m = self.msgs(p)[0]
        self.assertEqual((m["kind"], m["text"], m["audio"]), ("reply", "Hello", None))

    def test_render_giving_nothing_has_no_audio(self):
        for nothing in (None, np.zeros(0, np.float32)):
            p = self.make(render=lambda t, nothing=nothing: nothing)
            with contextlib.redirect_stdout(io.StringIO()):
                p.reply(self.turn(True), "Hello")
            m = self.msgs(p)[0]
            self.assertEqual((m["kind"], m["text"], m["audio"]), ("reply", "Hello", None))
            self.assertIsNone(p.audio(m["id"]))

    def test_empty_reply_is_an_error(self):
        p = self.make()
        p.reply(self.turn(True), "  ")
        m = self.msgs(p)[0]
        self.assertEqual((m["kind"], m["text"]), ("error", "Appy couldn't answer that."))

    def test_audio_expires_after_10_minutes(self):
        p = self.make()
        p.reply(self.turn(True), "Hello")
        mid = self.msgs(p)[0]["id"]
        self.clock[0] = 599
        self.assertIsNotNone(p.audio(mid))
        self.clock[0] = 601
        self.assertIsNone(p.audio(mid))


class OutboxTests(Case):
    def test_wait_returns_what_came_between_polls(self):
        p = self.make()
        for i in range(3):
            p._post("t", "status", str(i))
        first = p.wait(0, 0)[0]["n"]
        self.assertEqual([m["n"] for m in p.wait(first)], [first + 1, first + 2])

    def test_wait_times_out_empty(self):
        self.assertEqual(self.make().wait(0, 0.05), [])

    def test_wait_wakes_on_a_post(self):
        p = self.make()
        threading.Timer(0.05, p._post, ("t", "status", "x")).start()
        self.assertEqual(len(p.wait(0, 5)), 1)

    def test_wait_after_a_restart_returns_what_is_kept(self):
        p = self.make()
        p._post("t", "status", "hi")
        self.assertEqual([m["text"] for m in p.wait(99, 0)], ["hi"])

    def test_a_restarted_hub_is_never_hidden_by_an_old_since(self):
        old = self.make(wall=lambda: 1000.0)
        for _ in range(5):
            old._post("t", "status", "old")
        since = old.wait(0, 0)[-1]["n"]
        new = self.make(wall=lambda: 2000.0)
        for i in range(7):
            new._post("t", "status", str(i))
            self.assertEqual(len(new.wait(since, 0)), i + 1)

    def test_outbox_keeps_50(self):
        p = self.make()
        for i in range(60):
            p._post("t", "status", str(i))
        got = p.wait(0, 0)
        self.assertEqual((len(got), got[-1]["n"] - got[0]["n"]), (50, 49))


class MiscTests(Case):
    def test_hear(self):
        p = self.make()
        self.assertEqual(p.hear(wav(0.3)), "hello")
        self.assertEqual(len(self.heard[0]), 1600)
        self.assertEqual(p.hear(wav(0.0)), "")
        self.assertEqual(len(self.heard), 1)
        p2 = self.make(recognize=lambda a: None)
        self.assertEqual(p2.hear(wav(0.3)), "")
        with self.assertRaises(MediaError):
            p.hear(b"junk")

    def test_project_list(self):
        p = self.make()
        self.assertEqual(p.project_list(), [{"slug": None, "title": "General"}])
        self.projects = lambda: [{"slug": "fifi", "title": "Fifi", "x": 1},
                                 {"slug": "general", "title": "General"}]
        self.assertEqual(p.project_list(), [{"slug": None, "title": "General"},
                                            {"slug": "fifi", "title": "Fifi"}])


class FolderTests(Case):
    def test_camera_shots_are_saved_in_the_folder(self):
        p = self.make()
        data = jpeg()
        p.send(self.meta(mode="photo"), data)
        p.send(self.meta(mode="whiteboard"), data)
        self.assertEqual(sorted(f.name for f in self.dir.iterdir()),
                         ["2026-12-19 14.02.05 (2).jpg", "2026-12-19 14.02.05.jpg"])
        self.assertEqual((self.dir / "2026-12-19 14.02.05.jpg").read_bytes(), data)

    def test_upload_saves_the_original(self):
        p = self.make()
        data = b"\x89PNG\r\n\x1a\nrest"
        self.assertEqual(p.upload("pic.PNG", data), "pic.PNG")
        self.assertEqual((self.dir / "pic.PNG").read_bytes(), data)
        self.assertEqual(self.turns, [])
        self.assertEqual(self.msgs(p), [])
        self.assertEqual([f.name for f in self.dir.iterdir()], ["pic.PNG"])

    def test_upload_names(self):
        p = self.make()
        j = b"\xff\xd8\xff\xe0data"
        self.assertEqual(p.upload("../../etc/x.jpg", j), "x.jpg")
        self.assertEqual(p.upload("x.jpg", j), "x (2).jpg")
        self.assertEqual(p.upload("x.jpg", j), "x (3).jpg")
        self.assertEqual(p.upload(".hidden.png", j), "hidden.png")
        self.assertEqual(p.upload("", j), "2026-12-19 14.02.05.jpg")
        self.assertEqual(p.upload("C:\\a\\b<>c.heic", j), "bc.heic")
        self.assertEqual(p.upload("noext", b"RIFF\0\0\0\0WEBPx"), "noext.webp")
        self.assertLessEqual(len(p.upload("a" * 300 + ".jpg", j)), 100)
        self.assertEqual(list(self.dir.glob("*.part")), [])

    def test_upload_not_an_image(self):
        p = self.make()
        with self.assertRaises(MediaError):
            p.upload("a.txt", b"hello")
        self.assertFalse(self.dir.exists() and any(self.dir.iterdir()))

    def test_nothing_is_ever_pruned(self):
        p = self.make()
        for _ in range(60):
            p.send(self.meta(mode="photo"), jpeg())
        self.assertEqual(len(list(self.dir.iterdir())), 60)


if __name__ == "__main__":
    unittest.main()
