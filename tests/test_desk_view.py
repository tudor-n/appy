import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from appy_memory.desk import Desk
from appy_memory.server import create_app
from appy_memory.vault import Vault
from desk_client import UNREACHABLE, DeskClient
from tests.fakes import capture_stdout
from desk_view import UNREACHABLE_TEXT, DeskView


def entry(id, text, project=None, label="", prio="normal", overdue=False):
    return {"id": id, "text": text, "kind": "task", "label": label, "prio": prio,
            "overdue": overdue, "project": project, "due": None, "remind": None}


class FakeUi:
    def __init__(self):
        self.events = []
        self.about = []  # each pill's what / detail / new_project

    def desk_card(self, payload):
        self.events.append(("card", payload))

    def desk_card_close(self):
        self.events.append(("close",))

    def desk_committed(self, kind, summary, commit="", **about):
        self.events.append(("pill", kind, summary, commit))
        self.about.append(about)

    def desk_error(self, text):
        self.events.append(("error", text))

    def cards(self):
        return [e[1] for e in self.events if e[0] == "card"]


class FakeClient:
    def __init__(self):
        self.items = [entry("t-1111", "buy tape", label="today"),
                      entry("t-2222", "flash firmware", project="dummy", label="Fri")]
        self.projects_list = [{"slug": "dummy", "title": "DUMMY", "open": 1, "changed": "2026-12-03"},
                              {"slug": "appy", "title": "Appy", "open": 0, "changed": "2026-12-01"}]
        self.agenda_result = "ok"  # or None / error dict
        self.item_result = {"item": {"kind": "task", "text": "buy tape"}, "commit": "c1",
                            "summary": "Done: buy tape"}
        self.add_result = {"id": "t-3333", "kind": "task", "commit": "c2", "project": "dummy",
                           "title": "DUMMY", "summary": "Filed under DUMMY", "created_project": False}
        self.undo_results = []
        self.rename_result = {"project": "dummy", "title": "Dummy", "was": "dummy-tech",
                              "commit": "c9", "summary": "Renamed Dummy tech → Dummy"}
        self.project_fetches = 0
        self.calls = []

    def agenda(self, project=None):
        self.calls.append(("agenda", project))
        if self.agenda_result is None:
            return None
        if isinstance(self.agenda_result, dict):
            return self.agenda_result
        # as the Mac's: "general" is the items of no project
        items = [i for i in self.items
                 if project is None or i["project"] == (None if project == "general" else project)]
        return {"items": items, "total": len(items)}

    def projects(self):
        self.project_fetches += 1
        return self.projects_list

    def rename(self, project, to):
        self.calls.append(("rename", project, to))
        return self.rename_result

    view_result = None
    spec_sections = [{"name": "Hardware", "lines": ["a: b"]}]
    journal_days = []
    journal_result = None  # None: answer with journal_days

    def view(self, project, part):
        self.calls.append(("view", project, part))
        if self.view_result is not None:
            return self.view_result
        if part == "journal":
            if self.journal_result is not None:
                return self.journal_result
            return {"slug": project, "title": project.upper(), "part": part,
                    "days": self.journal_days}
        return {"slug": project, "title": project.upper(), "part": part,
                "sections": self.spec_sections}

    def item(self, id, action, **fields):
        self.calls.append(("item", id, action, fields))
        return self.item_result

    delete_result = {"project": "dummy", "title": "DUMMY", "open": 1, "commit": "c7",
                     "summary": "Deleted the project DUMMY"}
    remove_result = {"project": "dummy", "title": "DUMMY", "removed": ["Power: 6 V"],
                     "commit": "c8", "summary": "Removed from DUMMY's spec: Power: 6 V"}

    def delete_project(self, project):
        self.calls.append(("delete_project", project))
        return self.delete_result

    def remove_spec(self, project, line):
        self.calls.append(("remove_spec", project, line))
        return self.remove_result

    def undo(self, expect=None):
        self.calls.append(("undo", expect))
        return self.undo_results.pop(0) if self.undo_results else {"undone": None, "commit": None}

    def add(self, **fields):
        self.calls.append(("add", fields))
        return json.dumps(self.add_result)

    def search(self, q, project=None):
        return '{"hits": []}'

    def read(self, project, part):
        return '{"text": "x"}'


class DeskViewTests(unittest.TestCase):
    def setUp(self):
        self.client, self.ui = FakeClient(), FakeUi()
        self.seen = []
        self.view = DeskView(self.client, self.ui, on_projects=self.seen.append)

    def test_agenda_opens_the_card_and_close_closes_it(self):
        out = json.loads(self.view.run("agenda"))
        self.assertEqual(out["card"], "open")
        self.assertEqual(out["shown"], "agenda")
        self.assertEqual(out["total"], 2)
        self.assertEqual(out["items"], ["buy tape (today) #t-1111", "flash firmware (Fri) #t-2222"])
        card = self.ui.cards()[0]
        self.assertEqual((card["view"], card["title"], card["more"]), ("agenda", "TO DO", 0))
        # mixed list: the project title, or null for general
        self.assertEqual([i["project"] for i in card["items"]], [None, "DUMMY"])
        self.assertTrue(self.view.is_open())
        self.assertEqual(json.loads(self.view.run("close")), {"card": "closed"})
        self.assertEqual(self.ui.events[-1], ("close",))
        self.assertFalse(self.view.is_open())

    def test_agenda_lines_without_a_label_carry_the_id(self):
        self.client.items = [entry("t-1111", "buy tape")]
        self.assertEqual(json.loads(self.view.run("agenda"))["items"], ["buy tape #t-1111"])

    def test_card_items_say_whether_they_are_reminders(self):
        reminder = dict(entry("r-1111", "call the dentist", label="10:00"), kind="reminder")
        self.client.items = [reminder, entry("t-2222", "buy tape")]
        self.view.run("agenda")
        card = self.ui.cards()[0]
        self.assertEqual([i["kind"] for i in card["items"]], ["reminder", "task"])

    def test_agenda_card_gets_every_item_to_scroll(self):
        self.client.items = [entry("t-%04d" % n, "item %d" % n) for n in range(9)]
        out = json.loads(self.view.run("agenda"))
        card = self.ui.cards()[0]
        self.assertEqual(len(card["items"]), 9)
        self.assertEqual(card["more"], 0)
        self.assertEqual(len(out["items"]), 8)  # the model still reads only the first few
        self.assertEqual(out["total"], 9)

    def test_agenda_card_caps_a_huge_list_and_counts_more(self):
        self.client.items = [entry("t-%04d" % n, "item %d" % n) for n in range(130)]
        self.view.run("agenda")
        card = self.ui.cards()[0]
        self.assertEqual((len(card["items"]), card["more"]), (100, 30))

    def test_agenda_for_a_project_uses_its_title_and_hides_project_names(self):
        self.client.items = [entry("t-1", "a", project="dummy"), entry("t-2", "b", project="dummy")]
        self.view.run("agenda", project="dummy")
        card = self.ui.cards()[0]
        self.assertEqual(card["title"], "DUMMY")
        self.assertEqual([i["project"] for i in card["items"]], [None, None])
        self.assertEqual(self.client.calls[-1], ("agenda", "dummy"))

    def test_unreachable_agenda_sends_no_card(self):
        self.client.agenda_result = None
        self.assertEqual(json.loads(self.view.run("agenda")),
                         {"error": "the desk is unreachable right now"})
        self.assertEqual(self.ui.cards(), [])
        self.assertFalse(self.view.is_open())

    def test_projects_and_open(self):
        out = json.loads(self.view.run("projects"))
        self.assertEqual(out["shown"], "projects")
        self.assertEqual(self.ui.cards()[0]["view"], "projects")
        out = json.loads(self.view.run("open", project="dummy", part="spec"))
        self.assertEqual(out, {"shown": "dummy", "part": "spec", "open_items": 1,
                               "changed": "2026-12-03", "card": "open"})
        card = self.ui.cards()[-1]
        self.assertEqual((card["view"], card["slug"], card["title"], card["part"]),
                         ("project", "dummy", "DUMMY", "spec"))
        self.assertIn("sections", card)

    def test_open_reports_current_counts_after_an_ordinary_add(self):
        first = json.loads(self.view.run("open", project="dummy"))
        self.assertEqual(first["open_items"], 1)
        self.view.add(kind="task", text="x", project="dummy")
        self.client.projects_list = [{"slug": "dummy", "title": "DUMMY", "open": 2,
                                     "changed": "2026-12-04"}]
        second = json.loads(self.view.run("open", project="dummy"))
        self.assertEqual((second["open_items"], second["changed"]), (2, "2026-12-04"))
        self.assertEqual(self.seen[-1], self.client.projects_list)

    def test_add_sends_pill_then_refreshes_only_an_open_card(self):
        out = json.loads(self.view.add(kind="task", text="x"))
        self.assertEqual(out["commit"], "c2")
        self.assertEqual(self.ui.events, [("pill", "add", "Filed under DUMMY", "c2")])
        self.view.run("agenda")
        self.ui.events.clear()
        self.view.add(kind="task", text="y")
        self.assertEqual([e[0] for e in self.ui.events], ["pill", "card"])

    def test_file_note_sends_the_body_as_one_note(self):
        self.client.add_result = {"kind": "note", "commit": "c9", "project": "fifi",
                                  "title": "Fifi", "summary": "Noted in Fifi", "body_lines": 3}
        out = json.loads(self.view.file_note("Whiteboard, 12 Dec: plan. Next: wires.",
                                             "a\nb\nc", "fifi", said="grab the whiteboard"))
        self.assertEqual(out["body_lines"], 3)
        self.assertEqual(self.client.calls, [("add", {
            "kind": "note", "text": "Whiteboard, 12 Dec: plan. Next: wires.", "body": "a\nb\nc",
            "project": "fifi", "said": "grab the whiteboard"})])  # one note, not split
        self.assertEqual(self.ui.events, [("pill", "add", "Noted in Fifi", "c9")])

    def test_add_tidies_what_it_files(self):
        # live 11 Dec: "Feature idea: A. Feature idea: B." went in as one note
        out = json.loads(self.view.add(kind="note", project="appy",
                                       text="Feature idea: desktop visibility. feature idea: more proactivity."))
        adds = [c[1] for c in self.client.calls if c[0] == "add"]
        self.assertEqual([a["text"] for a in adds],
                         ["Feature idea: desktop visibility.", "Feature idea: more proactivity."])
        self.assertEqual(out["entries"], 2)
        self.assertEqual([e[1] for e in self.ui.events if e[0] == "pill"], ["add", "add"])
        self.client.calls.clear()
        self.view.add(kind="task", text="buy wrapping paper.")
        self.view.add(kind="spec", project="fifi",
                      text="Description: compact rover. she delivers snacks.\nMotors: 2x N20.")
        self.assertEqual([c[1]["text"] for c in self.client.calls if c[0] == "add"],
                         ["Buy wrapping paper",
                          "Description: Compact rover. She delivers snacks.\nMotors: 2x N20"])

    def test_a_project_description_filed_as_a_note_goes_to_the_spec(self):
        # live 20 Dec: "add description: ..." / "add it as the overview" went in as
        # notes four times; the overview only shows a spec line keyed like About
        for kind, text in (("note", "About: large hub dashboard for the lab."),
                           ("note", "Description: Large hub dashboard for the lab."),
                           ("note", "Overview: the lab's big screen."),  # its own word for it
                           ("journal", "- what it does: shows the lab's dashboard")):
            self.client.calls.clear()
            self.view.add(kind=kind, project="smart-board", text=text)
            adds = [c[1] for c in self.client.calls if c[0] == "add"]
            self.assertEqual(len(adds), 1, text)
            self.assertEqual(adds[0]["kind"], "spec", text)
            self.assertEqual(adds[0]["project"], "smart-board")
        self.assertEqual(adds[0]["text"], "what it does: Shows the lab's dashboard")

    def test_other_notes_stay_notes(self):
        cases = (("smart-board", "Idea: a big screen for the lab."),  # not an About key
                 ("smart-board", "About: hub. Feature idea: a timer."),  # two entries
                 (None, "About: something with no project"),  # General has no spec
                 ("general", "Description: still General"))
        for project, text in cases:
            self.client.calls.clear()
            self.view.add(kind="note", project=project, text=text)
            kinds = {c[1]["kind"] for c in self.client.calls if c[0] == "add"}
            self.assertEqual(kinds, {"note"}, text)

    def test_a_spec_line_without_a_key_goes_back_to_the_model(self):
        out = json.loads(self.view.add(kind="spec", project="workshop",
                                       text="Custom 3D-printed PETG holder for the clamp."))
        self.assertIn("has no key", out["error"])
        self.assertFalse([c for c in self.client.calls if c[0] == "add"])
        self.assertEqual(self.ui.events, [])  # bad input: the model fixes it, no pill

    def test_entries_filed_one_by_one_stop_at_an_error(self):
        results = iter([json.dumps(self.client.add_result), json.dumps({"error": "boom", "status": 500})])
        self.client.add = lambda **f: next(results)
        out = json.loads(self.view.add(kind="note", project="appy", text="one\ntwo"))
        self.assertEqual((out["error"], out["filed_before_it"]), ("boom", 1))

    def test_add_that_creates_a_project_refreshes_projects(self):
        self.client.add_result = {**self.client.add_result, "created_project": True}
        self.view.add(kind="task", text="x", project="newone")
        self.assertEqual(self.seen, [self.client.projects_list])

    def test_add_error_sends_no_pill(self):
        self.client.add_result = {"error": "bad"}
        self.view.add(kind="task", text="x")
        self.assertEqual(self.ui.events, [])

    def test_run_done_sends_pill_and_returns_short_result(self):
        out = json.loads(self.view.run("done", id="t-1111"))
        self.assertEqual(out, {"ok": True, "summary": "Done: buy tape"})
        self.assertEqual(self.ui.events, [("pill", "done", "Done: buy tape", "c1")])
        self.assertEqual(self.client.calls[-1], ("item", "t-1111", "done", {}))

    def test_run_change_passes_only_given_fields(self):
        self.view.run("change", id="t-1111", due="2026-12-05", prio=None, text="new")
        self.assertEqual(self.client.calls[-1],
                         ("item", "t-1111", "change", {"due": "2026-12-05", "text": "new"}))
        self.assertEqual(self.ui.events[0][1], "change")

    def test_run_delete_error_returns_error_without_pill(self):
        self.client.item_result = {"error": "no item t-9"}
        self.assertEqual(json.loads(self.view.run("delete", id="t-9")), {"error": "no item t-9"})
        self.assertEqual(self.ui.events, [])

    def test_run_item_unreachable(self):
        self.client.item_result = None
        self.assertEqual(json.loads(self.view.run("done", id="t-1")),
                         json.loads(UNREACHABLE))

    # -- acting on an item named by query words (no id) ---------------------------------

    def use_items(self):
        self.client.items = [entry("t-a001", "Order two more servos", project="dummy"),
                             entry("t-a002", "Buy filament", label="Fri"),
                             dict(entry("r-a003", "Call the dentist", label="10:00"), kind="reminder"),
                             entry("t-a004", "Reprint the servo horn", project="dummy")]

    def test_one_match_acts_on_it(self):
        self.use_items()
        cases = [("done", {"query": "servo order"}, {}),
                 ("change", {"query": "the dentist", "remind": "2026-12-08 10:00"},
                  {"remind": "2026-12-08 10:00"}),
                 ("change", {"query": "filament", "move_to": "fifi"}, {"move_to": "fifi"}),
                 ("delete", {"query": "Servo horn"}, {})]
        ids = ["t-a001", "r-a003", "t-a002", "t-a004"]
        for (action, args, fields), id in zip(cases, ids):
            out = json.loads(self.view.run(action, **args))
            self.assertTrue(out.get("ok"), (action, out))
            self.assertEqual(self.client.calls[-1], ("item", id, action, fields))

    def test_several_matches_list_the_candidates_and_act_on_none(self):
        self.use_items()
        for action, extra in (("done", {}), ("change", {"prio": "high"}), ("delete", {})):
            out = json.loads(self.view.run(action, query="servo", **extra))
            self.assertIn("several", out["error"])
            self.assertEqual(out["matches"], ["t-a001: Order two more servos",
                                              "t-a004: Reprint the servo horn"])
        self.assertFalse([c for c in self.client.calls if c[0] == "item"])
        self.assertEqual(self.ui.events, [])  # the model picks one: no pill, no card

    def test_several_matches_narrowed_by_the_project(self):
        self.use_items()
        self.client.items.append(entry("t-a005", "Servo tester", project="fifi"))
        self.view.run("done", query="servo", project="fifi")
        self.assertEqual(self.client.calls[-1], ("item", "t-a005", "done", {}))

    def test_no_match_says_so(self):
        self.use_items()
        for action, extra in (("done", {}), ("change", {"due": "2026-12-05"}), ("delete", {})):
            out = json.loads(self.view.run(action, query="networks homework", **extra))
            self.assertEqual(out, {"error": "no open item matches 'networks homework'"})
        self.assertFalse([c for c in self.client.calls if c[0] == "item"])

    def test_neither_id_nor_query(self):
        self.assertEqual(json.loads(self.view.run("done")),
                         {"error": "done needs an id or query words"})

    def test_an_id_copied_with_its_hash_from_the_agenda(self):
        self.view.run("done", id="#t-1111")
        self.assertEqual(self.client.calls[-1], ("item", "t-1111", "done", {}))

    def test_an_id_wins_over_the_query(self):
        self.use_items()
        self.view.run("done", id="t-a002", query="servo")
        self.assertEqual(self.client.calls[-1], ("item", "t-a002", "done", {}))

    def test_query_with_the_desk_unreachable(self):
        self.client.agenda_result = None
        self.assertEqual(json.loads(self.view.run("done", query="servo")), json.loads(UNREACHABLE))
        self.assertEqual(self.ui.events, [("error", "the desk is unreachable right now")])

    # -- outages show a desk_error pill; bad input goes to the model only --------------

    def test_add_outage_sends_a_desk_error(self):
        self.client.add_result = json.loads(UNREACHABLE)
        self.view.add(kind="task", text="x")
        self.assertEqual(self.ui.events, [("error", "the desk is unreachable right now")])
        self.ui.events.clear()
        self.client.add_result = {"error": "saving to the desk failed: disk full", "status": 500}
        self.view.add(kind="task", text="x")
        self.assertEqual(self.ui.events, [("error", "saving to the desk failed: disk full")])

    def test_run_outages_send_a_desk_error(self):
        self.client.item_result = None
        self.view.run("done", id="t-1")
        self.client.agenda_result = None
        self.view.run("agenda")
        self.client.item_result = {"error": "saving to the desk failed", "status": 500}
        out = json.loads(self.view.run("delete", id="t-1"))
        self.assertEqual(out["error"], "saving to the desk failed")
        self.assertEqual(self.ui.events, [("error", "the desk is unreachable right now")] * 2
                         + [("error", "saving to the desk failed")])

    def test_bad_input_goes_to_the_model_only(self):
        self.client.add_result = {"error": "due/remind must be YYYY-MM-DD or YYYY-MM-DD HH:MM"}
        self.view.add(kind="task", text="x", due="soon")
        self.client.item_result = {"error": "no item t-9"}
        self.view.run("done", id="t-9")
        self.client.agenda_result = {"error": "no project 'zzz'"}
        self.view.run("agenda", project="zzz")
        self.assertEqual(self.ui.events, [])

    def test_run_search_read_pass_through_and_unknown_action(self):
        self.assertEqual(self.view.run("search", query="q"), '{"hits": []}')
        self.assertEqual(self.view.run("read", project="dummy", part="spec"), '{"text": "x"}')
        self.assertEqual(json.loads(self.view.run("fly")), {"error": "unknown desk action fly"})

    def test_click_failure_shows_error_and_resends_the_card(self):
        self.view.run("agenda")
        self.ui.events.clear()
        self.client.item_result = {"error": "no item t-ffff"}
        self.view.clicked_done("t-ffff")
        self.view._drain()
        self.assertEqual(self.ui.events[0], ("error", "no item t-ffff"))
        self.assertEqual(self.ui.events[1][0], "card")

    def test_clicked_done_and_undone_send_pills(self):
        self.view.run("agenda")
        self.ui.events.clear()
        self.client.item_result = {"item": {}, "commit": "c5", "summary": "Reopened: buy tape"}
        self.view.clicked_undone("t-1111")
        self.view._drain()
        self.assertEqual(self.ui.events[0], ("pill", "undone", "Reopened: buy tape", "c5"))
        self.assertEqual(self.ui.events[1][0], "card")

    def test_open_without_a_part_shows_the_overview(self):
        self.client.spec_sections = [
            {"name": "", "lines": [{"key": "Wrist servo", "value": "MG996R"},
                                   {"key": "About", "value": "A robot arm that hands me tools"},
                                   {"key": "", "value": "PETG gripper"}]},
            {"name": "Software", "lines": [{"key": "a", "value": "1"}, {"key": "b", "value": "2"},
                                           {"key": "c", "value": "3"}]}]
        self.client.items = [entry("t-%d" % n, "task %d" % n, project="dummy", label="Fri")
                             for n in range(5)] + [entry("t-9", "elsewhere")]
        self.client.journal_days = [{"date": "2026-12-03", "entries": ["one", "two", "three"]},
                                    {"date": "2026-12-01", "entries": ["old"]}]
        out = json.loads(self.view.run("open", project="dummy"))
        self.assertEqual((out["shown"], out["part"]), ("dummy", "overview"))
        card = self.ui.cards()[-1]
        self.assertEqual((card["view"], card["part"], card["title"]), ("project", "overview", "DUMMY"))
        self.assertEqual(card["about"], "A robot arm that hands me tools")
        self.assertEqual([l["value"] for l in card["sections"][0]["lines"]],
                         ["MG996R", "PETG gripper", "1", "2"])  # the about line isn't repeated
        self.assertEqual([i["text"] for i in card["items"]], ["task 0", "task 1", "task 2"])
        self.assertEqual((card["more"], card["open"], card["changed"]), (2, 5, "2026-12-03"))
        self.assertTrue(all(set(i) <= {"id", "text", "kind", "label", "prio", "overdue", "project"}
                            and i["project"] is None for i in card["items"]))
        self.assertEqual(card["days"], [{"date": "2026-12-03", "entries": ["two", "three"]}])

    def test_an_overview_without_about_tasks_or_journal(self):
        self.client.spec_sections = []
        self.client.items = []
        self.client.journal_result = {"error": "boom", "status": 500}
        self.view.run("open", project="dummy")
        card = self.ui.cards()[-1]
        self.assertEqual((card["about"], card["sections"], card["items"], card["days"],
                          card["open"], card["more"]), ("", [], [], [], 0, 0))

    def test_an_overview_whose_spec_fails_is_an_error(self):
        self.client.view_result = {"error": "no project 'nope'", "status": 404}
        out = json.loads(self.view.run("open", project="nope"))
        self.assertEqual(out["error"], "no project 'nope'")
        self.assertEqual(self.ui.cards(), [])

    def test_reading_the_overview_reads_the_spec(self):
        calls = []
        self.client.read = lambda project, part: calls.append((project, part)) or '{"text": "x"}'
        self.view.run("read", project="dummy", part="overview")
        self.assertEqual(calls, [("dummy", "spec")])

    def test_a_read_without_a_part_says_it_is_only_the_spec(self):
        calls = []
        self.client.read = lambda project, part: calls.append(part) or '{"text": "x"}'
        only = ("This is only the spec. The journal, notes and tasks are separate parts: read "
                "them before saying something isn't there.")
        for args in ({}, {"part": "overview"}):
            with self.subTest(args):
                self.assertEqual(json.loads(self.view.run("read", project="dummy", **args)),
                                 {"text": "x", "only": only})
        for part in ("spec", "journal", "notes", "tasks"):
            with self.subTest(part):
                self.assertEqual(json.loads(self.view.run("read", project="dummy", part=part)),
                                 {"text": "x"})
        self.assertEqual(calls, ["spec", "spec", "spec", "journal", "notes", "tasks"])

    def test_a_failed_read_has_no_only_line(self):
        for answer in ('{"error": "no project \'nope\'", "status": 404}', "not json"):
            with self.subTest(answer):
                self.client.read = lambda project, part: answer
                self.assertEqual(self.view.run("read", project="nope"), answer)

    def test_the_back_button_shows_the_projects(self):
        self.view.run("open", project="dummy", part="journal")
        self.view.clicked_projects()
        self.view._drain()
        card = self.ui.cards()[-1]
        self.assertEqual(card["view"], "projects")
        self.assertEqual([p["slug"] for p in card["projects"]], ["dummy", "appy"])
        # a refresh now keeps the projects, and the next project opens on its overview
        self.view._refresh_open()
        self.assertEqual(self.ui.cards()[-1]["view"], "projects")
        self.view.clicked_open("appy", "")
        self.view._drain()
        self.assertEqual(self.ui.cards()[-1]["part"], "overview")

    def test_a_failed_back_click_shows_an_error_and_keeps_the_card(self):
        self.view.run("open", project="dummy")
        shown = self.ui.cards()[-1]
        self.client.projects = lambda: None
        self.view.clicked_projects()
        self.view._drain()
        self.assertIn(("error", UNREACHABLE_TEXT), self.ui.events)
        self.assertEqual(self.ui.cards()[-1], shown)

    def test_delete_project_shows_a_pill_and_the_projects(self):
        self.view.run("open", project="dummy")
        self.client.view_result = {"error": "no project 'dummy'", "status": 404}  # it's gone
        self.client.projects_list = [p for p in self.client.projects_list if p["slug"] != "dummy"]
        out = json.loads(self.view.run("delete_project", project="dummy"))
        self.assertEqual((out["deleted"], out["title"], out["open_items_with_it"]), ("dummy", "DUMMY", 1))
        self.assertIn(("pill", "delete", "Deleted the project DUMMY", "c7"), self.ui.events)
        self.assertEqual(self.ui.about[-1]["what"], "project")
        self.assertEqual(self.ui.about[-1]["detail"], "DUMMY")
        self.assertEqual(self.seen[-1], self.client.projects_list)
        card = self.ui.cards()[-1]
        self.assertEqual((card["view"], [p["slug"] for p in card["projects"]]), ("projects", ["appy"]))

    def test_delete_project_errors(self):
        self.assertIn("needs project", json.loads(self.view.run("delete_project"))["error"])
        self.client.delete_result = {"error": "no project 'nope'", "status": 404}
        out = json.loads(self.view.run("delete_project", project="nope"))
        self.assertEqual(out["error"], "no project 'nope'")
        self.client.delete_result = None
        self.assertEqual(json.loads(self.view.run("delete_project", project="x"))["error"],
                         UNREACHABLE_TEXT)
        self.assertFalse([e for e in self.ui.events if e[0] == "pill"])

    def test_remove_spec_shows_a_pill_and_refreshes_the_spec(self):
        self.view.run("open", project="dummy", part="spec")
        before = len(self.ui.cards())
        out = json.loads(self.view.run("remove_spec", project="dummy", text="Power"))
        self.assertEqual(out, {"ok": True, "project": "dummy", "removed": ["Power: 6 V"]})
        self.assertIn(("remove_spec", "dummy", "Power"), self.client.calls)
        self.assertIn(("pill", "delete", "Removed from DUMMY's spec: Power: 6 V", "c8"), self.ui.events)
        self.assertEqual((self.ui.about[-1]["what"], self.ui.about[-1]["detail"]), ("spec", "Power: 6 V"))
        self.assertEqual(len(self.ui.cards()), before + 1)  # the open spec re-sent

    def test_remove_spec_errors(self):
        for args in ({}, {"project": "dummy"}, {"project": "dummy", "text": "  "}):
            with self.subTest(args):
                self.assertIn("needs project and text", json.loads(self.view.run("remove_spec", **args))["error"])
        self.client.remove_result = {"error": "no spec line 'x' in DUMMY", "status": 404}
        self.assertEqual(json.loads(self.view.run("remove_spec", project="dummy", text="x"))["error"],
                         "no spec line 'x' in DUMMY")
        self.assertFalse([e for e in self.ui.events if e[0] == "pill"])

    def test_a_change_to_a_spec_line_updates_the_spec(self):
        # live 11 Dec: four `change` calls for "Version: jv4.3.4" on Appy's spec, all failing
        for args in ({"id": "jv4.3.3", "project": "appy", "text": "Version: jv4.3.4"},
                     {"project": "appy", "text": "Version: jv4.3.4"},
                     {"query": "Version: jv4.3.3", "project": "appy", "text": "Version: jv4.3.4"}):
            with self.subTest(args):
                self.client.calls.clear()
                out = json.loads(self.view.run("change", **args))
                self.assertEqual(out["kind"], "task")  # (the fake's add answer, passed on)
                self.assertEqual(self.client.calls[-1], ("add", {"kind": "spec", "project": "appy",
                                                                 "text": "Version: jv4.3.4"}))
                self.assertFalse([c for c in self.client.calls if c[0] == "item"])

    def test_a_spec_change_without_a_project_uses_the_open_one(self):
        self.view.run("open", project="appy", part="spec")
        self.client.calls.clear()
        self.view.run("change", query="Version: jv4.3.3", text="Version: jv4.3.4")
        self.assertIn(("add", {"kind": "spec", "project": "appy", "text": "Version: jv4.3.4"}),
                      self.client.calls)

    def test_a_spec_change_with_no_project_at_all_says_how(self):
        out = json.loads(self.view.run("change", query="Version: jv4.3.3", text="Version: jv4.3.4"))
        self.assertIn("desk_add kind spec", out["error"])
        self.assertFalse([c for c in self.client.calls if c[0] in ("add", "item")])

    def test_a_change_to_an_item_stays_an_item_change(self):
        out = json.loads(self.view.run("change", id="t-1111", text="Buy: tape and glue"))
        self.assertTrue(out["ok"])
        self.assertEqual([c[:3] for c in self.client.calls if c[0] == "item"],
                         [("item", "t-1111", "change")])
        out = json.loads(self.view.run("change", query="buy tape", text="buy: tape"))
        self.assertTrue(out["ok"])  # the query found the item: its text changes
        self.assertFalse([c for c in self.client.calls if c[0] == "add"])

    def test_the_spec_tab_leaves_the_description_to_the_overview(self):
        # Tudor, 11 Dec: the description lives in the overview only
        self.client.spec_sections = [
            {"name": "", "lines": [{"key": "Description", "value": "A rover"},
                                   {"key": "Wheels", "value": "4"}]},
            {"name": "Old", "lines": [{"key": "about", "value": "older words"}]},
            {"name": "Power", "lines": [{"key": "Battery", "value": "2S"}]}]
        self.view.run("open", project="fifi", part="spec")
        card = self.ui.cards()[-1]
        self.assertEqual(card["sections"], [{"name": "", "lines": [{"key": "Wheels", "value": "4"}]},
                                            {"name": "Power", "lines": [{"key": "Battery", "value": "2S"}]}])
        self.view.run("open", project="fifi")
        self.assertEqual(self.ui.cards()[-1]["about"], "A rover")

    def test_opening_general_shows_its_to_do_list(self):
        # live 11 Dec: General opened as a project: "open_items": 0 (it isn't in the projects
        # list), so Appy said it was empty; and its overview/spec/journal tabs can't load
        self.client.items = [entry("t-1111", "buy tape", label="today"), entry("t-3333", "homework"),
                             entry("t-2222", "flash firmware", project="dummy")]
        for part in (None, "tasks", "overview", "spec", "journal"):
            with self.subTest(part):
                self.client.calls.clear()
                out = json.loads(self.view.run("open", project="General", part=part))
                self.assertEqual((out["shown"], out["total"]), ("agenda", 2))
                self.assertEqual(out["items"], ["buy tape (today) #t-1111", "homework #t-3333"])
                card = self.ui.cards()[-1]
                self.assertEqual((card["view"], card["title"]), ("agenda", "General"))
                self.assertEqual([i["text"] for i in card["items"]], ["buy tape", "homework"])
                self.assertIn(("agenda", "general"), self.client.calls)
        self.view.run("open", project="general", part="notes")  # notes: General has those
        self.assertEqual((self.ui.cards()[-1]["view"], self.ui.cards()[-1]["part"]), ("project", "notes"))
        self.view.clicked_open("general", "tasks")  # its tasks tab, clicked
        self.view._drain()
        self.assertEqual(self.ui.cards()[-1]["view"], "agenda")

    def test_a_tasks_tab_tells_the_model_what_is_on_it(self):
        self.client.view_result = {"slug": "dummy", "title": "DUMMY", "part": "tasks", "more": 0,
                                   "items": [entry("t-2222", "flash firmware", project="dummy", label="Fri"),
                                             entry("t-4444", "oil the base", project="dummy")]}
        out = json.loads(self.view.run("open", project="dummy", part="tasks"))
        self.assertEqual(out["open_items"], 2)  # what the card shows, not the projects list's 1
        self.assertEqual(out["items"], ["flash firmware (Fri) #t-2222", "oil the base #t-4444"])

    def test_open_spec_names_the_keys_on_the_card(self):
        self.assertIsNone(self.view.open_spec())
        self.client.spec_sections = [{"name": "", "lines": [{"key": "Version", "value": "jv4.3.3"},
                                                            {"key": "", "value": "PETG"}]},
                                     {"name": "Brain", "lines": [{"key": "Model", "value": "Gemma"}]}]
        self.view.run("open", project="appy", part="spec")
        self.assertEqual(self.view.open_spec(), ("appy", ["Version", "Model"]))
        self.client.spec_sections = [{"name": "", "lines": [{"key": "About", "value": "me"},
                                                            {"key": "Version", "value": "jv4.3.3"}]}]
        self.view.run("open", project="appy")  # the overview: its facts, and its about line
        self.assertEqual(self.view.open_spec(), ("appy", ["About", "Version"]))
        self.view.run("open", project="appy", part="journal")
        self.assertIsNone(self.view.open_spec())
        self.view.run("open", project="appy", part="spec")
        self.view.run("close")
        self.assertIsNone(self.view.open_spec())

    def test_clicked_open_switches_to_the_project_view(self):
        self.view.clicked_open("dummy", "journal")
        self.view._drain()
        card = self.ui.cards()[-1]
        self.assertEqual((card["view"], card["slug"], card["part"]), ("project", "dummy", "journal"))
        self.assertTrue(self.view.is_open())

    def test_a_tab_click_doesnt_refetch_the_projects(self):
        # seen live: every tab switch waited on /desk/projects (a git log on the Mac)
        self.view.run("open", project="dummy")
        self.client.calls.clear()
        fetched = self.client.project_fetches
        self.view.clicked_open("dummy", "journal")
        self.view._drain()
        self.assertEqual(self.client.calls, [("view", "dummy", "journal")])
        self.assertEqual(self.client.project_fetches, fetched)
        self.assertEqual(self.ui.cards()[-1]["title"], "DUMMY")

    def test_rename_shows_a_pill_and_follows_the_open_project(self):
        self.client.projects_list = [{"slug": "dummy-tech", "title": "Dummy tech", "open": 0}]
        self.view.run("open", project="dummy-tech")
        self.client.projects_list = [{"slug": "dummy", "title": "Dummy", "open": 0}]
        out = json.loads(self.view.run("rename", project="dummy-tech", text="Dummy"))
        self.assertEqual(out, {"renamed": "dummy-tech", "to": "dummy", "title": "Dummy"})
        self.assertIn(("pill", "change", "Renamed Dummy tech → Dummy", "c9"), self.ui.events)
        self.assertEqual(self.ui.cards()[-1]["slug"], "dummy")
        self.assertEqual(self.seen[-1], self.client.projects_list)

    def test_a_rename_with_no_commit_shows_no_pill(self):
        self.client.rename_result = {**self.client.rename_result, "commit": None}
        self.view.run("rename", project="dummy-tech", text="Dummy")
        self.assertFalse([e for e in self.ui.events if e[0] == "pill"])

    def test_rename_follows_a_filtered_agenda(self):
        self.client.rename_result = {**self.client.rename_result, "was": "dummy"}
        self.view.run("agenda", project="dummy")
        self.view.run("rename", project="dummy", text="Dummy")
        self.assertEqual(self.view._filter, "dummy")
        self.client.rename_result = {**self.client.rename_result, "was": "dummy",
                                     "project": "dummy-arm"}
        self.view.run("rename", project="dummy", text="Dummy arm")
        self.assertEqual(self.view._filter, "dummy-arm")

    def test_an_open_project_that_is_gone_shows_the_projects(self):
        self.view.run("open", project="dummy")
        self.client.view_result = {"error": "no project 'dummy'", "status": 404}
        self.view._refresh_open()
        self.assertEqual(self.ui.cards()[-1]["view"], "projects")

    def test_a_pill_says_what_changed(self):
        # Tudor: the pill's title and its unfolded line said the same thing ("Filed under
        # Fifi"); the overlay counts changes from `what` and unfolds into `detail`
        self.view.add(kind="task", text="buy tape", project="dummy", due="fri")
        self.client.add_result = {**self.client.add_result, "summary": "Filed under DUMMY · due Fri"}
        self.view.add(kind="task", text="buy tape", project="dummy", due="fri")
        self.client.add_result = {**self.client.add_result, "project": None, "title": "General",
                                  "summary": "Filed under General"}
        self.view.add(kind="task", text="call mom")
        self.client.add_result = {**self.client.add_result, "kind": "spec", "created_project": True,
                                  "project": "lumen", "title": "Lumen", "summary": "Spec: Lumen · A, B"}
        self.view.add(kind="spec", text="LED: warm\nPSU: 12 V", project="lumen")
        self.assertEqual(self.ui.about, [
            {"what": "task", "detail": "DUMMY: Buy tape", "new_project": ""},
            {"what": "task", "detail": "DUMMY: Buy tape · due Fri", "new_project": ""},
            {"what": "task", "detail": "Call mom", "new_project": ""},
            {"what": "spec", "detail": "Lumen: LED: warm; PSU: 12 V", "new_project": "Lumen"}])

    def test_item_and_rename_pills_say_what_changed(self):
        self.view.run("done", id="t-1111")
        self.view.run("rename", project="dummy-tech", text="Dummy")
        self.assertEqual(self.ui.about, [
            {"what": "task", "detail": "buy tape"},
            {"what": "project", "detail": "Dummy tech → Dummy"}])

    def test_rename_errors(self):
        self.assertIn("error", json.loads(self.view.run("rename", project="dummy")))
        self.client.rename_result = {"error": "there's already a project 'dummy'"}
        self.assertIn("already", json.loads(self.view.run("rename", project="fifi", text="Dummy"))["error"])
        self.client.rename_result = None
        self.assertIn("error", json.loads(self.view.run("rename", project="fifi", text="x")))

    def test_undo_with_commits_newest_first_stops_at_first_error(self):
        self.view.run("agenda")
        self.ui.events.clear()
        self.client.undo_results = [{"undone": "desk: done t-1: x", "commit": "u1"},
                                    {"error": "newer change"}]
        self.view.undo(["c3", "c2", "c1"])
        self.view._drain()
        self.assertEqual([c for c in self.client.calls if c[0] == "undo"],
                         [("undo", "c3"), ("undo", "c2")])
        self.assertEqual(self.ui.events[0], ("pill", "undo", "Undid: done t-1: x", "u1"))
        self.assertEqual(self.ui.events[1][0], "error")
        self.assertEqual(self.ui.events[-1][0], "card")

    def test_undo_refreshes_the_projects(self):
        # an undone project creation must leave the cache (and the forced-call matcher)
        self.client.undo_results = [{"undone": "desk: task newone: x", "commit": "u9"}]
        self.client.projects_list = [{"slug": "dummy", "title": "DUMMY", "open": 1, "changed": ""}]
        self.view.undo(None)
        self.view._drain()
        self.assertEqual(self.seen, [self.client.projects_list])
        self.assertEqual([p["slug"] for p in self.view.projects()], ["dummy"])

    def test_plain_undo(self):
        self.client.undo_results = [{"undone": "desk: add task: x", "commit": "u9"}]
        self.view.undo(None)
        self.view._drain()
        self.assertEqual(self.client.calls[-1], ("undo", None))
        self.assertEqual(self.ui.events[0], ("pill", "undo", "Undid: add task: x", "u9"))

    def test_worker_thread_runs_jobs(self):
        self.view.start()
        try:
            self.view.clicked_open("dummy", "spec")
            self.view.stop()  # joins after the queued job
        finally:
            self.view.stop()
        self.assertEqual(self.ui.cards()[-1]["slug"], "dummy")


TODAY = date(2026, 12, 20)


def journal(*days):
    """A journal as /desk/read gives it: newest day first, and each day's newest entry first."""
    return "\n".join(line for day, *entries in days
                     for line in [f"## 2026-12-{day:02d}", *("- " + e for e in entries)])


class JournalClient:
    def __init__(self, journals, changed="2026-12-19"):
        self.listed = [{"slug": s, "title": s.title(), "changed": changed} for s in journals]
        self.journals, self.read_of = journals, []

    def projects(self):
        return self.listed

    def read(self, project, part):
        self.read_of.append((project, part))
        text = self.journals[project]
        if isinstance(text, dict):  # an error
            return json.dumps(text)
        return json.dumps({"project": project, "part": part, "text": text, "more": 0})


class NewsTests(unittest.TestCase):
    def news(self, client):
        view = DeskView(client, FakeUi())
        view.refresh_projects()
        return view.news(TODAY)

    def test_the_two_newest_entries(self):
        client = JournalClient({"arm": journal((13, "Pump replaced."), (12, "Hose cut."),
                                               (10, "Base bolted."), (1, "Box opened."))})
        self.assertEqual(self.news(client), {"arm": ["13 Dec: Pump replaced.", "12 Dec: Hose cut."]})
        self.assertEqual(client.read_of, [("arm", "journal")])

    def test_fourteen_days_is_in_and_fifteen_is_out(self):
        client = JournalClient({"arm": journal((6, "Just in.")), "cart": journal((5, "Too old."))})
        self.assertEqual(self.news(client), {"arm": ["6 Dec: Just in."]})

    def test_spec_lines_and_bad_headings_are_skipped(self):
        client = JournalClient({"arm": "## 2026-12-19\n- spec: Pump: 6 V\n- Spec: Hose: 4 mm\n"
                                       "- Primed.\n## someday\n- Undated."})
        self.assertEqual(self.news(client), {"arm": ["19 Dec: Primed."]})

    def test_a_long_entry_is_cut_to_160(self):
        client = JournalClient({"arm": journal((19, "word " * 60), (18, "x" * 160))})
        long, exact = (line.split(": ", 1)[1] for line in self.news(client)["arm"])
        self.assertEqual(len(long), 160)
        self.assertTrue(long.startswith("word word") and long.endswith("…"))
        self.assertEqual(exact, "x" * 160)

    def test_only_projects_changed_in_the_last_fourteen_days_are_read(self):
        client = JournalClient({s: journal((19, "Primed.")) for s in ("old", "edge", "blank", "odd")})
        for project, changed in zip(client.listed, ("2026-12-05", "2026-12-06", "", "lately")):
            project["changed"] = changed
        del client.listed[2]["changed"]
        self.assertEqual(sorted(self.news(client)), ["blank", "edge", "odd"])
        self.assertNotIn(("old", "journal"), client.read_of)

    def test_errors_mean_no_news(self):
        gone = {"error": "no such project", "status": 404}
        client = JournalClient({"a": gone, "b": journal((19, "Primed."))})
        self.assertEqual(self.news(client), {"b": ["19 Dec: Primed."]})
        client = JournalClient({"a": gone, "b": gone})
        self.assertEqual(self.news(client), {})

    def test_the_first_outage_stops_the_reads(self):
        for down in (json.loads(UNREACHABLE), {"error": "boom", "status": 500}):
            client = JournalClient({"a": journal((19, "Primed.")), "b": down,
                                    "c": journal((19, "Never read."))})
            self.assertEqual(self.news(client), {"a": ["19 Dec: Primed."]})
            self.assertEqual([slug for slug, _ in client.read_of], ["a", "b"])

    def test_no_project_list_no_reads(self):
        down = DeskClient(httpx.Client(base_url="http://127.0.0.1:9", timeout=0.5), "x")
        capture_stdout(self)
        self.assertEqual(self.news(down), {})

    def test_the_later_entry_of_a_day_is_the_newer_one(self):
        capture_stdout(self)  # the service logs each call
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        desk = Desk(root / "desk").open()
        (root / "desk/projects/arm").mkdir(parents=True)
        (root / "desk/projects/arm/journal.md").write_text(
            "# Arm\n\n## 2026-12-18\n- Older day.\n\n## 2026-12-19\n- First.\n- Second.\n"
            "- Third.\n", encoding="utf-8")
        app = create_app(Vault(root / "vault").open(), "t", desk=desk)
        client = DeskClient(TestClient(app, headers={"Authorization": "Bearer t"}), "x")
        self.assertEqual(self.news(client), {"arm": ["19 Dec: Third.", "19 Dec: Second."]})


if __name__ == "__main__":
    unittest.main()
