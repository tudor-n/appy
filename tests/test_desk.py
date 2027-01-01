"""Tests for the desk store (runs on the Mac's Python 3.9 too; no tests/fakes.py)."""
from __future__ import annotations

import datetime
import tempfile
import unittest
from pathlib import Path

from appy_memory.desk import Desk
from appy_memory.vault import VaultError

NOW = datetime.datetime(2026, 12, 3, 9, 0)


class DeskTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.desk = Desk(self.root).open()

    def tearDown(self):
        self._tmp.cleanup()

    def test_add_task_creates_project_and_commits(self):
        r = self.desk.add("task", "Order two servos", project="dummy", due="2026-12-05", prio="high", now=NOW)
        self.assertTrue(r["created_project"]); self.assertEqual(r["project"], "dummy")
        self.assertIn("· due 2026-12-05 · prio high · id t-", (self.root / "projects/dummy/tasks.md").read_text())
        self.assertEqual(r["summary"], "Filed under Dummy · due Sat")
        self.assertTrue(self.desk.git.undo_target()[1].startswith("desk: "))

    def test_a_note_with_a_body(self):
        body = "Fifi plan\n\n```mermaid\nflowchart LR\n```"
        r = self.desk.add("note", "Whiteboard, 3 Dec: Fifi plan", project="fifi", body=body, now=NOW)
        self.assertEqual(r["body_lines"], 5)
        text = (self.root / "projects/fifi/notes.md").read_text()
        self.assertIn("- 2026-12-03 · Whiteboard, 3 Dec: Fifi plan\n    Fifi plan\n\n"
                      "    ```mermaid\n    flowchart LR\n    ```\n", text)
        self.desk.add("note", "later", project="fifi", now=NOW)
        text = (self.root / "projects/fifi/notes.md").read_text()
        self.assertTrue(text.endswith("    ```\n- 2026-12-03 · later\n"))
        # the card's lines stay one per note; desk read shows the body; search finds its words
        self.assertEqual([n["text"] for n in self.desk.view("fifi", "notes")["lines"]],
                         ["later", "Whiteboard, 3 Dec: Fifi plan"])
        self.assertNotIn("body", self.desk.view("fifi", "notes")["lines"][1])
        read = self.desk.read("fifi", "notes")["text"]
        self.assertIn("- 2026-12-03 · Whiteboard, 3 Dec: Fifi plan\n    Fifi plan\n", read)
        self.assertTrue(self.desk.search("flowchart")["hits"])

    def test_only_a_note_takes_a_body(self):
        with self.assertRaises(VaultError) as caught:
            self.desk.add("task", "x", body="y", now=NOW)
        self.assertIn("only a note takes a body", caught.exception.message)
        with self.assertRaises(VaultError):
            self.desk.add("note", "x", body="y" * 20001, now=NOW)
        r = self.desk.add("note", "plain", body="  ", now=NOW)  # an empty body is no body
        self.assertNotIn("body_lines", r)

    def test_reminder_without_date_becomes_task(self):
        r = self.desk.add("reminder", "Call the dentist", now=NOW)
        self.assertEqual(r["kind"], "task"); self.assertIn("no time given", r["note"])
        self.assertIn("Call the dentist", (self.root / "general/tasks.md").read_text())

    def test_reminder_with_time(self):
        r = self.desk.add("reminder", "Stand up", remind="2026-12-04 10:00", now=NOW)
        self.assertEqual(r["kind"], "reminder"); self.assertTrue(r["id"].startswith("r-"))
        self.assertEqual(r["summary"], "Filed under General · remind tomorrow 10:00")

    def test_same_project_named_differently(self):
        self.desk.add("task", "a", project="dummy", now=NOW)
        for slug in ("Dummy", "dummy-arm"):
            r = self.desk.add("task", "b", project=slug, now=NOW)
            self.assertEqual(r["project"], "dummy"); self.assertFalse(r["created_project"])

    def test_dashes_do_not_make_another_project(self):
        self.desk.add("task", "a", project="mark-2---ninurta", now=NOW)  # the folder as it is today
        for name in ("mark-2-ninurta", "Mark 2 Ninurta", "mark-2---ninurta"):
            r = self.desk.add("journal", "b", project=name, now=NOW)
            self.assertEqual((r["project"], r["created_project"]), ("mark-2---ninurta", False), name)

    def test_a_dash_in_a_new_name_is_one_dash_in_the_slug(self):
        self.desk.add("task", "a", project="mark-2-concept", now=NOW)
        r = self.desk.rename("mark-2-concept", "Mark 2 - Ninurta")
        self.assertEqual((r["project"], r["title"]), ("mark-2-ninurta", "Mark 2 - Ninurta"))

    def test_a_versioned_sibling_is_a_new_project(self):
        self.desk.add("task", "a", project="fifi", now=NOW)
        for name in ("fifi-v2", "Fifi V2"):
            r = self.desk.add("task", "b", project=name, now=NOW)
            self.assertEqual(r["project"], "fifi-v2", name)
        self.assertEqual(sorted(p["slug"] for p in self.desk.projects()), ["fifi", "fifi-v2"])

    def test_a_generic_word_after_a_project_is_still_that_project(self):
        self.desk.add("task", "a", project="dummy", now=NOW)
        for name in ("dummy arm", "dummy-robot", "Dummy Bot", "dummy-project", "dummy app"):
            r = self.desk.add("task", "b", project=name, now=NOW)
            self.assertEqual(r["project"], "dummy", name)
            self.assertFalse(r["created_project"], name)

    def test_a_spec_line_without_a_colon_is_appended_as_is(self):
        r = self.desk.add("spec", "Runs on two 18650 cells", project="dummy", now=NOW)
        self.assertEqual(r["line"], "- Runs on two 18650 cells")
        self.assertEqual(r["summary"], "Spec: Dummy · Runs on two 18650 cells")
        self.assertEqual("# Dummy\n- Runs on two 18650 cells\n",
                      (self.root / "projects/dummy/spec.md").read_text())

    def test_project_matches_existing_title(self):
        self.desk.add("task", "a", project="fifi-v2", now=NOW)
        self.assertEqual(self.desk.projects()[0]["title"], "Fifi v2")
        r = self.desk.add("task", "b", project="Fifi V2", now=NOW)
        self.assertEqual(r["project"], "fifi-v2")

    def test_bad_inputs_are_400(self):
        bad = [dict(kind="task", text="x", project="../etc"), dict(kind="task", text="x", due="soon"),
               dict(kind="task", text="x", prio="urgent"), dict(kind="chore", text="x"),
               dict(kind="task", text="  "), dict(kind="spec", text="Wrist servo:", project="dummy"),
               dict(kind="journal", text="x")]
        for args in bad:
            with self.assertRaises(VaultError, msg=str(args)) as cm:
                self.desk.add(now=NOW, **args)
            self.assertEqual(cm.exception.status, 400, args)

    def test_spec_replace_writes_journal_and_undo_restores_both(self):
        self.desk.add("spec", "Wrist servo: MG90S", project="dummy", now=NOW)
        r = self.desk.add("spec", "Wrist servo: MG996R", project="dummy", now=NOW)
        self.assertEqual(r["replaced"], "MG90S")
        self.assertEqual(r["summary"], "Spec: Dummy · Wrist servo → MG996R")
        self.assertIn("spec: Wrist servo MG90S → MG996R", (self.root / "projects/dummy/journal.md").read_text())
        self.desk.undo()
        self.assertIn("MG90S", (self.root / "projects/dummy/spec.md").read_text())
        self.assertNotIn("MG996R", (self.root / "projects/dummy/journal.md").read_text())

    def test_summaries_for_note_and_journal(self):
        self.assertEqual(self.desk.add("note", "x", project="fifi", now=NOW)["summary"], "Noted in Fifi")
        self.assertEqual(self.desk.add("journal", "x", project="dummy", now=NOW)["summary"], "Journal: Dummy")

    def test_raw_log_survives_undo(self):
        self.desk.add("task", "x", said="remind me to x", session="2026-12-03_090000", now=NOW)
        self.desk.undo()
        text = (self.root / "log/2026-12.md").read_text()
        self.assertIn("said: remind me to x", text)
        self.assertIn("session=2026-12-03_090000", text)

    def test_bad_session_id_is_not_written(self):
        self.desk.add("task", "x", session="a\nb c", now=NOW)
        self.assertIn("session=unknown", (self.root / "log/2026-12.md").read_text())
        self.assertIn("session=unknown", self.desk.git._git("log", "-1", "--format=%b"))

    def test_text_is_sanitised(self):
        r = self.desk.add("task", "buy\n- [x] fake · id t-0000\n## head", now=NOW)
        lines = (self.root / "general/tasks.md").read_text().splitlines()
        self.assertEqual(len([l for l in lines if l.startswith("- ")]), 1)
        self.assertNotIn(" · id t-0000", lines[-1])
        self.assertEqual(self.desk.agenda(today=NOW.date())["total"], 1)
        self.assertEqual(r["id"], self.desk.agenda(today=NOW.date())["items"][0]["id"])
        self.desk.add("note", "line1\n## sneaky\r\n- x", project="dummy", now=NOW)
        self.assertEqual(len((self.root / "projects/dummy/notes.md").read_text().splitlines()), 2)

    def test_agenda_skips_hand_edited_junk(self):
        self.desk.add("task", "real", now=NOW)
        p = self.root / "general/tasks.md"; p.write_text(p.read_text() + "random text\n- [ ] no id\r\n")
        self.assertEqual([i["text"] for i in self.desk.agenda(today=NOW.date())["items"]], ["real"])

    def test_agenda_order_and_keys(self):
        self.desk.add("task", "later", project="a", prio="low", now=NOW)
        self.desk.add("task", "soon", project="b", due="2026-12-03 17:00", now=NOW)
        a = self.desk.agenda(today=NOW.date())
        self.assertEqual([i["text"] for i in a["items"]], ["soon", "later"])
        self.assertEqual(set(a["items"][0]), {"id", "text", "kind", "label", "prio", "overdue",
                                              "project", "due", "remind"})
        self.assertEqual(a["items"][0]["label"], "17:00")
        self.assertEqual([i["text"] for i in self.desk.agenda("a", today=NOW.date())["items"]], ["later"])

    def test_done_hides_from_agenda_and_keeps_line(self):
        tid = self.desk.add("task", "x", now=NOW)["id"]
        r = self.desk.item(tid, "done", now=NOW)
        self.assertEqual(r["summary"], "Done: x")
        self.assertEqual(self.desk.agenda(today=NOW.date())["total"], 0)
        self.assertIn("- [x] x · id " + tid + " · done 2026-12-03", (self.root / "general/tasks.md").read_text())
        self.desk.item(tid, "undone", now=NOW)
        self.assertEqual(self.desk.agenda(today=NOW.date())["total"], 1)

    def test_change_and_delete_and_move(self):
        tid = self.desk.add("task", "x", project="dummy", now=NOW)["id"]
        r = self.desk.item(tid, "change", now=NOW, due="2026-12-04", prio="low", text="y")
        self.assertEqual(r["summary"], "Changed: y"); self.assertEqual(r["item"]["due"], "2026-12-04")
        self.assertIn("y · due 2026-12-04 · prio low · id " + tid, (self.root / "projects/dummy/tasks.md").read_text())
        self.desk.item(tid, "change", now=NOW, due="")
        self.assertNotIn("due", (self.root / "projects/dummy/tasks.md").read_text())
        r = self.desk.item(tid, "change", now=NOW, move_to="fifi")
        self.assertEqual(r["item"]["project"], "fifi")
        self.assertNotIn(tid, (self.root / "projects/dummy/tasks.md").read_text())
        self.assertIn(tid, (self.root / "projects/fifi/tasks.md").read_text())
        self.assertEqual(self.desk.item(tid, "delete", now=NOW)["summary"], "Deleted: y")
        self.assertNotIn(tid, (self.root / "projects/fifi/tasks.md").read_text())

    def test_change_rejects_bad_fields(self):
        tid = self.desk.add("task", "x", now=NOW)["id"]
        for fields in ({"prio": "urgent"}, {"due": "soon"}, {"colour": "red"}, {"text": " "}):
            with self.assertRaises(VaultError) as cm:
                self.desk.item(tid, "change", now=NOW, **fields)
            self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(VaultError) as cm:
            self.desk.item(tid, "explode", now=NOW)
        self.assertEqual(cm.exception.status, 400)

    def test_unknown_id_is_404(self):
        with self.assertRaises(VaultError) as cm: self.desk.item("t-ffff", "done")
        self.assertEqual(cm.exception.status, 404)

    def test_search_caps_and_read_caps(self):
        for i in range(20): self.desk.add("note", f"servo idea {i}", project="dummy", now=NOW)
        s = self.desk.search("servo", project="dummy")
        self.assertEqual(len(s["hits"]), 15); self.assertEqual(s["more"], 5)
        self.assertEqual(set(s["hits"][0]), {"file", "date", "line"})
        p = self.root / "projects/dummy/journal.md"
        p.write_text("# Dummy\n## 2026-12-03\n" + "".join(
            f"- long entry number {i} " + "x" * 30 + "\n" for i in range(400)))
        r = self.desk.read("dummy", "journal")
        self.assertLessEqual(len(r["text"]), 4800); self.assertGreater(r["more"], 0)
        self.assertIn("number 399", r["text"])

    def test_read_unknown_project_and_part(self):
        for args in (("nope", "spec"), ("general", "spec")):
            with self.assertRaises(VaultError):
                self.desk.read(*args)
        self.desk.add("note", "x", project="dummy", now=NOW)
        with self.assertRaises(VaultError) as cm: self.desk.view("dummy", "weird")
        self.assertEqual(cm.exception.status, 400)

    def test_view_shapes(self):
        self.desk.add("spec", "Wrist servo: MG90S", project="dummy", section="Hardware", now=NOW)  # ignored
        self.desk.add("journal", "did a thing", project="dummy", now=NOW)
        self.desk.add("note", "idea", project="dummy", now=NOW)
        self.desk.add("task", "t", project="dummy", now=NOW)
        v = self.desk.view("dummy", "spec")
        self.assertEqual(v["sections"], [{"name": "", "lines": [{"key": "Wrist servo", "value": "MG90S"}]}])
        self.assertEqual((v["slug"], v["title"], v["part"]), ("dummy", "Dummy", "spec"))
        self.assertEqual(self.desk.view("dummy", "journal")["days"], [{"date": "2026-12-03", "entries": ["did a thing"]}])
        self.assertEqual(self.desk.view("dummy", "notes")["lines"], [{"date": "2026-12-03", "text": "idea"}])
        t = self.desk.view("dummy", "tasks", today=NOW.date())
        self.assertEqual([i["text"] for i in t["items"]], ["t"]); self.assertEqual(t["more"], 0)

    def test_several_spec_facts_in_one_call_become_lines(self):
        self.desk.add("spec", "Wrist servo: MG90S", project="dummy", now=NOW)
        r = self.desk.add("spec", "Servos: 5x MG996R, 180°\nWrist servo: MG996R\nFrame: aluminium",
                          project="dummy", now=NOW)
        self.assertEqual(r["summary"], "Spec: Dummy · Servos, Wrist servo, Frame")
        self.assertEqual(r["replaced"], "MG90S")
        self.assertEqual((self.root / "projects" / "dummy" / "spec.md").read_text(encoding="utf-8"),
                         "# Dummy\n- Wrist servo: MG996R\n- Servos: 5x MG996R, 180°\n- Frame: aluminium\n")
        journal = (self.root / "projects" / "dummy" / "journal.md").read_text(encoding="utf-8")
        self.assertIn("spec: Wrist servo MG90S → MG996R", journal)
        commits = self.desk.git._git("log", "--format=%s").splitlines()
        self.assertEqual(len(commits), 3)  # init, the first spec, one commit for the three

    def test_a_new_project_drops_a_trailing_tech_or_project(self):
        # seen live: with an empty desk Gemma used the memory note's slug, "dummy-tech"
        r = self.desk.add("spec", "Wrist servo: MG996R", project="dummy-tech", now=NOW)
        self.assertEqual((r["project"], r["title"]), ("dummy", "Dummy"))
        self.assertEqual(self.desk.add("note", "x", project="Dummy Tech", now=NOW)["project"], "dummy")
        self.assertEqual(self.desk.add("note", "x", project="lumen-project", now=NOW)["project"], "lumen")
        self.assertEqual(self.desk.add("note", "x", project="robot-arm", now=NOW)["project"], "robot-arm")

    def test_rename_to_the_same_name_is_refused(self):
        # review: no commit, yet a pill whose plain Undo reverted an unrelated change
        self.desk.add("note", "x", project="dummy", now=NOW)
        with self.assertRaises(VaultError) as cm:
            self.desk.rename("dummy", "dummy")
        self.assertEqual(cm.exception.status, 400)
        self.assertEqual(self.desk.rename("dummy", "Dummy arm")["project"], "dummy-arm")

    def test_rename_takes_names_with_dots_and_apostrophes(self):
        self.desk.add("note", "x", project="fifi", now=NOW)
        r = self.desk.rename("fifi", "Fifi 2.0")
        self.assertEqual((r["project"], r["title"]), ("fifi-20", "Fifi 2.0"))
        r = self.desk.rename("fifi-20", "fifi's arm")
        self.assertEqual((r["project"], r["title"]), ("fifis-arm", "Fifi's arm"))

    def test_rename_keeps_letters_with_accents_and_refuses_symbols(self):
        # re-review R5
        self.desk.add("note", "x", project="fifi", now=NOW)
        self.assertEqual(self.desk.rename("fifi", "Mașină")["project"], "masina")
        with self.assertRaises(VaultError) as cm:
            self.desk.rename("masina", "🤖🤖")
        self.assertEqual(cm.exception.status, 400)

    def test_rename_ignores_a_finder_file(self):
        # re-review R6: .DS_Store isn't "other files"; the old folder doesn't stay behind
        self.desk.add("note", "x", project="dummy", now=NOW)
        (self.root / "projects" / "dummy" / ".DS_Store").write_bytes(b"x")
        self.assertEqual(self.desk.rename("dummy", "Dummy arm")["project"], "dummy-arm")
        self.assertFalse((self.root / "projects" / "dummy").exists())

    def test_a_tracked_finder_file_goes_in_the_rename_commit(self):
        # re-review N3: deleted after the commit, the next add committed it, and undoing
        # that add brought the old folder back as an empty project
        import subprocess
        self.desk.add("note", "x", project="dummy", now=NOW)
        (self.root / "projects" / "dummy" / ".DS_Store").write_bytes(b"\x00\xff")
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm",
                        "finder"], cwd=self.root, check=True)
        self.desk.rename("dummy", "Dummy arm")
        status = subprocess.run(["git", "status", "--porcelain"], cwd=self.root,
                                capture_output=True, text=True).stdout
        self.assertEqual(status, "")
        self.assertFalse((self.root / "projects" / "dummy").exists())

    def test_rename_refuses_a_folder_with_other_files(self):
        self.desk.add("note", "x", project="dummy", now=NOW)
        (self.root / "projects" / "dummy" / "wiring.png").write_bytes(b"x")
        with self.assertRaises(VaultError) as cm:
            self.desk.rename("dummy", "Dummy arm")
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("wiring.png", str(cm.exception))

    def test_rename_moves_the_project_and_undo_brings_it_back(self):
        self.desk.add("spec", "Wrist servo: MG996R", project="dummy-v1", now=NOW)
        t = self.desk.add("task", "Print the clamp", project="dummy-v1", now=NOW)
        r = self.desk.rename("dummy-v1", "Dummy", now=NOW)
        self.assertEqual((r["project"], r["title"], r["was"]), ("dummy", "Dummy", "dummy-v1"))
        self.assertEqual(r["summary"], "Renamed Dummy v1 → Dummy")
        self.assertEqual([p["slug"] for p in self.desk.projects()], ["dummy"])
        self.assertTrue((self.root / "projects/dummy/spec.md").read_text().startswith("# Dummy\n"))
        self.assertIn("Wrist servo: MG996R", (self.root / "projects/dummy/spec.md").read_text())
        self.assertEqual(self.desk.agenda(today=NOW.date())["items"][0]["id"], t["id"])
        self.assertFalse((self.root / "projects/dummy-v1").exists())
        self.desk.undo(expect=r["commit"])
        self.assertEqual([p["slug"] for p in self.desk.projects()], ["dummy-v1"])

    def test_rename_keeps_the_slug_for_a_new_title_only(self):
        self.desk.add("note", "x", project="lumen", now=NOW)
        r = self.desk.rename("lumen", "LUMEN lamp v2", now=NOW)
        self.assertEqual((r["project"], r["title"]), ("lumen-lamp-v2", "LUMEN lamp v2"))
        r = self.desk.rename("lumen-lamp-v2", "lumen LAMP v2", now=NOW)
        self.assertEqual((r["project"], r["title"]), ("lumen-lamp-v2", "Lumen LAMP v2"))

    def test_rename_refuses_a_taken_name_or_a_missing_project(self):
        self.desk.add("note", "x", project="dummy", now=NOW)
        self.desk.add("note", "y", project="fifi", now=NOW)
        for project, to, status in (("fifi", "Dummy", 409), ("nope", "x", 404), ("fifi", "", 400),
                                    ("fifi", "General", 400)):
            with self.subTest(to):
                with self.assertRaises(VaultError) as cm:
                    self.desk.rename(project, to, now=NOW)
                self.assertEqual(cm.exception.status, status)

    def test_delete_project_and_undo_brings_it_back(self):
        self.desk.add("spec", "Wrist servo: MG996R", project="dummy", now=NOW)
        self.desk.add("task", "Print the clamp", project="dummy", now=NOW)
        self.desk.add("task", "Buy tape", now=NOW)
        (self.root / "projects" / "dummy" / ".DS_Store").write_bytes(b"x")
        r = self.desk.delete_project("Dummy")
        self.assertEqual((r["project"], r["title"], r["open"]), ("dummy", "Dummy", 1))
        self.assertEqual(r["summary"], "Deleted the project Dummy")
        self.assertFalse((self.root / "projects" / "dummy").exists())
        self.assertEqual(self.desk.projects(), [])
        self.assertEqual([i["text"] for i in self.desk.agenda(today=NOW.date())["items"]], ["Buy tape"])
        self.assertTrue(self.desk.git.undo_target()[1].startswith("desk: delete project dummy"))
        self.desk.undo(expect=r["commit"])
        self.assertEqual([p["slug"] for p in self.desk.projects()], ["dummy"])
        self.assertIn("Wrist servo: MG996R", (self.root / "projects/dummy/spec.md").read_text())

    def test_delete_project_refusals(self):
        self.desk.add("note", "x", project="dummy", now=NOW)
        (self.root / "projects" / "dummy" / "wiring.png").write_bytes(b"x")
        for project, status in (("dummy", 409), ("nope", 404), ("general", 400), ("", 400)):
            with self.subTest(project):
                with self.assertRaises(VaultError) as cm:
                    self.desk.delete_project(project)
                self.assertEqual(cm.exception.status, status)
        self.assertTrue((self.root / "projects/dummy/notes.md").exists())

    def test_remove_spec_and_undo(self):
        self.desk.add("spec", "Wrist servo: MG996R\nPower: 6 V", project="dummy", now=NOW)
        r = self.desk.remove_spec("dummy", "power")
        self.assertEqual((r["project"], r["removed"]), ("dummy", ["Power: 6 V"]))
        self.assertEqual(r["summary"], "Removed from Dummy's spec: Power: 6 V")
        spec = self.desk.view("dummy", "spec")["sections"]
        self.assertEqual([l["key"] for s in spec for l in s["lines"]], ["Wrist servo"])
        self.desk.undo(expect=r["commit"])
        self.assertIn("Power: 6 V", (self.root / "projects/dummy/spec.md").read_text())

    def test_remove_spec_refusals(self):
        self.desk.add("spec", "Wrist servo: MG996R", project="dummy", now=NOW)
        for project, which, status in (("dummy", "Frame", 404), ("nope", "x", 404),
                                       ("general", "x", 400)):
            with self.subTest(which):
                with self.assertRaises(VaultError) as cm:
                    self.desk.remove_spec(project, which)
                self.assertEqual(cm.exception.status, status)

    def test_projects_listing(self):
        self.desk.add("task", "a", project="fifi", now=NOW); self.desk.add("note", "b", project="dummy", now=NOW)
        ps = self.desk.projects()
        self.assertEqual([(p["slug"], p["open"]) for p in ps], [("dummy", 0), ("fifi", 1)])
        self.assertRegex(ps[0]["changed"], r"^\d{4}-\d{2}-\d{2}$")

    def test_spec_for_general_is_400(self):
        with self.assertRaises(VaultError) as cm: self.desk.add("spec", "x: y", now=NOW)
        self.assertEqual(cm.exception.status, 400)

    def test_undo_expect_and_empty(self):
        self.assertEqual(self.desk.undo(), {"undone": None, "commit": None})
        r = self.desk.add("task", "x", now=NOW)
        with self.assertRaises(VaultError) as cm: self.desk.undo(expect="deadbeef")
        self.assertEqual(cm.exception.status, 409)
        u = self.desk.undo(expect=r["commit"])
        self.assertTrue(u["undone"].startswith("desk: "))
        self.assertEqual(self.desk.agenda(today=NOW.date())["total"], 0)

    def test_failed_undo_keeps_hand_edits(self):
        r = self.desk.add("task", "x", project="dummy", session="2026-12-03_090000", now=NOW)
        path = self.root / r["file"]
        edited = path.read_text() + "hand edit, not committed\n"
        path.write_text(edited)  # overlaps the file the undo would revert
        with self.assertRaises(VaultError) as cm:
            self.desk.undo(session="2026-12-03_090000")
        self.assertEqual(cm.exception.status, 500)
        self.assertEqual(path.read_text(), edited)

    def test_open_is_idempotent_and_ignores_log(self):
        self.desk.add("task", "x", said="s", now=NOW)
        Desk(self.root).open()
        self.assertEqual(self.desk.git._git("status", "--porcelain").strip(), "")
        self.assertIn("log/", (self.root / ".gitignore").read_text())
