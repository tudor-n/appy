import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from appy_memory.desk import Desk
from appy_memory.server import create_app
from appy_memory.vault import Vault
from tests.fakes import capture_stdout
from desk_client import DESK_RULES, UNREACHABLE, DeskClient, is_outage, projects_block
from memory_client import MemoryClient

SID = "2026-12-03_101500"


class DeskClientTests(unittest.TestCase):
    def setUp(self):
        capture_stdout(self)  # the service logs each call
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        app = create_app(Vault(tmp / "vault").open(), "t", desk=Desk(tmp / "desk").open())
        self.http = TestClient(app, headers={"Authorization": "Bearer t"})
        self.desk = DeskClient(self.http, SID)

    def down(self) -> DeskClient:
        return DeskClient(httpx.Client(base_url="http://127.0.0.1:9", timeout=0.5), SID)

    def test_add_round_trip(self):
        out = json.loads(self.desk.add(kind="task", text="buy servo", project="arm",
                                       said="add a task to buy a servo"))
        self.assertNotIn("error", out)
        agenda = self.desk.agenda("arm")
        self.assertIn("buy servo", json.dumps(agenda))
        self.assertIn("arm", [p["slug"] for p in self.desk.projects()])

    def test_add_sends_said_and_session(self):
        seen = {}

        def handler(request):
            seen.update(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})

        c = DeskClient(httpx.Client(base_url="http://x", transport=httpx.MockTransport(handler)), SID)
        c.add(kind="task", text="t", said="hello")
        self.assertEqual(seen["said"], "hello")
        self.assertEqual(seen["session"], SID)

    def test_item_and_undo_send_session(self):
        seen = []

        def handler(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})

        c = DeskClient(httpx.Client(base_url="http://x", transport=httpx.MockTransport(handler)), SID)
        c.item("t-0001", "done")
        c.undo("abc")
        self.assertEqual([b["session"] for b in seen], [SID, SID])
        self.assertEqual(seen[0]["action"], "done")
        self.assertEqual(seen[1]["expect"], "abc")

    def test_item_and_undo_against_service(self):
        added = json.loads(self.desk.add(kind="task", text="x", project="arm"))
        item_id = added.get("id") or added["item"]["id"]
        res = self.desk.item(item_id, "done")
        self.assertNotIn("error", res)
        self.assertIsInstance(self.desk.undo(), dict)

    def test_delete_project_and_remove_spec(self):
        self.desk.add(kind="spec", text="Power: 6 V", project="dummy")
        self.assertEqual(self.desk.remove_spec("dummy", "Power")["removed"], ["Power: 6 V"])
        self.assertEqual(self.desk.remove_spec("dummy", "Power")["status"], 404)
        self.assertEqual(self.desk.delete_project("dummy")["project"], "dummy")
        self.assertIsNone(self.down().delete_project("dummy"))
        self.assertIsNone(self.down().remove_spec("dummy", "x"))

    def test_error_answers(self):
        res = self.desk.item("t-nope", "done")
        self.assertIn("error", res)
        self.assertIn("error", json.loads(self.desk.add(kind="task", text="x", due="soon")))
        self.assertIn("error", self.desk.view("bad slug!", "spec"))

    def test_search_and_read_are_json_strings(self):
        self.desk.add(kind="note", text="gripper torque 3 Nm", project="arm")
        self.assertIsInstance(json.loads(self.desk.search("torque")), (dict, list))
        self.assertIsInstance(json.loads(self.desk.read("arm", "notes")), (dict, list))

    def test_unreachable(self):
        out = capture_stdout(self)
        d = self.down()
        self.assertEqual(d.add(kind="task", text="x"), UNREACHABLE)
        self.assertEqual(d.search("x"), UNREACHABLE)
        self.assertEqual(d.read("arm", "spec"), UNREACHABLE)
        self.assertIsNone(d.agenda())
        self.assertIsNone(d.projects())
        self.assertIsNone(d.view("arm", "spec"))
        self.assertIsNone(d.item("t-1", "done"))
        self.assertIsNone(d.undo())
        self.assertIn("[desk] POST '/desk/add' failed", out.getvalue())

    def test_non_json_body_is_unreachable(self):
        capture_stdout(self)
        c = DeskClient(httpx.Client(base_url="http://x", transport=httpx.MockTransport(
            lambda r: httpx.Response(200, text="<html>proxy</html>"))), SID)
        self.assertEqual(c.add(kind="task", text="x"), UNREACHABLE)
        self.assertIsNone(c.agenda())

    def test_local_bug_is_not_unreachable(self):
        out = capture_stdout(self)
        res = json.loads(self.desk.add(kind="task", text="x", due=object()))
        self.assertTrue(res["error"].startswith("desk call failed: TypeError"))
        item = self.desk.item("t-1", "done", due=object())
        self.assertTrue(item["error"].startswith("desk call failed: TypeError"))
        self.assertIn("[desk]", out.getvalue())

    def test_projects_error_is_empty_list(self):
        c = DeskClient(httpx.Client(base_url="http://x", transport=httpx.MockTransport(
            lambda r: httpx.Response(404, json={"error": "the desk isn't set up"}))), SID)
        self.assertEqual(c.projects(), [])
        self.assertEqual(c.agenda(), {"error": "the desk isn't set up", "status": 404})

    def mock(self, status: int, body) -> DeskClient:
        return DeskClient(httpx.Client(base_url="http://x", transport=httpx.MockTransport(
            lambda r: httpx.Response(status, json=body))), SID)

    def test_an_error_status_without_an_error_is_an_error(self):
        # e.g. a route the Mac doesn't have yet: it must never read as success
        c = self.mock(404, {"detail": "Not Found"})
        self.assertEqual(json.loads(c.add(kind="task", text="x")), {"error": "Not Found"})
        self.assertEqual(c.item("t-1", "done"), {"error": "Not Found"})
        self.assertEqual(c.undo(), {"error": "Not Found"})
        self.assertEqual(self.mock(405, {})._data("GET", "/desk/x"), {"error": "Method Not Allowed"})
        detail = self.mock(422, {"detail": [{"msg": "field required"}]}).item("t-1", "done")
        self.assertIn("field required", detail["error"])

    def test_outages_are_told_apart_from_bad_input(self):
        capture_stdout(self)
        self.assertTrue(is_outage(json.loads(UNREACHABLE)))
        self.assertTrue(is_outage(json.loads(self.mock(500, {"detail": "boom"}).add(kind="task", text="x"))))
        server = json.loads(self.mock(500, {"error": "saving to the desk failed"}).add(kind="task", text="x"))
        self.assertEqual(server["error"], "saving to the desk failed")
        self.assertTrue(is_outage(server))
        self.assertTrue(is_outage(json.loads(self.desk.add(kind="task", text="x", due=object()))))
        self.assertFalse(is_outage(json.loads(self.desk.add(kind="task", text="x", due="soon"))))
        self.assertFalse(is_outage(self.mock(404, {"detail": "Not Found"}).item("t-1", "done")))
        self.assertFalse(is_outage({"ok": True}))

    def test_from_memory(self):
        self.assertIsNone(DeskClient.from_memory(None))
        m = MemoryClient(self.http, SID)
        d = DeskClient.from_memory(m)
        self.assertIs(d.http, m.http)
        self.assertEqual(d.session_id, SID)

    def test_projects_block(self):
        empty = projects_block([])
        self.assertTrue(empty.startswith("[Projects]\n(none yet)"))
        self.assertTrue(empty.endswith(DESK_RULES))
        full = projects_block([{"slug": "arm", "title": "Robot arm"}])
        self.assertIn("arm | Robot arm", full)
        self.assertTrue(full.endswith(DESK_RULES))

    def test_projects_block_with_news(self):
        ps = [{"slug": "arm", "title": "Robot arm"}, {"slug": "cart", "title": "Cart"}]
        full = projects_block(ps, {"arm": ["22 Dec: Pump replaced.", "20 Dec: Hose cut."]})
        self.assertIn("arm | Robot arm\n  latest: 22 Dec: Pump replaced.\n"
                      "  latest: 20 Dec: Hose cut.\ncart | Cart\n\n", full)
        self.assertTrue(full.endswith(DESK_RULES))
        plain = "[Projects]\narm | Robot arm\ncart | Cart\n\n" + DESK_RULES
        for news in (None, {}, {"gone": ["22 Dec: x"]}):
            self.assertEqual(projects_block(ps, news), plain)
        self.assertEqual(projects_block(ps), plain)


if __name__ == "__main__":
    unittest.main()


class ThreadsClientTests(unittest.TestCase):
    """GET /desk/threads and POST /desk/threads/{id} (4.4 PR 4), through the client."""

    def setUp(self):
        capture_stdout(self)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        from appy_memory.threads import Threads
        desk = Desk(tmp / "desk").open()
        desk.add("task", "Look into Dummy's glare", project="dummy")
        self.threads = Threads(desk, None, tmp / "threads.json", idle_seconds=0,
                               last_activity=lambda: 0.0)
        self.threads.run_once()
        app = create_app(Vault(tmp / "vault").open(), "t", desk=desk, threads=self.threads)
        self.desk = DeskClient(TestClient(app, headers={"Authorization": "Bearer t"}), SID)

    def test_list_and_mark(self):
        listed = self.desk.threads()
        self.assertEqual([t["line"] for t in listed], ["Look into Dummy's glare"])
        tid = listed[0]["id"]
        self.assertIsNotNone(self.desk.thread(tid, "asked")["asked_at"])
        self.desk.thread(tid, "dismiss")
        self.assertEqual(self.desk.threads(), [])

    def test_unknown_id_is_an_error_not_a_crash(self):
        self.assertIn("error", self.desk.thread("nope", "asked"))

    def test_no_pass_is_an_empty_list(self):
        tmp = Path(self._tmp.name)
        app = create_app(Vault(tmp / "vault2").open(), "t", desk=Desk(tmp / "desk2").open())
        c = DeskClient(TestClient(app, headers={"Authorization": "Bearer t"}), SID)
        self.assertEqual(c.threads(), [])

    def test_mac_down_is_none(self):
        down = DeskClient(httpx.Client(base_url="http://127.0.0.1:9", timeout=0.5), SID)
        self.assertIsNone(down.threads())

    def test_settled_and_releases_through_the_service(self):
        self.assertEqual(self.desk.settled(), [])
        notes = "## jv1.2.0\n- The wall screen has a drawing board now.\n"
        self.assertEqual(self.desk.send_releases("jv1.2.0", notes), {"stored": True, "version": "jv1.2.0"})
        self.assertEqual(self.desk.send_releases("jv1.2.0", notes), {"stored": False, "version": "jv1.2.0"})

    def test_settled_and_releases_with_the_mac_down(self):
        down = DeskClient(httpx.Client(base_url="http://127.0.0.1:9", timeout=0.5), SID)
        self.assertIsNone(down.settled())
        self.assertIsNone(down.send_releases("jv1.2.0", "## jv1.2.0\n- x\n"))


class OneGetTests(unittest.TestCase):
    """threads() and settled() are two halves of one answer: asked together, one GET."""

    def setUp(self):
        capture_stdout(self)
        self.gets = 0
        self.answer = lambda: httpx.Response(200, json={"threads": [{"id": str(self.gets)}],
                                                        "settled": [{"line": str(self.gets)}]})

        def handle(request):
            self.gets += request.method == "GET"
            return self.answer()
        self.desk = DeskClient(httpx.Client(base_url="http://mac.test",
                                            transport=httpx.MockTransport(handle)), SID)

    def test_a_pair_is_one_request_in_either_order(self):
        self.assertEqual((self.desk.settled(), self.desk.threads()), ([{"line": "1"}], [{"id": "1"}]))
        self.assertEqual((self.desk.threads(), self.desk.settled()), ([{"id": "2"}], [{"line": "2"}]))
        self.assertEqual(self.gets, 2)

    def test_the_same_half_again_is_asked_again(self):
        self.desk.threads()
        self.assertEqual(self.desk.threads(), [{"id": "2"}])
        self.assertEqual(self.desk.settled(), [{"line": "2"}])

    def test_an_old_half_or_one_from_before_a_change_isnt_used(self):
        now = time.monotonic()      # the real clock goes on below, and it's small just after the computer started
        with mock.patch("desk_client.time.monotonic", side_effect=[now - 200, now - 100, now - 100]):
            self.desk.settled()
            self.assertEqual(self.desk.threads(), [{"id": "2"}])
        self.desk.settled()
        self.desk.thread("x", "dismiss")
        self.assertEqual(self.desk.threads(), [{"id": "4"}])

    def test_the_mac_away_is_waited_for_once(self):
        def down():
            raise httpx.ConnectError("down")
        self.answer = down
        self.assertEqual((self.desk.settled(), self.desk.threads()), (None, None))
        self.assertEqual(self.gets, 1)

    def test_an_older_service(self):
        self.answer = lambda: httpx.Response(200, json={"threads": []})
        self.assertEqual(self.desk.settled(), [])
        self.answer = lambda: httpx.Response(404, json={"detail": "Not Found"})
        self.assertEqual(self.desk.settled(), [])
        self.assertIsNone(self.desk.send_releases("jv1.2.0", "## jv1.2.0\n- x\n"))
