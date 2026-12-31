"""KWin scripting and Appy's activity D-Bus service (kwin.py). Never touches the real bus."""
import json
import shutil
import subprocess
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from jeepney import DBusAddress, MessageType, new_method_call, new_method_return
from jeepney.low_level import HeaderFields

import kwin
from tests.fakes import capture_stdout


def event_call(member="Event", body=("{}",), signature="s"):
    msg = new_method_call(DBusAddress(kwin.PATH, bus_name=kwin.SERVICE, interface=kwin.SERVICE),
                          member, signature, body)
    msg.header.serial = 7
    msg.header.fields[HeaderFields.sender] = ":1.42"
    return msg


class FakeConn:
    def __init__(self, replies=None):
        self.sent, self.calls = [], []
        self.replies = replies or {}

    def send(self, msg):
        self.sent.append(msg)

    def send_and_get_reply(self, msg, timeout=None):
        msg.serialise(serial=1)
        self.calls.append(msg)
        member = msg.header.fields[HeaderFields.member]
        reply = new_method_return(msg, *self.replies.get(member, ("", ())))
        return reply

    def close(self):
        pass


def member(msg):
    return msg.header.fields[HeaderFields.member]


class ServiceTests(unittest.TestCase):
    def setUp(self):
        capture_stdout(self)
        self.got = []
        self.conn = FakeConn()
        self.service = kwin.ActivityService(self.got.append, connect=lambda: self.conn)

    def test_an_event_reaches_the_handler_and_is_answered(self):
        self.service._handle(self.conn, event_call(body=(json.dumps({"kind": "activated"}),)))
        self.assertEqual(self.got, [{"kind": "activated"}])
        self.assertEqual(len(self.conn.sent), 1)
        self.assertEqual(self.conn.sent[0].header.message_type, MessageType.method_return)

    def test_bad_json_is_answered_and_dropped(self):
        self.service._handle(self.conn, event_call(body=("{nope",)))
        self.service._handle(self.conn, event_call(body=("[1]",)))
        self.assertEqual(self.got, [])
        self.assertEqual(len(self.conn.sent), 2)

    def test_another_member_gets_an_error(self):
        self.service._handle(self.conn, event_call(member="Explode"))
        self.assertEqual(self.got, [])
        self.assertEqual(self.conn.sent[0].header.message_type, MessageType.error)

    def test_a_handler_failing_still_answers(self):
        def boom(event):
            raise ValueError("x")
        service = kwin.ActivityService(boom, connect=lambda: self.conn)
        service._handle(self.conn, event_call(body=('{"kind": "hello"}',)))
        self.assertEqual(len(self.conn.sent), 1)

    def test_a_taken_name_is_false(self):
        conn = FakeConn(replies={"RequestName": ("u", (3,))})  # EXISTS
        service = kwin.ActivityService(self.got.append, connect=lambda: conn)
        self.assertFalse(service.start())

    def test_a_lost_connection_is_made_again(self):
        # one error ended the thread, and he went on being told about the window from before it
        class Bus(FakeConn):
            def __init__(self, *script):
                super().__init__(replies={"RequestName": ("u", (1,))})
                self.script = list(script)

            def receive(self, timeout=None):
                step = self.script.pop(0) if self.script else TimeoutError()
                if isinstance(step, Exception):
                    if isinstance(step, TimeoutError):
                        time.sleep(0.01)
                    raise step
                return step

        got = threading.Event()
        buses = [Bus(ConnectionResetError("gone")), OSError("no bus yet"), Bus(event_call(body=('{"kind": "hello"}',)))]

        def connect():
            bus = buses.pop(0)
            if isinstance(bus, Exception):
                raise bus
            return bus
        service = kwin.ActivityService(lambda event: got.set(), connect=connect)
        with mock.patch.object(kwin, "RECONNECT_S", 0.01):
            self.assertTrue(service.start())
            self.assertTrue(got.wait(3))
            service.stop()

    def test_no_bus_is_false(self):
        def broken():
            raise OSError("no bus")
        self.assertFalse(kwin.ActivityService(self.got.append, connect=broken).start())


class ScriptsTests(unittest.TestCase):
    def test_load_unloads_a_leftover_first(self):
        conn = FakeConn(replies={"isScriptLoaded": ("b", (True,)), "loadScript": ("i", (4,)),
                                 "unloadScript": ("b", (True,))})
        scripts = kwin.KWinScripts(connect=lambda: conn)
        self.assertEqual(scripts.load(Path("/x/activity.js"), "appy-activity"), 4)
        self.assertEqual([member(m) for m in conn.calls], ["isScriptLoaded", "unloadScript", "loadScript"])
        self.assertEqual(conn.calls[-1].body, ("/x/activity.js", "appy-activity"))

    def test_run_targets_the_script_object(self):
        conn = FakeConn()
        kwin.KWinScripts(connect=lambda: conn).run(3)
        msg = conn.calls[0]
        self.assertEqual(msg.header.fields[HeaderFields.path], "/Scripting/Script3")
        self.assertEqual(msg.header.fields[HeaderFields.interface], "org.kde.kwin.Script")
        self.assertEqual(member(msg), "run")

    def test_run_once_loads_runs_and_unloads(self):
        conn = FakeConn(replies={"isScriptLoaded": ("b", (False,)), "loadScript": ("i", (2,)),
                                 "unloadScript": ("b", (True,))})
        kwin.KWinScripts(connect=lambda: conn).run_once("print(1);", "appy-close", wait_s=0)
        self.assertEqual([member(m) for m in conn.calls],
                         ["isScriptLoaded", "loadScript", "run", "unloadScript"])
        self.assertFalse(Path(conn.calls[1].body[0]).exists())  # the temp file is gone


class ScriptTextTests(unittest.TestCase):
    def test_placeholders_are_json(self):
        text = kwin.script_text("close", IDS=["{a-b}"])
        self.assertIn('["{a-b}"]', text)
        self.assertNotIn("__IDS__", text)
        self.assertIn(kwin.SERVICE, kwin.script_text("activity"))

    def test_the_watcher_tells_the_bare_desktop_apart(self):
        # activity.py clears the current app on it, and not on a panel
        self.assertIn("desktop: !!w.desktopWindow", kwin.script_text("activity"))

    @unittest.skipUnless(shutil.which("node"), "node isn't installed")
    def test_scripts_parse(self):
        for path in sorted(kwin.SCRIPTS.glob("*.js")):
            values = {"IDS": ["x"], "ID": "x"}
            text = kwin.script_text(path.stem, **values)
            run = subprocess.run(["node", "--check", "--input-type=commonjs", "-"], input=text,
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, f"{path.name}: {run.stderr}")


if __name__ == "__main__":
    unittest.main()
