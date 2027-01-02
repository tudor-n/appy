"""Fifi's address (robots/fifi_link.py): a .local name of a robot that's off takes 5 s to fail."""
import threading
import time
import unittest

from robots.fifi import Fifi
from robots.fifi_link import FifiLink
from tests.fake_fifi import FakeFifi
from tests.test_robots_link import free_port


class AddressTests(unittest.TestCase):
    def setUp(self):
        self.robot = FakeFifi()
        self.addCleanup(self.robot.close)
        self.port = self.robot.server.server_port
        self.asked = []

    def link(self, resolve=None, port=None, lookup_s=2.0):
        def found(host):
            self.asked.append(host)
            return "127.0.0.1"
        return FifiLink("fifi", f"http://fifi.local:{port or self.port}", resolve=resolve or found, lookup_s=lookup_s)

    def test_looked_up_once(self):
        link = self.link()
        self.assertEqual(link.state()["battery_pct"], 82)
        self.assertEqual(link.load(["Cola"], [])["ok"], True)
        self.assertEqual(self.asked, ["fifi.local"])

    def test_looked_up_again_after_no_answer(self):  # she may be back with another address
        link = self.link(port=free_port())
        link.state()
        link.state()
        self.assertEqual(len(self.asked), 2)

    def test_a_slow_lookup_doesnt_hold_him_up_and_sends_nothing_later(self):
        go = threading.Event()
        self.addCleanup(go.set)
        link = self.link(resolve=lambda host: go.wait(5) and "127.0.0.1", lookup_s=0.1)
        began = time.monotonic()
        answer = Fifi(link).load(["Cola"], [])
        self.assertLess(time.monotonic() - began, 1)
        self.assertEqual(answer["error"], "fifi isn't answering")
        go.set()
        time.sleep(0.2)
        self.assertEqual(self.robot.requests, [])
        self.assertIn("arm", link.state())  # found meanwhile

    def test_one_lookup_at_a_time(self):
        go, asked = threading.Event(), []
        self.addCleanup(go.set)
        link = self.link(resolve=lambda host: asked.append(host) or go.wait(5) and "127.0.0.1", lookup_s=0.05)
        for _ in range(3):
            link.state()
        self.assertEqual(len(asked), 1)

    def test_no_such_name(self):
        def nobody(host):
            raise OSError("name not known")
        self.assertEqual(self.link(resolve=nobody).state()["error"], "fifi isn't answering")

    def test_an_ip_address_is_used_as_it_is(self):
        def never(host):
            raise AssertionError("looked up")
        link = FifiLink("fifi", self.robot.url, resolve=never)
        self.assertEqual(link.state()["battery_pct"], 82)

    def test_from_env(self):
        self.assertIsInstance(Fifi.from_env({"FIFI_URL": "http://fifi.local"}).link, FifiLink)


if __name__ == "__main__":
    unittest.main()
