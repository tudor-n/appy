"""Tablet notes, measurement requests (tablet/notes.py) and pairing (tablet/pairing.py)."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tablet.notes import Notes, Requests, answer_text, project_of
from tablet.pairing import CODE_TRIES, CODE_TTL_S, Pairing, PairingError


class Temp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()


class NotesTests(Temp):
    def test_add_and_list_newest_first(self):
        notes = Notes(self.dir / "tablet-notes.jsonl")
        a, new = notes.add("first")
        self.assertTrue(new)
        b, _ = notes.add("second\nline")
        self.assertEqual([n["text"] for n in notes.recent()], ["second\nline", "first"])
        self.assertEqual(notes.last()["id"], b["id"])
        self.assertIn("T", a["at"])

    def test_a_resend_is_saved_once(self):
        notes = Notes(self.dir / "n.jsonl")
        a, new_a = notes.add("x", client_id="abcdefgh1")
        b, new_b = notes.add("x", client_id="abcdefgh1")
        self.assertTrue(new_a)
        self.assertFalse(new_b)
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(len(notes.recent()), 1)
        again, new = Notes(self.dir / "n.jsonl").add("x", client_id="abcdefgh1")
        self.assertFalse(new)

    def test_delete_survives_a_reload(self):
        path = self.dir / "n.jsonl"
        notes = Notes(path)
        a, _ = notes.add("keep")
        b, _ = notes.add("drop")
        self.assertTrue(notes.delete(b["id"]))
        self.assertFalse(notes.delete("nope"))
        self.assertEqual([n["id"] for n in Notes(path).recent()], [a["id"]])
        self.assertEqual(Notes(path).last()["id"], a["id"])
        lines = [json.loads(x) for x in path.read_text().splitlines()]
        self.assertEqual(lines[-1], {"id": b["id"], "deleted": True})

    def test_blank_or_huge_is_refused(self):
        notes = Notes(self.dir / "n.jsonl")
        with self.assertRaises(ValueError):
            notes.add("   ")
        with self.assertRaises(ValueError):
            notes.add("x" * 20001)

    def test_a_broken_line_is_skipped(self):
        path = self.dir / "n.jsonl"
        path.write_text('{"id": "n-1", "at": "2026-12-12T10:00:00", "text": "ok"}\n{broken\n')
        self.assertEqual([n["text"] for n in Notes(path).recent()], ["ok"])

    def test_answer_to(self):
        notes = Notes(self.dir / "n.jsonl")
        n, _ = notes.add("Measurements: x", answer_to="arm")
        self.assertEqual(notes.recent()[0]["answer_to"], "arm")
        self.assertEqual(n["answer_to"], "arm")


class AnswerTextTests(unittest.TestCase):
    def test_answered_and_skipped(self):
        req = {"title": "Arm geometry", "project": "dummy", "items": ["ArUco 3 to base", "Link 2", "Grip"]}
        self.assertEqual(answer_text(req, {0: "412 mm", 2: "30 mm"}),
                         "Measurements: Arm geometry (dummy)\n- ArUco 3 to base: 412 mm\n"
                         "- Grip: 30 mm\n(not answered: Link 2)")

    def test_no_project_all_answered(self):
        req = {"title": "T", "project": None, "items": ["a"]}
        self.assertEqual(answer_text(req, {0: "1"}), "Measurements: T\n- a: 1")


class ProjectTests(Temp):
    def test_a_plain_repo(self):
        repo = self.dir / "RobotArmControl"
        (repo / ".git").mkdir(parents=True)
        (repo / "src").mkdir()
        self.assertEqual(project_of(str(repo / "src")), "RobotArmControl")

    def test_a_worktree_names_its_main_repo(self):
        main = self.dir / "appy"
        (main / ".git" / "worktrees" / "appy-44").mkdir(parents=True)
        wt = self.dir / "appy-44"
        wt.mkdir()
        (wt / ".git").write_text(f"gitdir: {main}/.git/worktrees/appy-44\n")
        self.assertEqual(project_of(str(wt)), "appy")

    def test_no_repo(self):
        plain = self.dir / "plain"
        plain.mkdir()
        self.assertEqual(project_of(str(plain)), "plain")
        self.assertIsNone(project_of(None))
        self.assertIsNone(project_of(""))


class RequestsTests(Temp):
    def test_add_answer_and_reload(self):
        path = self.dir / "r.json"
        reqs = Requests(path)
        req = reqs.add("Arm geometry", ["a", "b"], cwd=None)
        self.assertEqual(req["status"], "open")
        self.assertEqual([r["id"] for r in reqs.open()], [req["id"]])
        done = reqs.answer(req["id"], {0: "1 mm"}, "n-1")
        self.assertEqual(done["status"], "answered")
        self.assertEqual(done["answer"], "Measurements: Arm geometry\n- a: 1 mm\n(not answered: b)")
        self.assertEqual(Requests(path).get(req["id"])["status"], "answered")
        self.assertEqual(Requests(path).open(), [])

    def test_limits(self):
        reqs = Requests(self.dir / "r.json")
        for title, items in (("", ["a"]), ("t", []), ("t", ["a"] * 21), ("x" * 81, ["a"]),
                             ("t", ["y" * 121]), ("t\nu", ["a"]), ("t", "a")):
            with self.assertRaises(ValueError):
                reqs.add(title, items)

    def test_answers_are_checked(self):
        reqs = Requests(self.dir / "r.json")
        req = reqs.add("t", ["a", "b"])
        with self.assertRaises(ValueError):
            reqs.answer(req["id"], {}, "n")
        with self.assertRaises(ValueError):
            reqs.answer(req["id"], {5: "x"}, "n")
        with self.assertRaises(KeyError):
            reqs.answer("nope", {0: "x"}, "n")
        self.assertEqual(reqs.clean_answers(req, {"0": " 3 mm ", "1": ""}), {0: "3 mm"})
        reqs.answer(req["id"], {0: "1"}, "n")
        with self.assertRaises(LookupError):
            reqs.answer(req["id"], {0: "1"}, "n")

    def test_dismiss(self):
        reqs = Requests(self.dir / "r.json")
        req = reqs.add("t", ["a"])
        self.assertTrue(reqs.dismiss(req["id"]))
        self.assertEqual(reqs.open(), [])
        self.assertEqual(reqs.get(req["id"])["status"], "dismissed")
        self.assertFalse(reqs.dismiss("nope"))

    def test_wait_returns_when_answered(self):
        reqs = Requests(self.dir / "r.json")
        req = reqs.add("t", ["a"])
        threading.Timer(0.05, lambda: reqs.answer(req["id"], {0: "1"}, "n")).start()
        got = reqs.wait(req["id"], 5)
        self.assertEqual(got["status"], "answered")

    def test_wait_times_out_with_the_open_request(self):
        reqs = Requests(self.dir / "r.json")
        req = reqs.add("t", ["a"])
        t = time.monotonic()
        self.assertEqual(reqs.wait(req["id"], 0.05)["status"], "open")
        self.assertLess(time.monotonic() - t, 1)
        self.assertIsNone(reqs.wait("nope", 0.01))

    def test_project_from_cwd(self):
        repo = self.dir / "Dummy"
        (repo / ".git").mkdir(parents=True)
        self.assertEqual(Requests(self.dir / "r.json").add("t", ["a"], cwd=str(repo))["project"], "Dummy")


class PairingTests(Temp):
    def make(self):
        self.clock = [100.0]
        return Pairing(self.dir / "devices.json", now=lambda: self.clock[0])

    def test_pair_and_find_the_device(self):
        p = self.make()
        code = p.new_code()
        self.assertRegex(code, r"^\d{6}$")
        token = p.redeem(code, "Workbench tablet")
        dev = p.device(token)
        self.assertEqual(dev["name"], "Workbench tablet")
        self.assertNotIn(token, (self.dir / "devices.json").read_text())
        again = Pairing(self.dir / "devices.json")
        self.assertEqual(again.device(token)["id"], dev["id"])
        self.assertIsNone(again.device("wrong"))
        self.assertIsNone(again.device(None))

    def test_a_code_works_once(self):
        p = self.make()
        code = p.new_code()
        p.redeem(code, "t")
        with self.assertRaises(PairingError):
            p.redeem(code, "t")

    def test_expired(self):
        p = self.make()
        code = p.new_code()
        self.clock[0] += CODE_TTL_S + 1
        with self.assertRaises(PairingError):
            p.redeem(code, "t")

    def test_too_many_wrong_tries(self):
        p = self.make()
        code = p.new_code()
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(CODE_TRIES):
            with self.assertRaises(PairingError):
                p.redeem(wrong, "t")
        with self.assertRaises(PairingError):
            p.redeem(code, "t")

    def test_no_code_and_odd_input(self):
        p = self.make()
        with self.assertRaises(PairingError):
            p.redeem("123456", "t")
        p.new_code()
        with self.assertRaises(PairingError):
            p.redeem(None, "t")

    def test_a_blank_name_gets_the_default(self):
        p = self.make()
        token = p.redeem(p.new_code(), "  ")
        self.assertEqual(p.device(token)["name"], "Workbench tablet")


if __name__ == "__main__":
    unittest.main()
