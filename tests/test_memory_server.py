"""Tests for the memory service's HTTP layer (runs on the Mac's Python 3.9 too).

Don't import tests/fakes.py here: it uses `str | None` at runtime, which 3.9 rejects.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from appy_memory import server
from appy_memory.desk import Desk
from appy_memory.server import create_app
from appy_memory.threads import Threads
from appy_memory.vault import Vault

TOKEN = "t0k"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SID = "2026-11-26_153012"


class ServerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.app = create_app(Vault(self.root).open(), TOKEN)
        self.http = TestClient(self.app, headers=AUTH)

    def tearDown(self):
        self._tmp.cleanup()

    def remember(self, text: str, slug=None, http=None):
        return (http or self.http).post("/remember",
                                        json={"text": text, "slug": slug, "session": SID})

    def test_requires_token(self):
        for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": TOKEN}):
            anon = TestClient(self.app, headers=headers)
            self.assertEqual(anon.get("/context").status_code, 401)
            self.assertEqual(anon.post("/remember", json={"text": "x", "session": SID}).status_code,
                             401)
            self.assertEqual(anon.post(f"/logs/{SID}", content=b"{}\n").status_code, 401)
        self.assertEqual(self.http.get("/context").status_code, 200)

    def test_remember_then_read_and_context(self):
        r = self.remember("Tudor's printer is a Prusa MK4.", "lab-printer")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["line"], "- Tudor's printer is a Prusa MK4.")
        note = self.http.get("/note/lab-printer").json()
        self.assertEqual(note["slug"], "lab-printer")
        self.assertIn("- Tudor's printer is a Prusa MK4.", note["text"])
        self.assertIn("lab-printer | Lab printer", self.http.get("/context").json()["index"])
        self.assertEqual(self.http.get("/note/nope").status_code, 404)

    def test_errors_are_json(self):
        r = self.remember("fact", "Bad/Slug")
        self.assertEqual(r.status_code, 400)
        self.assertIn("error", r.json())
        self.remember("The printer is a Prusa.", "lab")
        self.remember("The printer sits by the window.", "lab")
        r = self.http.post("/forget", json={"slug": "lab", "text": "printer", "session": SID})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["lines"],
                         ["- The printer is a Prusa.", "- The printer sits by the window."])
        self.assertEqual(self.http.post("/remember", json={"slug": "x"}).status_code, 422)

    def test_upload_is_idempotent(self):
        body = b'{"type":"session_start"}\n'
        first = self.http.post(f"/logs/{SID}", content=body)
        self.assertEqual((first.status_code, first.json()), (200, {"stored": True}))
        self.assertEqual(self.http.post(f"/logs/{SID}", content=body).json(), {"stored": False})
        self.assertEqual(self.http.post(f"/logs/{SID}", content=body + b"{}\n").status_code, 409)

    def test_undo_endpoint(self):
        self.remember("Tudor lives in Sibiu.")
        r = self.http.post("/undo", json={})
        self.assertTrue(r.json()["undone"].startswith("memory: remember core:"))
        self.assertEqual(self.http.post("/undo", json={}).json(), {"undone": None, "commit": None})

    def test_undo_endpoint_with_expect(self):
        sha = self.remember("Tudor lives in Sibiu.").json()["commit"]
        self.remember("Tudor has a W124.")
        r = self.http.post("/undo", json={"expect": sha})
        self.assertEqual(r.status_code, 409)
        self.assertIn("newer", r.json()["error"])
        self.assertEqual(self.http.post("/undo").status_code, 200)  # no body: plain undo

    def test_writes_are_serialised(self):
        results = []

        def worker(i):
            # TestClient isn't thread-safe: one per thread, all over the same app
            results.append(self.remember(f"Fact {i}.", http=TestClient(self.app, headers=AUTH)))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([r.status_code for r in results], [200] * 8)
        core = (self.root / "memory" / "core.md").read_text()
        self.assertEqual(core.count("- Fact "), 8)
        count = subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=self.root,
                               capture_output=True, text=True).stdout.strip()
        self.assertEqual(count, "9")  # init + 8

    def test_activity_and_proposals_endpoints(self):
        self.assertEqual(self.app.state.last_activity, 0.0)
        self.assertEqual(self.http.post("/activity").json(), {"ok": True})
        self.assertGreater(self.app.state.last_activity, 0)
        self.assertEqual(self.http.get("/proposals").json(), {"items": []})
        self.app.state.vault.save_proposal("lab", "Lab", "# Lab\n> g\n- a\n", "added a", SID, 0)
        [item] = self.http.get("/proposals").json()["items"]
        self.assertEqual((item["slug"], item["summary"]), ("lab", "added a"))
        anon = TestClient(self.app)
        self.assertEqual(anon.post("/activity").status_code, 401)
        self.assertEqual(anon.get("/proposals").status_code, 401)

    def test_upload_kicks_worker(self):
        kicks = []
        self.app.state.worker = type("W", (), {"kick": lambda self: kicks.append(1)})()
        body = b'{"type":"session_start"}\n'
        self.http.post(f"/logs/{SID}", content=body)
        self.http.post(f"/logs/{SID}", content=body)  # same bytes again: nothing new
        self.assertEqual(kicks, [1])

    def test_main_refuses_without_token(self):
        env = {k: v for k, v in os.environ.items() if k != "MEMORY_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(server, "load_dotenv", lambda *a, **k: None), \
                mock.patch.object(server.uvicorn, "run") as run:
            with self.assertRaises(SystemExit):
                server.main()
        run.assert_not_called()


NOTE = "# Bench\n> Lab bench gear\n- The PSU is a Riden.\n"
NEW = "# Bench\n> Lab bench gear\n- The PSU is a Korad.\n"


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.vault = Vault(self.root).open()
        self.vault.remember("The PSU is a Riden.", "bench", SID)
        (self.root / "memory" / "bench.md").write_text(NOTE)
        self.vault.git.commit("memory: seed bench")
        self.refreshed = []
        worker = type("W", (), {"kick": lambda w: None,
                                "refresh": lambda w, slug: self.refreshed.append(slug)})()
        self.app = create_app(self.vault, TOKEN, worker=worker)
        self.http = TestClient(self.app, headers=AUTH)
        self.vault.save_proposal("bench", "Bench", NEW, "Replaced the PSU.", "2026-11-27_001310", 0)

    def tearDown(self):
        self._tmp.cleanup()

    def decide(self, decision, slug="bench", text=None):
        body = {"decision": decision}
        if text is not None:
            body["text"] = text
        return self.http.post(f"/proposals/{slug}", json=body)

    def git(self, *args) -> str:
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True).stdout

    def test_accept_commits_and_deletes(self):
        r = self.decide("accept")
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()["status"], r.json()["summary"]), ("accepted", "Replaced the PSU."))
        self.assertEqual((self.root / "memory" / "bench.md").read_text(), NEW)
        self.assertIsNone(self.vault.proposal("bench"))
        subject, body = self.git("log", "-1", "--format=%s%x1f%b").split("\x1f")
        self.assertEqual(subject, "memory: Replaced the PSU. [approved]")
        self.assertIn("sessions=2026-11-27_001310", body)
        self.assertIn("bench | Bench", (self.root / "memory" / "_index.md").read_text())

    def test_accept_new_note(self):
        self.vault.save_proposal("lumen", "Lumen", "# Lumen\n> BI app\n- Uses DuckDB.\n", "New note.", SID, 0)
        self.assertEqual(self.decide("accept", "lumen").json()["status"], "accepted")
        self.assertIn("DuckDB", (self.root / "memory" / "lumen.md").read_text())

    def test_accept_stale_base_queues_rewrite(self):
        self.vault.remember("The DMM is a Fluke 87V.", "bench", "live")
        before = (self.root / "memory" / "bench.md").read_text()
        r = self.decide("accept")
        self.assertEqual(r.json(), {"status": "stale"})
        self.assertEqual((self.root / "memory" / "bench.md").read_text(), before)
        self.assertTrue(self.vault.proposal("bench")["stale"])
        self.assertEqual(self.refreshed, ["bench"])

    def test_accept_stale_without_consolidator_is_refused(self):
        app = create_app(self.vault, TOKEN)  # BASE_URL unset: nobody can redo it
        self.vault.remember("The DMM is a Fluke 87V.", "bench", "live")
        r = TestClient(app, headers=AUTH).post("/proposals/bench", json={"decision": "accept"})
        self.assertEqual(r.status_code, 409)
        self.assertIn("changed", r.json()["error"])

    def test_deny_deletes(self):
        self.assertEqual(self.decide("deny").json(), {"status": "denied"})
        self.assertIsNone(self.vault.proposal("bench"))
        self.assertEqual((self.root / "memory" / "bench.md").read_text(), NOTE)

    def test_edit_commits_text(self):
        text = "# Bench\n> Lab bench gear\n- The PSU is a Korad KA3005P.\n"
        r = self.decide("edit", text=text)
        self.assertEqual(r.json()["status"], "edited")
        self.assertEqual((self.root / "memory" / "bench.md").read_text(), text)
        self.assertEqual(self.git("log", "-1", "--format=%s").strip(),
                         "memory: Replaced the PSU. [edited]")
        self.assertIsNone(self.vault.proposal("bench"))

    def test_edit_validates(self):
        for text, reason in (("- no title\n", "title"), ("# Renamed\n> g\n- x\n", "renamed"),
                             ("# Bench\n> g\nprose line\n", "bullet"),
                             ("# Bench\n> g\n" + "- fact that is long enough\n" * 200, "cap"),
                             ("", "empty")):
            with self.subTest(reason=reason):
                r = self.decide("edit", text=text)
                self.assertEqual(r.status_code, 400)
                self.assertIn("error", r.json())
        self.assertEqual((self.root / "memory" / "bench.md").read_text(), NOTE)
        self.assertIsNotNone(self.vault.proposal("bench"))

    def test_decision_on_missing_proposal_404(self):
        for decision in ("accept", "deny"):
            self.assertEqual(self.decide(decision, slug="nope").status_code, 404)
        self.assertEqual(self.decide("edit", slug="nope", text=NEW).status_code, 404)
        self.assertEqual(self.decide("maybe").status_code, 422)

    def test_proposals_include_before_and_stale(self):
        [item] = self.http.get("/proposals").json()["items"]
        self.assertEqual((item["before"], item["new_text"], item["stale"]), (NOTE, NEW, False))

    def test_edit_refused_when_note_changed_while_editing(self):
        self.vault.remember("The DMM is a Fluke 87V.", "bench", "live")
        r = self.http.post("/proposals/bench", json={"decision": "edit", "text": NEW, "before": NOTE})
        self.assertEqual(r.status_code, 409)
        self.assertIn("changed while you were editing", r.json()["error"])
        self.assertIn("Fluke", (self.root / "memory" / "bench.md").read_text())
        current = (self.root / "memory" / "bench.md").read_text()
        ok = self.http.post("/proposals/bench", json={"decision": "edit", "text": NEW, "before": current})
        self.assertEqual(ok.json()["status"], "edited")
        self.assertIn("Fluke", (self.root / "memory" / "bench.md").read_text())

    def test_proposal_on_a_moved_note_reads_as_stale_and_is_redone(self):
        self.vault.remember("The iron is a Pinecil.", "bench", "live")
        [item] = self.http.get("/proposals").json()["items"]
        self.assertTrue(item["stale"])  # its diff would show the Pinecil line as removed
        self.assertEqual(self.refreshed, ["bench"])

    def test_edit_on_a_moved_note_keeps_facts_added_since(self):
        self.vault.remember("The iron is a Pinecil.", "bench", "live")
        current = (self.root / "memory" / "bench.md").read_text()
        text = "# Bench\n> Lab bench gear\n- The PSU is a Korad KA3005P.\n"  # from the old new_text
        r = self.http.post("/proposals/bench", json={"decision": "edit", "text": text, "before": current})
        self.assertEqual(r.json()["status"], "edited")
        self.assertEqual((self.root / "memory" / "bench.md").read_text(),
                         text + "- The iron is a Pinecil.\n")
        self.assertEqual(r.json()["text"], text + "- The iron is a Pinecil.\n")  # for the pill

    def test_edit_on_a_moved_note_drops_facts_removed_since(self):
        self.vault.remember("The iron is a Pinecil.", "bench", "live")
        (self.root / "pending" / "bench.json").unlink()  # a proposal built on the Pinecil
        self.vault.save_proposal("bench", "Bench", NEW + "- The iron is a Pinecil.\n", "x", SID, 1)
        self.http.post("/undo", json={})  # the Pinecil remember is taken back
        current = (self.root / "memory" / "bench.md").read_text()
        r = self.http.post("/proposals/bench", json={
            "decision": "edit", "text": NEW + "- The iron is a Pinecil.\n", "before": current})
        self.assertEqual(r.json()["status"], "edited")
        self.assertEqual((self.root / "memory" / "bench.md").read_text(), NEW)

    def test_undo_of_approval_puts_the_proposal_back(self):
        self.decide("accept")
        self.http.post("/undo", json={})
        item = self.vault.proposal("bench")
        self.assertIsNotNone(item)
        self.assertEqual((item["new_text"], item["summary"]), (NEW, "Replaced the PSU."))
        self.assertEqual(item["sessions"], ["2026-11-27_001310"])
        self.assertEqual(item["base_hash"], self.vault.note_hash("bench"))
        self.assertEqual(self.decide("accept").json()["status"], "accepted")  # re-acceptable

    def test_undo_reverts_approved(self):
        self.decide("accept")
        r = self.http.post("/undo", json={})
        self.assertEqual(r.json()["undone"], "memory: Replaced the PSU. [approved]")
        self.assertEqual((self.root / "memory" / "bench.md").read_text(), NOTE)


    def test_settings_endpoints(self):
        self.assertEqual(self.http.get("/settings").json(), {"auto_approve": False})
        self.assertEqual(self.http.put("/settings", json={"auto_approve": "x"}).status_code, 422)
        r = self.http.put("/settings", json={"auto_approve": False})
        self.assertEqual(r.json(), {"auto_approve": False, "accepted": [], "stale": []})
        self.assertIsNotNone(self.vault.proposal("bench"))  # off -> nothing accepted

    def test_auto_approve_on_accepts_waiting_proposals(self):
        self.vault.save_proposal("lumen", "Lumen", "# Lumen\n> BI app\n- Uses DuckDB.\n", "New note.", SID, 0)
        r = self.http.put("/settings", json={"auto_approve": True})
        self.assertEqual(r.json(), {"auto_approve": True, "accepted": ["bench", "lumen"], "stale": []})
        self.assertEqual(self.vault.proposals(), [])
        self.assertEqual((self.root / "memory" / "bench.md").read_text(), NEW)
        subjects = self.git("log", "-2", "--format=%s").splitlines()
        self.assertTrue(all(s.endswith(" [auto]") for s in subjects), subjects)
        self.assertEqual(self.http.get("/settings").json(), {"auto_approve": True})

    def test_auto_approve_on_redoes_a_moved_note(self):
        self.vault.remember("The DMM is a Fluke 87V.", "bench", "live")
        before = (self.root / "memory" / "bench.md").read_text()
        r = self.http.put("/settings", json={"auto_approve": True})
        self.assertEqual(r.json(), {"auto_approve": True, "accepted": [], "stale": ["bench"]})
        self.assertEqual((self.root / "memory" / "bench.md").read_text(), before)
        self.assertTrue(self.vault.proposal("bench")["stale"])
        self.assertEqual(self.refreshed, ["bench"])

    def test_changes_endpoint(self):
        head = self.vault.git.head()
        self.assertEqual(self.http.get("/changes", params={"after": head}).json(),
                         {"head": head, "items": []})
        self.http.put("/settings", json={"auto_approve": True})
        r = self.http.get("/changes", params={"after": head}).json()
        self.assertEqual([(i["slug"], i["summary"]) for i in r["items"]],
                         [("bench", "Replaced the PSU.")])
        self.assertEqual(self.http.get("/changes").json()["items"], [])

    def test_changes_after_is_never_a_git_option(self):
        with tempfile.TemporaryDirectory() as out:
            r = self.http.get("/changes", params={"after": f"--output={out}/pwned"})
            self.assertEqual(r.json()["items"], [])
            self.assertEqual(os.listdir(out), [])

    def test_no_unauthenticated_api_docs(self):
        anon = TestClient(self.app)
        for path in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(anon.get(path).status_code, 404, path)

class ReleasesRouteTests(unittest.TestCase):
    """POST /desk/releases, and the settled lines GET /desk/threads serves."""

    NOTES = "## jv1.2.0\n- The wall screen has a drawing board now.\n"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        desk = Desk(root / "desk").open()
        self.threads = Threads(desk, None, root / "threads.json", idle_seconds=0,
                               last_activity=lambda: 0.0)
        self.app = create_app(Vault(root / "vault").open(), TOKEN, desk=desk, threads=self.threads)
        self.http = TestClient(self.app, headers=AUTH)

    def post(self, version, text):
        return self.http.post("/desk/releases", json={"version": version, "text": text})

    def test_requires_token(self):
        r = TestClient(self.app).post("/desk/releases", json={"version": "jv1.2.0", "text": self.NOTES})
        self.assertEqual(r.status_code, 401)

    def test_a_newer_version_is_stored_the_same_isnt(self):
        self.assertEqual(self.post("jv1.2.0", self.NOTES).json(), {"stored": True, "version": "jv1.2.0"})
        again = self.post("jv1.2.0", self.NOTES)
        self.assertEqual((again.status_code, again.json()), (200, {"stored": False, "version": "jv1.2.0"}))
        older = self.post("jv1.1.0", "## jv1.1.0\n- Old.\n")
        self.assertEqual(older.json(), {"stored": False, "version": "jv1.2.0"})

    def test_bad_input_is_a_400(self):
        for version, text in (("", self.NOTES), ("latest", self.NOTES), ("jv1.2.0", ""),
                              ("jv1.2.0", "   \n"), ("jv1.2.0", "no versions in here"),
                              ("jv1.1.0", self.NOTES), ("jv" + "1" * 5000, self.NOTES),
                              (12, self.NOTES), ("jv1.2.0", ["x"]), (None, None)):
            r = self.post(version, text)
            self.assertEqual(r.status_code, 400, (version, text))
            self.assertIn("error", r.json())
        self.assertEqual(self.http.post("/desk/releases", json={}).status_code, 400)

    def test_too_much_text_is_refused(self):
        self.assertEqual(self.post("jv1.2.0", self.NOTES + "x" * server.RELEASES_MAX).status_code, 413)

    def test_without_the_pass(self):
        self.app.state.threads = None
        self.assertEqual(self.post("jv1.2.0", self.NOTES).status_code, 404)
        self.assertEqual(self.http.get("/desk/threads").json(), {"threads": [], "settled": []})

    def test_settled_lines_come_with_the_threads(self):
        line = {"project": "rover", "source": "note", "line": "a", "evidence": "b",
                "evidence_source": "journal"}
        with mock.patch.object(self.threads, "settled", return_value=[line]):
            self.assertEqual(self.http.get("/desk/threads").json(), {"threads": [], "settled": [line]})


class DeskRouteTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.desk = Desk(root / "desk").open()
        self.app = create_app(Vault(root / "vault").open(), TOKEN, desk=self.desk)
        self.http = TestClient(self.app, headers=AUTH)

    def tearDown(self):
        self._tmp.cleanup()

    def add(self, **over):
        body = {"kind": "task", "text": "buy solder", "project": "dummy", "session": SID}
        body.update(over)
        return self.http.post("/desk/add", json=body)

    def test_requires_token(self):
        anon = TestClient(self.app)
        self.assertEqual(anon.post("/desk/add", json={"kind": "task", "text": "x"}).status_code, 401)
        self.assertEqual(anon.get("/desk/agenda").status_code, 401)
        self.assertEqual(anon.post("/desk/undo", json={}).status_code, 401)

    def test_a_note_body_reaches_the_desk(self):
        r = self.add(kind="note", text="Whiteboard, 3 Dec: x", body="line one\nline two")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["body_lines"], 2)

    def test_rename(self):
        self.add(project="dummy-v1")
        r = self.http.post("/desk/rename", json={"project": "dummy-v1", "to": "Dummy", "session": SID})
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()["project"], r.json()["was"]), ("dummy", "dummy-v1"))
        self.add(project="fifi")
        taken = self.http.post("/desk/rename", json={"project": "fifi", "to": "Dummy"})
        self.assertEqual(taken.status_code, 409)
        self.assertIn("error", taken.json())

    def test_delete_project_and_remove_spec(self):
        self.add(kind="spec", text="Power: 6 V\nFrame: aluminium")
        r = self.http.post("/desk/remove_spec", json={"project": "dummy", "line": "power", "session": SID})
        self.assertEqual((r.status_code, r.json()["removed"]), (200, ["Power: 6 V"]))
        missing = self.http.post("/desk/remove_spec", json={"project": "dummy", "line": "power"})
        self.assertEqual(missing.status_code, 404)
        self.assertIn("error", missing.json())
        r = self.http.post("/desk/delete_project", json={"project": "dummy", "session": SID})
        self.assertEqual((r.status_code, r.json()["project"]), (200, "dummy"))
        self.assertEqual(self.http.get("/desk/projects").json()["projects"], [])
        again = self.http.post("/desk/delete_project", json={"project": "dummy"})
        self.assertEqual(again.status_code, 404)

    def test_add_then_agenda_and_projects(self):
        r = self.add()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["project"], "dummy")
        items = self.http.get("/desk/agenda", params={"project": "dummy"}).json()["items"]
        self.assertEqual([i["text"] for i in items], ["buy solder"])
        projects = self.http.get("/desk/projects").json()["projects"]
        self.assertIn("dummy", [p["slug"] for p in projects])
        self.assertEqual(self.http.get("/desk/search", params={"q": "solder"}).status_code, 200)
        self.assertEqual(self.http.get("/desk/read", params={"project": "dummy", "part": "tasks"})
                         .status_code, 200)
        self.assertEqual(self.http.get("/desk/view", params={"project": "dummy"}).status_code, 200)

    def test_bad_date_is_400_with_message(self):
        r = self.add(due="tomorrow")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"], "due/remind must be YYYY-MM-DD or YYYY-MM-DD HH:MM")

    def test_unknown_id_is_404(self):
        r = self.http.post("/desk/item/t-zzzz", json={"action": "done"})
        self.assertEqual(r.status_code, 404)

    def test_item_done_and_commit_names_session(self):
        item_id = self.add().json()["id"]
        r = self.http.post(f"/desk/item/{item_id}", json={"action": "done", "session": SID})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["item"]["id"], item_id)
        self.assertIn(f"session={SID}", self.desk.git._git("log", "-1", "--format=%b"))
        r = self.http.post(f"/desk/item/{item_id}",
                           json={"action": "change", "prio": "high", "session": SID})
        self.assertEqual(r.json()["item"]["prio"], "high")

    def test_undo_names_session_and_stale_expect_is_409(self):
        first = self.add().json()["commit"]
        self.add(text="second")
        self.assertEqual(self.http.post("/desk/undo", json={"expect": first}).status_code, 409)
        r = self.http.post("/desk/undo", json={"session": SID})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["undone"], "desk: task dummy: second")
        self.assertIn(f"session={SID}", self.desk.git._git("log", "-1", "--format=%b"))
        self.assertEqual(self.http.post("/desk/undo").status_code, 200)

    def test_successive_undos_walk_back(self):
        self.add(text="first")
        self.add(text="second")
        undone = []
        for _ in range(2):
            r = self.http.post("/desk/undo", json={"session": SID})
            self.assertEqual(r.status_code, 200)
            undone.append(r.json()["undone"])
        self.assertEqual(undone, ["desk: task dummy: second", "desk: task dummy: first"])
        self.assertEqual(self.http.get("/desk/agenda").json()["items"], [])
        # the session-bearing reverts aren't themselves undoable desk commits
        r = self.http.post("/desk/undo", json={})
        self.assertNotIn("desk: task dummy", r.json()["undone"] or "")

    def test_no_desk_is_404(self):
        http = TestClient(create_app(Vault(Path(self._tmp.name) / "v2").open(), TOKEN),
                          headers=AUTH)
        r = http.get("/desk/agenda")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["error"], "the desk isn't set up")
        self.assertEqual(http.post("/desk/add", json={"kind": "task", "text": "x"}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
