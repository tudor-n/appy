"""The workstation's figures for the board while Appy is off (workstation_stats.py): one route, a
token, private addresses only, one reading shared by whoever asks. The reader is a fake, or
lab_hosts' own with a fake /proc and a fake nvidia-smi: nothing here reads this machine or runs
nvidia-smi. The server listens on 127.0.0.1, on a port the system picks."""
import http.client
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import workstation_stats
from tests.test_lab_hosts import GPU, MEMINFO, STAT, proc
from workstation_stats import Server, Stats, allowed, read_token

TOKEN = "t" * 43
CARD = {"uptime_s": 7, "cpu": {"percent": 12}, "memory": {"used": 1, "total": 2}, "gpu": None,
        "disk": {"mount": "/", "used": 1, "total": 2}}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.now += s


class StatsTests(unittest.TestCase):
    def stats(self, gpu=None, asleep=lambda: False, stat=STAT):
        self.clock, self.smi = Clock(), mock.Mock(side_effect=gpu or (lambda: dict(GPU)))
        read = proc({"/proc/uptime": "86400.5 1.0", "/proc/stat": stat, "/proc/meminfo": MEMINFO})
        return Stats(read=read, gpu=self.smi, asleep=asleep, clock=self.clock, sleep=self.clock.sleep)

    def test_the_card_is_the_workstation_readers(self):
        card = self.stats().get()
        self.assertEqual(set(card), {"uptime_s", "cpu", "memory", "gpu", "disk"})
        self.assertEqual((card["uptime_s"], card["gpu"]), (86400, GPU))

    def test_one_reading_is_shared_until_its_old(self):
        stats = self.stats()
        first = stats.get()
        self.clock.now += workstation_stats.FRESH_S - 0.1
        self.assertIs(stats.get(), first)
        self.assertEqual(self.smi.call_count, 1)
        self.clock.now += 0.2
        stats.get()
        self.assertEqual(self.smi.call_count, 2)

    def test_callers_at_once_run_nvidia_smi_once(self):
        def slow():
            time.sleep(0.1)
            return dict(GPU)
        stats = self.stats(gpu=slow)
        threads = [threading.Thread(target=stats.get) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        self.assertEqual(self.smi.call_count, 1)

    def test_a_sleeping_gpu_is_not_woken(self):
        card = self.stats(asleep=lambda: True).get()
        self.assertEqual(self.smi.call_count, 0)
        self.assertTrue(card["gpu"]["asleep"])

    def test_the_cpu_is_of_now_not_since_the_last_time_anyone_asked(self):
        """After a while without callers a short sample is taken first, and that costs no nvidia-smi."""
        ticks = [(0, 0)]

        def stat():  # each read: 100 ticks on, 40 of them busy
            busy, idle = ticks[-1]
            ticks.append((busy + 40, idle + 60))
            return f"cpu  {busy} 0 0 {idle} 0 0 0 0 0 0\n"
        stats = self.stats(stat=stat)
        self.assertEqual(stats.get()["cpu"], {"percent": 40})
        self.assertEqual((len(ticks), self.smi.call_count), (3, 1))
        self.clock.now += workstation_stats.FRESH_S + 1  # asked again soon: since the last one
        self.assertEqual(stats.get()["cpu"], {"percent": 40})
        self.assertEqual((len(ticks), self.smi.call_count), (4, 2))
        ticks.append((0, 10 ** 9))  # hours idle, and nobody asked
        self.clock.now += 3 * 3600
        self.assertEqual(stats.get()["cpu"], {"percent": 40})
        self.assertEqual(self.smi.call_count, 3)

    def test_the_gpus_name_outlives_the_short_sample(self):
        asleep = [False]
        stats = self.stats(asleep=lambda: asleep[0])
        stats.get()
        asleep[0] = True
        self.clock.now += 3600
        self.assertEqual(stats.get()["gpu"]["name"], GPU["name"])


class AllowedTests(unittest.TestCase):
    def test_only_private_addresses(self):
        for ip in ("127.0.0.1", "192.168.0.20", "10.1.2.3", "172.16.0.9", "::ffff:192.168.0.20"):
            self.assertTrue(allowed(ip), ip)
        for ip in ("8.8.8.8", "100.103.1.2", "172.32.0.1", "::ffff:8.8.8.8", "2a02::1", "nonsense", ""):
            self.assertFalse(allowed(ip), ip)


class TokenTests(unittest.TestCase):
    def file(self, text, mode=0o600):
        path = Path(tempfile.mkdtemp()) / "stats-token"
        path.write_text(text)
        os.chmod(path, mode)
        self.addCleanup(lambda: (path.unlink(), path.parent.rmdir()))
        return path

    def test_read(self):
        self.assertEqual(read_token(self.file(TOKEN + "\n")), TOKEN)

    def test_it_doesnt_start_without_a_good_one(self):
        for path in (Path("/nonexistent/token"), self.file(""), self.file("short"), self.file("é" * 40),
                     self.file(TOKEN, 0o644)):
            with self.assertRaises(SystemExit) as caught:
                read_token(path)
            self.assertNotIn(TOKEN, str(caught.exception))


class ServerTests(unittest.TestCase):
    def serve(self, get=lambda: CARD, **kw):
        self.server = Server(("127.0.0.1", 0), get, TOKEN, **kw)
        self.port = self.server.server_address[1]
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        thread.start()

        def stop():
            self.server.shutdown()
            self.server.server_close()
            thread.join(5)
        self.addCleanup(stop)

    def ask(self, method="GET", path="/stats", token=TOKEN, timeout=5):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        self.addCleanup(conn.close)
        conn.request(method, path, headers={} if token is None else {"X-Stats-Token": token})
        resp = conn.getresponse()
        return resp.status, resp.read(), resp

    def test_the_card(self):
        self.serve()
        status, body, resp = self.ask()
        self.assertEqual((status, json.loads(body)), (200, CARD))
        self.assertEqual(resp.getheader("Cache-Control"), "no-store")
        self.assertNotIn("Python", resp.getheader("Server") or "")

    def test_no_token_no_reading(self):
        get = mock.Mock(return_value=CARD)
        self.serve(get)
        for token in (None, "", "wrong", TOKEN + "x", TOKEN[:-1], "\xe9" * 43):
            for path in ("/stats", "/", "/other"):
                self.assertEqual(self.ask(path=path, token=token)[0], 403)
        get.assert_not_called()

    def test_the_token_is_compared_in_constant_time(self):
        self.serve()
        with mock.patch("workstation_stats.hmac.compare_digest", return_value=False) as compare:
            self.assertEqual(self.ask()[0], 403)
        compare.assert_called_once_with(TOKEN.encode(), TOKEN.encode())

    def test_one_route_and_get_only(self):
        self.serve()
        for path in ("/", "/stats/", "/stats/../x", "/status"):
            self.assertEqual(self.ask(path=path)[0], 404, path)
        self.assertEqual(self.ask(path="/stats?x=1")[0], 200)
        for method in ("POST", "PUT", "DELETE", "HEAD", "OPTIONS"):
            self.assertIn(self.ask(method)[0], (403, 404, 405, 501), method)

    def test_a_reading_that_fails_says_no_more_than_that(self):
        def get():
            raise OSError("/home/someone/secret")
        self.serve(get)
        with mock.patch("builtins.print"):
            status, body, _ = self.ask()
        self.assertEqual(status, 503)
        self.assertNotIn(b"secret", body)

    def test_an_address_that_isnt_private_is_hung_up_on(self):
        self.serve()
        with mock.patch("workstation_stats.allowed", return_value=False):
            with self.assertRaises((OSError, http.client.HTTPException)):
                self.ask()

    def test_no_more_threads_than_the_limit_and_a_stalled_one_is_let_go(self):
        self.serve(limit=2, open_s=0.4)
        idle = [socket.create_connection(("127.0.0.1", self.port)) for _ in range(2)]
        self.addCleanup(lambda: [s.close() for s in idle])
        time.sleep(0.1)
        with self.assertRaises((OSError, http.client.HTTPException)):  # full: hung up on at once
            self.ask(timeout=0.3)
        time.sleep(0.6)
        for s in idle:  # neither ever sent a whole request
            s.settimeout(2)
            self.assertEqual(s.recv(10), b"")
        self.assertEqual(self.ask()[0], 200)

    def test_one_that_trickles_is_let_go_too(self):
        self.serve(limit=1, open_s=0.4)
        s = socket.create_connection(("127.0.0.1", self.port))
        self.addCleanup(s.close)
        end = time.monotonic() + 3
        with self.assertRaises(OSError):
            while time.monotonic() < end:
                s.sendall(b"G")
                time.sleep(0.05)
        self.assertEqual(self.ask()[0], 200)


class UnitTests(unittest.TestCase):
    """The systemd unit: the parts that keep it small, and none that need the system's manager."""
    unit = (Path(workstation_stats.__file__).parent / "systemd" / "appy-stats.service").read_text()

    def test_its_sandboxed(self):
        for line in ("NoNewPrivileges=yes", "ProtectSystem=strict", "ProtectHome=tmpfs", "PrivateTmp=yes",
                     "RestrictAddressFamilies=AF_INET", "TasksMax=", "MemoryMax=", "SystemCallFilter=@system-service"):
            self.assertIn("\n" + line, self.unit)

    def test_nothing_that_hides_what_it_reads(self):
        # /dev/nvidia*, /proc/stat and the LAN
        for name in ("PrivateDevices=", "ProcSubset=", "PrivateNetwork=", "User=", "DynamicUser="):
            self.assertNotIn("\n" + name, self.unit)


if __name__ == "__main__":
    unittest.main()
