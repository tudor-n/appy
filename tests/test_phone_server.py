import base64
import contextlib
import io
import json
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np

import phone
from phone.hub import BadMeta, Phone
from phone.media import MediaError, decode_wav
from phone.server import guard, serve
from tablet.pairing import Pairing, PairingError

OK = dict(method="GET", path="/api/phone/projects", peer="100.101.1.2",
          host="100.105.113.82:8005", allowed_hosts={"100.105.113.82", "yeyeye",
                                                      "yeyeye.tail1.ts.net"},
          content_type=None, authed=True)


def g(**kw):
    return guard(**{**OK, **kw})


def wav_bytes(rate):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * 160)
    return b.getvalue()


def b64s(data):
    return base64.b64encode(data).decode()


PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 100


class TestGuard(unittest.TestCase):
    def test_guard(self):
        self.assertIsNone(g())
        self.assertIsNone(g(peer="127.0.0.1"))
        self.assertEqual(g(peer="8.8.8.8")[0], 403)
        self.assertEqual(g(peer="192.168.0.5")[0], 403)
        self.assertEqual(g(peer="100.128.0.1")[0], 403)  # just past 100.64.0.0/10
        self.assertEqual(g(peer="not an ip")[0], 403)
        self.assertEqual(g(host="evil.com")[0], 403)
        self.assertEqual(g(host="")[0], 403)
        self.assertEqual(g(host="yeyeye:abc")[0], 403)
        for host in ("100.105.113.82:8005", "100.105.113.82", "yeyeye",
                     "YeYeYe:8005", "yeyeye.tail1.ts.net:8005"):
            self.assertIsNone(g(host=host), host)
        self.assertEqual(g(authed=False)[0], 401)
        self.assertEqual(g(authed=False, path="/api/phone/audio/x.wav")[0], 401)
        self.assertIsNone(g(authed=False, method="POST", path="/api/phone/pair",
                            content_type="application/json"))
        self.assertEqual(g(path="/api/phone/../x")[0], 404)
        self.assertEqual(g(path="/api/phone//x")[0], 404)
        self.assertEqual(g(path="/other")[0], 404)
        self.assertEqual(g(method="POST", content_type="text/plain")[0], 415)
        self.assertEqual(g(method="POST", content_type=None)[0], 415)
        self.assertIsNone(g(method="POST", content_type="application/json; charset=utf-8"))
        # the peer and host are checked before auth, so a stranger learns nothing
        self.assertEqual(g(peer="8.8.8.8", authed=False)[0], 403)


class FakePhone:
    def __init__(self, photos):
        self.pairing = Pairing(Path(photos) / "devices.json")
        self.saved, self.sent, self.outbox, self.boom = [], [], [], None
        self.gone = False

    def pair(self, code, name):
        return self.pairing.redeem(code, name)

    def device(self, token):
        return self.pairing.device(token)

    def project_list(self):
        return [{"slug": None, "title": "General"}]

    def hear(self, wav):
        decode_wav(wav)
        return "hello there"

    def send(self, meta, photo):
        if self.boom:
            raise self.boom
        self.sent.append((meta, photo))
        return "id1"

    def upload(self, name, data):
        if data[:8] != PNG[:8]:
            raise MediaError("not an image")
        if self.boom:
            raise self.boom
        self.saved.append((name, len(data)))
        return name

    def audio(self, msg_id):
        return b"RIFFxx" if msg_id == "abc" else None

    def wait(self, since, timeout=25.0):
        deadline = time.monotonic() + min(timeout, 3)
        while time.monotonic() < deadline:
            fresh = [m for m in self.outbox if m["n"] > since]
            if fresh:
                return fresh
            time.sleep(0.01)
        return []


class ServerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fake = FakePhone(self.tmp.name)
        self.server = serve(self.fake, "127.0.0.1", 0, {"127.0.0.1"})
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        code = self.fake.pairing.new_code()
        self.token = self.call("POST", "/api/phone/pair", {"code": code, "name": "Pixel"},
                          token=None)[1]["token"]

    def call(self, method, path, body=None, token="", raw=None, ctype="application/json",
             headers=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.url + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", ctype)
        tok = self.token if token == "" else token
        if tok:
            req.add_header("Authorization", f"Bearer {tok}")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                payload = r.read()
                status, ctype_out = r.status, r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            payload, status, ctype_out = e.read(), e.code, e.headers.get("Content-Type", "")
            e.close()
        return status, (json.loads(payload) if "json" in ctype_out else payload)


class TestServer(ServerCase):
    def test_pair_then_use_the_token(self):
        self.assertEqual(self.call("GET", "/api/phone/projects")[1],
                         {"projects": [{"slug": None, "title": "General"}]})
        status, body = self.call("POST", "/api/phone/pair", {"code": "000000", "name": "x"},
                                 token=None)
        self.assertEqual(status, 403)
        # the phone's own line, never the tablet's "pair the tablet"
        self.assertEqual(body, {"error": "That code isn't right, or it ran out. Say \"pair the "
                                         "phone\" to Appy for a new one."})
        with self.assertRaises(PairingError) as tablet:
            Pairing(Path(self.tmp.name) / "t.json").redeem("000000", "x")
        self.assertIn('"pair the tablet"', str(tablet.exception))  # the tablet's is unchanged

    def test_wrong_token_is_401(self):
        self.assertEqual(self.call("GET", "/api/phone/projects", token="nope")[0], 401)
        self.assertEqual(self.call("GET", "/api/phone/projects", token=None)[0], 401)
        self.assertEqual(self.call("POST", "/api/phone/hear", {}, token="nope")[0], 401)

    def test_bad_host_is_403(self):
        self.assertEqual(self.call("GET", "/api/phone/projects", headers={"Host": "evil.com"})[0], 403)

    def test_bad_bodies(self):
        self.assertEqual(self.call("POST", "/api/phone/hear", raw=b"nope")[0], 400)
        self.assertEqual(self.call("POST", "/api/phone/hear", raw=b"[1]")[0], 400)
        self.assertEqual(self.call("POST", "/api/phone/hear", {"audio": "!!!"})[0], 400)
        self.assertEqual(self.call("POST", "/api/phone/hear", {"audio": b64s(wav_bytes(44100))})[0], 400)
        self.assertEqual(self.call("POST", "/api/phone/hear", ctype="text/plain", raw=b"{}")[0], 415)
        big = {"mode": "text", "text": "x" * (9 * 1024 * 1024)}
        self.assertEqual(self.call("POST", "/api/phone/send", big)[0], 413)
        self.assertEqual(self.call("POST", "/api/phone/pair", {"code": "x" * 5000},
                                   token=None)[0], 413)
        status, body = self.call("POST", "/api/phone/hear", {"audio": b64s(wav_bytes(16000))})
        self.assertEqual((status, body), (200, {"text": "hello there"}))

    def test_send(self):
        photo = b64s(b"\xff\xd8\xff jpeg")
        status, body = self.call("POST", "/api/phone/send",
                                 {"mode": "photo", "text": "hi", "photo": photo})
        self.assertEqual((status, body), (200, {"id": "id1"}))
        self.assertEqual(self.fake.sent[-1], ({"mode": "photo", "text": "hi"}, b"\xff\xd8\xff jpeg"))
        self.call("POST", "/api/phone/send", {"mode": "text", "text": "hi", "photo": None})
        self.assertIsNone(self.fake.sent[-1][1])

    def test_failures_keep_the_server_serving(self):
        self.fake.boom = BadMeta("mode must be whiteboard, photo or text")
        self.assertEqual(self.call("POST", "/api/phone/send", {"mode": "x"})[0], 400)
        self.fake.boom = RuntimeError("model down")
        with contextlib.redirect_stdout(io.StringIO()) as log:
            status, body = self.call("POST", "/api/phone/send", {"mode": "text", "text": "a"})
        self.assertEqual((status, body), (500, {"error": "Appy hit a problem."}))
        self.assertIn("RuntimeError", log.getvalue())
        self.fake.boom = OSError("disk full")
        with contextlib.redirect_stdout(io.StringIO()):
            status, body = self.call("POST", "/api/phone/upload",
                                     {"name": "a.png", "data": b64s(PNG)})
        self.assertEqual((status, body), (500, {"error": "Couldn't save it on the laptop."}))
        self.fake.boom = None
        self.assertEqual(self.call("GET", "/api/phone/projects")[0], 200)

    def test_unexpected_errors_are_500_not_404(self):
        self.fake.boom = KeyError("x")
        with contextlib.redirect_stdout(io.StringIO()) as log:
            status, body = self.call("POST", "/api/phone/send", {"mode": "text", "text": "a"})
        self.assertEqual((status, body), (500, {"error": "Appy hit a problem."}))
        self.assertIn("KeyError", log.getvalue())
        self.fake.boom = ValueError("plain")
        with contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertEqual(self.call("POST", "/api/phone/send", {"mode": "x"})[0], 500)
        self.assertIn("ValueError", log.getvalue())
        self.fake.boom = BadMeta("bad meta")
        self.assertEqual(self.call("POST", "/api/phone/send", {"mode": "x"})[0], 400)
        self.assertEqual(self.call("GET", "/api/phone/nope")[0], 404)

    def test_refused_post_with_a_body_still_gets_its_401(self):
        body = {"mode": "text", "text": "x" * 1_000_000}
        status, answer = self.call("POST", "/api/phone/send", body, token=None)
        self.assertEqual(status, 401)
        self.assertIn("error", answer)
        self.assertEqual(self.call("POST", "/api/phone/send", body, ctype="text/plain")[0], 415)
        # unauthenticated and over the pair cap: answered, then closed
        self.assertEqual(self.call("POST", "/api/phone/send", {"t": "x" * 10_000},
                                   token=None)[0], 401)

    def test_audio_needs_the_token_and_404s_when_gone(self):
        status, body = self.call("GET", "/api/phone/audio/abc.wav")
        self.assertEqual((status, body), (200, b"RIFFxx"))
        self.assertEqual(self.call("GET", "/api/phone/audio/abc.wav", token=None)[0], 401)
        self.assertEqual(self.call("GET", "/api/phone/audio/zzz.wav")[0], 404)

    def test_upload_route(self):
        png = PNG + b"\0" * (1024 * 1024)
        status, body = self.call("POST", "/api/phone/upload", {"name": "cat.png", "data": b64s(png)})
        self.assertEqual((status, body), (200, {"saved": "cat.png"}))
        self.assertEqual(self.fake.saved, [("cat.png", len(png))])
        self.assertEqual(self.call("POST", "/api/phone/upload",
                                   {"name": "a.png", "data": b64s(b"not an image")})[0], 400)
        huge = {"name": "a.png", "data": "A" * (36 * 1024 * 1024)}
        self.assertEqual(self.call("POST", "/api/phone/upload", huge)[0], 413)
        # a body under the cap whose file is over 25 MB is refused too
        over = {"name": "a.png", "data": b64s(PNG + b"\0" * 25_100_000)}
        self.assertEqual(self.call("POST", "/api/phone/upload", over)[0], 413)
        self.assertEqual(self.call("GET", "/api/phone/projects")[0], 200)

    def test_wait_long_polls(self):
        def post():
            time.sleep(0.1)
            self.fake.outbox.append({"n": 5, "id": "m", "kind": "reply"})
        threading.Thread(target=post).start()
        t0 = time.monotonic()
        status, body = self.call("GET", "/api/phone/wait?since=3")
        self.assertEqual(status, 200)
        self.assertLess(time.monotonic() - t0, 2)
        self.assertEqual([m["n"] for m in body["messages"]], [5])
        self.assertEqual(body["last"], 5)

    def test_wait_empty_keeps_since(self):
        self.fake.wait = lambda since, timeout=25.0: []
        self.assertEqual(self.call("GET", "/api/phone/wait?since=7")[1], {"messages": [], "last": 7})
        self.assertEqual(self.call("GET", "/api/phone/wait?since=x")[0], 400)
        self.assertEqual(self.call("GET", "/api/phone/wait")[0], 400)


STATUS = {"BackendState": "Running",
          "Self": {"HostName": "yeyeye", "DNSName": "yeyeye.tail1.ts.net.",
                   "TailscaleIPs": ["fd7a:115c::1", "100.105.113.82"]}}


def fake_run(data=STATUS, fail=None):
    def run(cmd, **kw):
        if fail:
            raise fail
        assert cmd[:2] == ["tailscale", "status"]
        return SimpleNamespace(stdout=json.dumps(data), returncode=0)
    return run


class TestServe(unittest.TestCase):
    def test_refuses_to_bind_every_interface(self):
        with self.assertRaises(OSError):
            serve(None, "0", 0, {"0"})


class TestBuild(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        # a build() that forgets `pairing` still never reads the real devices file
        real = phone.PHONE_DEVICES
        phone.PHONE_DEVICES = self.tmp / "default-devices.json"
        self.addCleanup(setattr, phone, "PHONE_DEVICES", real)

    def kw(self):
        return dict(submit=lambda t: None, recognize=lambda a: "", describe=lambda b: "",
                    render=None, pairing=Pairing(self.tmp / "devices.json"))

    def test_build_uses_the_pairing_it_is_given(self):
        with tempfile.TemporaryDirectory() as d:
            p = phone.build({"APPY_PHONE_HOST": "127.0.0.1", "APPY_PHONE_PHOTOS": d},
                            tailnet=lambda: None, **self.kw())
        self.assertEqual(p.pairing.path, self.tmp / "devices.json")

    def test_tailnet_self_parses_status_json(self):
        self.assertEqual(phone.tailnet_self(fake_run()),
                         {"ip": "100.105.113.82", "names": {"yeyeye", "yeyeye.tail1.ts.net"}})

    def test_magicdns_short_name_from_the_dns_name(self):
        # MagicDNS names a machine by its DNS name's first label, which needn't be its HostName
        status = {"BackendState": "Running",
                  "Self": {"HostName": "Yeyeye-Laptop", "DNSName": "yeyeye.tail1234.ts.net.",
                           "TailscaleIPs": ["100.105.113.82"]}}
        names = phone.tailnet_self(fake_run(status))["names"]
        self.assertEqual(names, {"Yeyeye-Laptop", "yeyeye.tail1234.ts.net", "yeyeye"})
        self.assertIsNone(g(host="yeyeye:8005", allowed_hosts={"100.105.113.82", *names}))
        no_dns = {"BackendState": "Running",
                  "Self": {"HostName": "yeyeye", "TailscaleIPs": ["100.105.113.82"]}}
        self.assertEqual(phone.tailnet_self(fake_run(no_dns))["names"], {"yeyeye"})

    def test_tailnet_self_none_when_down(self):
        self.assertIsNone(phone.tailnet_self(fake_run(fail=FileNotFoundError())))
        self.assertIsNone(phone.tailnet_self(fake_run(fail=subprocess.CalledProcessError(1, "x"))))
        self.assertIsNone(phone.tailnet_self(fake_run({**STATUS, "BackendState": "Stopped"})))
        self.assertIsNone(phone.tailnet_self(fake_run({"Self": {"TailscaleIPs": []}})))
        self.assertIsNone(phone.tailnet_self(fake_run({})))

    def test_build_off_without_tailscale(self):
        with contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertIsNone(phone.build({}, tailnet=lambda: None, **self.kw()))
        self.assertEqual(len(log.getvalue().strip().splitlines()), 1)

    def test_build_off_switch(self):
        called = []
        self.assertIsNone(phone.build({"APPY_PHONE": "0"}, tailnet=lambda: called.append(1),
                                      **self.kw()))
        self.assertEqual(called, [])

    def test_build_binds_the_tailnet_address(self):
        with tempfile.TemporaryDirectory() as d:
            p = phone.build({"APPY_PHONE_PHOTOS": d},
                            tailnet=lambda: phone.tailnet_self(fake_run()), **self.kw())
            self.assertIsInstance(p, Phone)
            self.assertEqual(p.photos_dir, Path(d))
            host, port, allowed = p.listen
            self.assertEqual((host, port), ("100.105.113.82", 8005))
            self.assertEqual(allowed, {"100.105.113.82", "yeyeye", "yeyeye.tail1.ts.net"})

    def test_photos_folder_setting(self):
        def photos(value):
            env = {"APPY_PHONE_HOST": "127.0.0.1"}
            if value is not None:
                env["APPY_PHONE_PHOTOS"] = value
            return phone.build(env, tailnet=lambda: None, **self.kw()).photos_dir
        self.assertEqual(photos(None), phone.PHOTOS)
        self.assertEqual(photos(""), phone.PHOTOS)
        self.assertEqual(photos("   "), phone.PHOTOS)  # not a relative folder named "   "
        self.assertEqual(photos(" /tmp/appy photos "), Path("/tmp/appy photos"))

    def test_unspecified_host_is_refused(self):
        for host in ("0.0.0.0", "::", "[::]"):
            with contextlib.redirect_stdout(io.StringIO()) as log:
                self.assertIsNone(phone.build({"APPY_PHONE_HOST": host},
                                              tailnet=lambda: None, **self.kw()), host)
            self.assertEqual(len(log.getvalue().strip().splitlines()), 1)

    def test_host_override(self):
        with tempfile.TemporaryDirectory() as d:
            p = phone.build({"APPY_PHONE_HOST": "127.0.0.1", "APPY_PHONE_PHOTOS": d},
                            tailnet=lambda: self.fail("no tailscale call"), **self.kw())
            self.assertEqual(p.listen, ("127.0.0.1", 8005, {"127.0.0.1"}))


if __name__ == "__main__":
    unittest.main()
