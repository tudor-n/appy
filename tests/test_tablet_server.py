"""The tablet hub (tablet/hub.py), its state (tablet/view.py) and the server (tablet/server.py).
The server runs for real on a loopback port; the LAN side is tested through guard()."""
import http.client
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

import tablet as tablet_pkg
from tablet import server as server_mod
from tablet.hub import NO_LOOK, NO_TEXT, NO_WHITEBOARD, Tablet
from tablet.mermaid import Diagrams
from tablet.server import guard
from tablet.view import dummy_link, when


def png(w=40, h=20) -> bytes:
    return cv2.imencode(".png", np.full((h, w, 3), 128, np.uint8))[1].tobytes()


class GuardTests(unittest.TestCase):
    def g(self, path, peer="192.168.0.50", host="192.168.0.200:8003", method="GET",
          origin=None, ctype=None, paired=False):
        return guard(method, path, peer, host, origin, ctype, paired)

    def test_the_lan_reaches_only_the_tablet(self):
        self.assertIsNone(self.g("/tablet"))
        self.assertIsNone(self.g("/tablet/tablet.js"))
        self.assertEqual(self.g("/api/requests", method="POST", ctype="application/json")[0], 403)
        self.assertEqual(self.g("/api/requests/r-1")[0], 403)
        self.assertEqual(self.g("/")[0], 403)
        self.assertEqual(self.g("/tablets")[0], 403)

    def test_the_lan_needs_pairing_past_the_page(self):
        self.assertEqual(self.g("/api/tablet/state"), (401, "this tablet isn't paired"))
        self.assertIsNone(self.g("/api/tablet/state", paired=True))
        self.assertEqual(self.g("/api/tablet/hub/model/0123456789abcdef")[0], 401)
        self.assertIsNone(self.g("/api/tablet/hub/model/0123456789abcdef", paired=True))
        self.assertIsNone(self.g("/api/tablet/pair", method="POST", ctype="application/json"))

    def test_loopback_needs_no_pairing(self):
        self.assertIsNone(self.g("/api/tablet/state", peer="127.0.0.1", host="127.0.0.1:8003"))
        self.assertIsNone(self.g("/api/requests", peer="127.0.0.1", host="localhost:8003",
                                 method="POST", ctype="application/json; charset=utf-8"))

    def test_a_name_for_a_host_is_refused(self):
        self.assertEqual(self.g("/tablet", host="evil.example:8003")[0], 403)
        self.assertEqual(self.g("/api/requests", peer="127.0.0.1", host="evil.example:8003")[0], 403)
        self.assertEqual(self.g("/tablet", host="localhost:8003")[0], 403)  # from the LAN

    def test_another_origin_is_refused(self):
        self.assertEqual(self.g("/api/tablet/notes", method="POST", ctype="application/json",
                                origin="http://evil.example", paired=True)[0], 403)
        self.assertIsNone(self.g("/api/tablet/notes", method="POST", ctype="application/json",
                                 origin="http://192.168.0.200:8003", paired=True))

    def test_a_post_must_be_json(self):
        self.assertEqual(self.g("/api/requests", peer="127.0.0.1", host="127.0.0.1:8003",
                                method="POST", ctype="text/plain")[0], 415)

    def test_only_the_page_route_takes_a_png(self):
        page = "/api/tablet/hub/smartboard/page"
        self.assertIsNone(self.g(page, method="POST", ctype="image/png", paired=True))
        self.assertEqual(self.g("/api/tablet/hub/ui", method="POST", ctype="image/png", paired=True)[0], 415)
        self.assertEqual(self.g(page, method="POST", ctype="application/json", paired=True),
                         (415, "send a PNG"))
        self.assertEqual(self.g(page, method="POST", ctype="image/png")[0], 401)
        self.assertEqual(self.g(page, method="POST", ctype="image/png", paired=True,
                                origin="http://evil.example")[0], 403)

    def test_dot_dot(self):
        self.assertEqual(self.g("/tablet/../api/requests")[0], 404)


class ViewTests(unittest.TestCase):
    def test_dummy_link(self):
        self.assertEqual(dummy_link("http://127.0.0.1:8080", "192.168.0.200:8003"),
                         "http://192.168.0.200:8080/?home=http%3A%2F%2F192.168.0.200%3A8003%2Ftablet")
        self.assertEqual(dummy_link("http://10.0.0.9:8080/x?a=1", "192.168.0.200:8003"),
                         "http://10.0.0.9:8080/x?a=1&home=http%3A%2F%2F192.168.0.200%3A8003%2Ftablet")

    def test_when(self):
        now = datetime(2026, 12, 12, 15, 0)
        self.assertEqual(when("2026-12-12T14:02:09", now), "14:02")
        self.assertEqual(when("2026-12-10T09:05:00", now), "12-10 09:05")
        self.assertEqual(when(None, now), "")

    def test_an_item_carries_a_stable_shown_key(self):
        # "when" changes format at midnight; the page keys "something new" on shown_seq
        from tablet.view import item_view
        item = {"id": "s-1", "kind": "text", "type": "text", "blocks": [], "shown_seq": 7,
                "shown_at": "2026-12-12T23:59:00", "created": "2026-12-12T23:59:00"}
        before = item_view(item, datetime(2026, 12, 12, 23, 59, 30))
        after = item_view(item, datetime(2026, 12, 13, 0, 0, 30))
        self.assertNotEqual(before["when"], after["when"])
        self.assertEqual(before["shown_seq"], 7)
        self.assertEqual(before["shown_seq"], after["shown_seq"])


class HubTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.notes, self.reqs = [], []
        self.drawn = []

        def render(src):
            self.drawn.append(src)
            return png(100, 50)
        self.t = Tablet(Path(self.tmp.name), on_note=self.notes.append,
                        on_request=self.reqs.append, diagrams=Diagrams(render=render),
                        probe=lambda url: True, clock=lambda: datetime(2026, 12, 12, 15, 0))

    def tearDown(self):
        self.tmp.cleanup()

    def test_show_last_look_without_one(self):
        self.assertEqual(json.loads(self.t.show("last_look")), {"error": NO_LOOK})
        self.assertEqual(json.loads(self.t.show("last_whiteboard")), {"error": NO_WHITEBOARD})

    def test_show_last_look_kept_earlier(self):
        self.t.store.add_image("look", png(), "the screen", show=False)
        self.assertEqual(self.t.state("127.0.0.1:8003", None)["shown"], [])
        self.assertEqual(json.loads(self.t.show("last_look"))["shown"], "last_look")
        shown = self.t.state("127.0.0.1:8003", None)["shown"]
        self.assertEqual(shown[0]["kind"], "look")
        self.assertTrue(shown[0]["url"].startswith("/api/tablet/shown/"))

    def test_a_recent_look_is_sent_as_now(self):
        with mock.patch("tablet.store._now", return_value="2026-12-12T14:59:00"):
            self.t.store.add_image("look", png(), "the laptop screen · 14:59", show=False)
        result = json.loads(self.t.show("last_look"))
        self.assertEqual(result, {"shown": "last_look", "taken": "14:59", "note": "It's on the tablet now."})

    def test_an_old_look_says_how_old_it_is(self):
        # live 13 Dec: the 12:10 screenshot went out at 13:39 as "It's on the tablet now."
        with mock.patch("tablet.store._now", return_value="2026-12-12T13:30:00"):
            self.t.store.add_image("look", png(), "the laptop screen · 13:30", show=False)
        result = json.loads(self.t.show("last_look"))
        self.assertEqual((result["shown"], result["taken"], result["age_min"], result["stale"]),
                         ("last_look", "13:30", 90, True))
        self.assertIn("the 13:30 screenshot (the laptop screen), 90 min old, not a new one", result["note"])
        self.assertNotIn("now", result["note"])
        self.assertEqual(self.t.state("127.0.0.1:8003", None)["shown"][0]["kind"], "look")

    def test_the_age_note_names_where_it_went(self):
        with mock.patch("tablet.store._now", return_value="2026-12-12T13:30:00"):
            old = self.t.store.add_image("look", png(), "the laptop screen · 13:30", show=False)
        note = self.t._age_note("look", old, where="on the smartboard")["note"]
        self.assertTrue(note.startswith("It's on the smartboard, but it's the 13:30 screenshot"), note)
        with mock.patch("tablet.store._now", return_value="2026-12-12T14:59:00"):
            new = self.t.store.add_image("look", png(), "the screen", show=False)
        self.assertEqual(self.t._age_note("look", new, where="on the smartboard")["note"],
                         "It's on the smartboard now.")
        self.assertEqual(self.t._age_note("look", new)["note"], "It's on the tablet now.")

    def test_a_screenshot_from_the_panel_has_its_own_label(self):
        self.t.store.add_image("screenshot", png(), "drawing", origin="m-1")
        self.t.store.add_image("smartboard", png(), "Smartboard page", origin="b-x")
        labels = [i["label"] for i in self.t.state("127.0.0.1:8003", None)["shown"]]
        self.assertEqual(labels, ["smartboard", "screenshot"])

    def test_the_age_in_words(self):
        for created, words in (("2026-12-12T14:57:30", "2 min old"), ("2026-12-12T11:40:00", "about 3 h old"),
                               ("2026-12-11T18:05:00", "the 11 Dec 18:05 screenshot"),
                               ("2026-12-09T15:00:00", "3 days old")):
            with mock.patch("tablet.store._now", return_value=created):
                self.t.store.add_image("look", png(), "the screen", show=False)
            self.assertIn(words, json.loads(self.t.show("last_look"))["note"], created)

    def test_an_old_whiteboard_says_how_old_it_is(self):
        with mock.patch("tablet.store._now", return_value="2026-12-12T12:00:00"):
            self.t.store.add_text("whiteboard", "# Gripper", caption="Gripper", show=False, group="g")
            self.t.store.add_image("whiteboard", png(), "Gripper", show=False, group="g")
        result = json.loads(self.t.show("last_whiteboard"))
        self.assertTrue(result["stale"])
        self.assertIn("the 12:00 whiteboard capture (Gripper), about 3 h old", result["note"])
        with mock.patch("tablet.store._now", return_value="2026-12-12T14:59:30"):
            self.t.store.add_image("whiteboard", png(), "Board", show=False, group="h")
        self.assertEqual(json.loads(self.t.show("last_whiteboard"))["note"], "It's on the tablet now.")

    def test_age_of_latest(self):
        self.assertIsNone(self.t.age_of_latest("look"))
        with mock.patch("tablet.store._now", return_value="2026-12-12T14:58:00"):
            self.t.store.add_image("look", png(), "the screen", show=False)
        self.assertEqual(self.t.age_of_latest("look"), 120.0)

    def test_show_text_with_a_diagram(self):
        result = json.loads(self.t.show("text", "# Plan\n\n```mermaid\ngraph TD; A-->B\n```"))
        self.assertEqual((result["diagrams"], result["undrawn"]), (1, 0))
        self.assertEqual(self.drawn, ["graph TD; A-->B"])
        item = self.t.state("127.0.0.1:8003", None)["shown"][0]
        self.assertEqual(item["caption"], "Plan")
        self.assertEqual(item["blocks"][1]["t"], "img")

    def test_show_text_errors(self):
        self.assertEqual(json.loads(self.t.show("text")), {"error": NO_TEXT})
        self.assertIn("error", json.loads(self.t.show("nope")))

    def test_undrawn_diagram_is_said(self):
        t = Tablet(Path(self.tmp.name) / "b", diagrams=Diagrams(render=mock.Mock(
            side_effect=__import__("tablet.mermaid").mermaid.MermaidError("bad"))), probe=lambda u: False)
        result = json.loads(t.show("text", "```mermaid\nx\n```"))
        self.assertEqual(result["undrawn"], 1)
        self.assertIn("couldn't be drawn", result["note"])

    def test_badges_and_state_bump_the_version(self):
        v = self.t.version
        self.t.set_badge("claude", "1 Claude waiting", attention=True)
        self.assertGreater(self.t.version, v)
        st = self.t.state("127.0.0.1:8003", None)
        self.assertEqual(st["badges"], [{"text": "1 Claude waiting", "attention": True}])
        v = self.t.version
        self.t.set_badge("claude", "1 Claude waiting", attention=True)
        self.assertEqual(self.t.version, v)  # no change, no bump
        self.t.set_badge("claude", None)
        self.assertEqual(self.t.state("x", None)["badges"], [])
        self.t.set_appy_state("thinking")
        self.assertEqual(self.t.state("x", None)["appy"], {"state": "thinking", "label": "thinking"})

    def test_a_request_is_a_badge_and_its_answer_a_note(self):
        req = self.t.post_request("Arm", ["a", "b"], None)
        self.assertEqual(self.reqs, [req])
        st = self.t.state("192.168.0.200:8003", {"name": "Workbench tablet"})
        self.assertEqual(st["badges"][0]["text"], "1 request in NOTES")
        self.assertEqual(st["requests"][0]["items"], ["a", "b"])
        self.assertEqual(st["device"], "Workbench tablet")
        self.assertEqual(st["dummy"]["url"],
                         "http://192.168.0.200:8080/?home=http%3A%2F%2F192.168.0.200%3A8003%2Ftablet")
        done = self.t.answer(req["id"], {"0": "412 mm"}, "abcdefgh12")
        self.assertEqual(done["note"]["text"], "Measurements: Arm\n- a: 412 mm\n(not answered: b)")
        self.assertEqual(self.notes, [done["note"]])
        again = self.t.answer(req["id"], {"0": "412 mm"}, "abcdefgh12")
        self.assertTrue(again["duplicate"])
        self.assertEqual(len(self.notes), 1)
        with self.assertRaises(LookupError):
            self.t.answer(req["id"], {"0": "1"}, "zzzzzzzz99")
        self.assertEqual(self.t.state("x", None)["requests"], [])

    def test_wait(self):
        v = self.t.version
        self.assertEqual(self.t.wait(v - 1, 5), v)  # behind: at once
        t0 = time.monotonic()
        threading.Timer(0.05, self.t.changed).start()
        self.assertEqual(self.t.wait(v, 5), v + 1)
        self.assertLess(time.monotonic() - t0, 2)
        self.assertEqual(self.t.wait(v + 1, 0.01), v + 1)

    def test_a_hook_that_raises_keeps_the_note(self):
        t = Tablet(Path(self.tmp.name) / "c", on_note=mock.Mock(side_effect=RuntimeError("x")),
                   probe=lambda u: False)
        note, new = t.add_note("hi")
        self.assertTrue(new)
        self.assertEqual(t.notes.last()["id"], note["id"])

    def test_build_honours_the_off_switch(self):
        self.assertIsNone(tablet_pkg.build(env={"APPY_TABLET": "0"}))
        t = tablet_pkg.build(env={"DUMMY_URL": "http://10.0.0.2:8080"}, root=Path(self.tmp.name) / "d")
        self.assertEqual(t.dummy_url, "http://10.0.0.2:8080")


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.notes, self.reqs = [], []
        self.t = Tablet(Path(self.tmp.name), on_note=self.notes.append, on_request=self.reqs.append,
                        probe=lambda url: False)
        self.assertTrue(self.t.start("127.0.0.1", 0))
        self.port = self.t.port

    def tearDown(self):
        self.t.stop()
        self.tmp.cleanup()

    def call(self, method, path, body=None, headers=None, timeout=10):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = raw
        return resp.status, parsed, resp

    def test_the_page_and_its_assets(self):
        status, body, resp = self.call("GET", "/tablet")
        self.assertEqual(status, 200)
        self.assertEqual(resp.getheader("Content-Type"), "text/html; charset=utf-8")
        self.assertEqual(self.call("GET", "/tablet/logic.js")[0], 200)
        self.assertEqual(self.call("GET", "/tablet/nope.js")[0], 404)
        status, body, resp = self.call("GET", "/tablet/icon.png")
        self.assertEqual(status, 200)
        self.assertEqual(resp.getheader("Content-Type"), "image/png")
        status, body, resp = self.call("GET", "/tablet/appy.appcache")
        self.assertEqual(resp.getheader("Content-Type"), "text/cache-manifest; charset=utf-8")
        self.assertTrue(body.startswith(b"CACHE MANIFEST\n# "))
        self.assertIn(b"NETWORK:\n*", body)

    def test_the_manifest_changes_with_an_asset(self):
        web = Path(self.tmp.name) / "web"
        web.mkdir()
        for name in ("index.html", "tablet.css", "kb.js", "logic.js", "tablet.js", "icon.png"):
            (web / name).write_text(name)
        with mock.patch.object(server_mod, "WEB", web):
            first = server_mod.manifest()
            (web / "tablet.js").write_text("changed")
            self.assertNotEqual(first, server_mod.manifest())

    def test_pairing_sets_a_long_cookie(self):
        status, body, _ = self.call("POST", "/api/tablet/pair", {"code": "000000"})
        self.assertEqual(status, 400)
        code = self.t.new_pairing_code()
        status, body, resp = self.call("POST", "/api/tablet/pair", {"code": code, "name": "Tab"})
        self.assertEqual(status, 200)
        cookie = resp.getheader("Set-Cookie")
        self.assertRegex(cookie, r"^appy_tablet=[\w-]+; Max-Age=315360000; Expires=.+ GMT; Path=/; "
                                 r"HttpOnly; SameSite=Strict$")
        self.assertEqual(body["device"]["name"], "Tab")

    def test_a_note_resent_lands_once(self):
        body = {"text": "hello there", "client_id": "abcdefgh12"}
        status, first, _ = self.call("POST", "/api/tablet/notes", body)
        self.assertEqual(status, 201)
        status, again, _ = self.call("POST", "/api/tablet/notes", body)
        self.assertEqual(status, 200)
        self.assertTrue(again["duplicate"])
        self.assertEqual(len(self.notes), 1)
        self.assertEqual(self.call("POST", "/api/tablet/notes", {"text": " "})[0], 400)
        status, _, _ = self.call("POST", f"/api/tablet/notes/{first['note']['id']}/delete", {})
        self.assertEqual(status, 200)
        self.assertEqual(self.call("GET", "/api/tablet/state")[1]["notes"], [])
        self.assertEqual(self.call("POST", "/api/tablet/notes/n-x/delete", {})[0], 404)

    def test_state_and_long_poll(self):
        status, st, _ = self.call("GET", "/api/tablet/state")
        self.assertEqual(status, 200)
        self.assertEqual(st["dummy"]["label"], "arm offline")
        v = st["version"]
        self.assertEqual(self.call("GET", f"/api/tablet/wait?since={v - 1}")[1], {"version": v})
        threading.Timer(0.1, self.t.changed).start()
        t0 = time.monotonic()
        self.assertEqual(self.call("GET", f"/api/tablet/wait?since={v}")[1], {"version": v + 1})
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(self.call("GET", "/api/tablet/wait?since=x")[0], 400)

    def test_shown_files(self):
        item = self.t.store.add_image("look", png())
        status, body, resp = self.call("GET", f"/api/tablet/shown/{item['file']}")
        self.assertEqual(status, 200)
        self.assertEqual(resp.getheader("Content-Type"), "image/jpeg")
        self.assertEqual(self.call("GET", "/api/tablet/shown/index.json")[0], 404)
        kept = self.t.store.add_image("look", png(), show=False)  # Appy's own, never shown
        self.assertEqual(self.call("GET", f"/api/tablet/shown/{kept['file']}")[0], 404)

    def test_requests_and_waiting_for_the_answer(self):
        status, body, _ = self.call("POST", "/api/requests", {"title": "Arm", "items": ["a"],
                                                              "cwd": None})
        self.assertEqual(status, 201)
        req = body["request"]
        self.assertEqual(len(self.reqs), 1)
        self.assertEqual(self.call("POST", "/api/requests", {"title": "", "items": ["a"]})[0], 400)
        threading.Timer(0.1, lambda: self.call(
            "POST", f"/api/tablet/requests/{req['id']}/answer", {"answers": {"0": "5 mm"}})).start()
        status, body, _ = self.call("GET", f"/api/requests/{req['id']}?wait=5")
        self.assertEqual(body["request"]["status"], "answered")
        self.assertEqual(body["request"]["answer"], "Measurements: Arm\n- a: 5 mm")
        self.assertEqual(self.call("GET", "/api/requests/r-nope")[0], 404)
        self.assertEqual(self.call("POST", f"/api/tablet/requests/{req['id']}/answer",
                                   {"answers": {"0": "1"}})[0], 409)

    def test_dismiss_a_request(self):
        req = self.t.post_request("Arm", ["a"], None)
        self.assertEqual(self.call("POST", f"/api/tablet/requests/{req['id']}/dismiss", {})[0], 200)
        self.assertEqual(self.call("POST", f"/api/tablet/requests/{req['id']}/dismiss", {})[0], 404)

    def test_a_post_that_isnt_json(self):
        status, _, _ = self.call("POST", "/api/tablet/notes", None,
                                 {"Content-Type": "text/plain", "Content-Length": "0"})
        self.assertEqual(status, 415)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("POST", "/api/tablet/notes", body=b"{nope",
                     headers={"Content-Type": "application/json"})
        self.assertEqual(conn.getresponse().status, 400)
        conn.close()

    def test_a_bad_content_length_is_refused(self):
        import socket
        for length in ("-1", "-5", "x", "1e3", "\xb2"):
            s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            s.sendall((f"POST /api/tablet/pair HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                       f"Content-Type: application/json\r\nContent-Length: {length}\r\n\r\n")
                      .encode())
            try:
                head = s.recv(200)
            finally:
                s.close()
            self.assertTrue(head.startswith(b"HTTP/1.0 400"), (length, head))

    def test_a_stalled_peer_times_out(self):
        import socket
        self.assertGreater(server_mod._Handler.timeout, server_mod.WAIT_S)
        with mock.patch.object(server_mod._Handler, "timeout", 0.5):
            s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            s.sendall((f"POST /api/tablet/pair HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                       "Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{").encode())
            t0 = time.monotonic()
            try:
                s.recv(200)  # the server gives up and closes (or answers), well before 5 s
            finally:
                s.close()
            self.assertLess(time.monotonic() - t0, 4)
            # the long-poll waits on a Condition, not the socket: the timeout doesn't cut it short
            v = self.call("GET", "/api/tablet/state")[1]["version"]
            threading.Timer(1.0, self.t.changed).start()
            self.assertEqual(self.call("GET", f"/api/tablet/wait?since={v}")[1], {"version": v + 1})

    def test_unknown(self):
        self.assertEqual(self.call("GET", "/nope")[0], 404)


if __name__ == "__main__":
    unittest.main()
