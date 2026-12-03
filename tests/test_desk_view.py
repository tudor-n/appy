import json
import unittest

from desk_client import UNREACHABLE
from desk_view import DeskView


def entry(id, text, project=None, label="", prio="normal", overdue=False):
    return {"id": id, "text": text, "kind": "task", "label": label, "prio": prio,
            "overdue": overdue, "project": project, "due": None, "remind": None}


class FakeUi:
    def __init__(self):
        self.events = []

    def desk_card(self, payload):
        self.events.append(("card", payload))

    def desk_card_close(self):
        self.events.append(("close",))

    def desk_committed(self, kind, summary, commit=""):
        self.events.append(("pill", kind, summary, commit))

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
        self.item_result = {"item": {}, "commit": "c1", "summary": "Done: buy tape"}
        self.add_result = {"id": "t-3333", "kind": "task", "commit": "c2",
                           "summary": "Filed under DUMMY", "created_project": False}
        self.undo_results = []
        self.calls = []

    def agenda(self, project=None):
        self.calls.append(("agenda", project))
        if self.agenda_result is None:
            return None
        if isinstance(self.agenda_result, dict):
            return self.agenda_result
        items = [i for i in self.items if project in (None, i["project"])]
        return {"items": items, "total": len(items)}

    def projects(self):
        return self.projects_list

    def view(self, project, part):
        self.calls.append(("view", project, part))
        return {"slug": project, "title": project.upper(), "part": part,
                "sections": [{"name": "Hardware", "lines": ["a: b"]}]}

    def item(self, id, action, **fields):
        self.calls.append(("item", id, action, fields))
        return self.item_result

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
        self.assertEqual(out["items"], ["buy tape (today)", "flash firmware (Fri)"])
        card = self.ui.cards()[0]
        self.assertEqual((card["view"], card["title"], card["more"]), ("agenda", "TO DO", 0))
        # mixed list: the project title, or null for general
        self.assertEqual([i["project"] for i in card["items"]], [None, "DUMMY"])
        self.assertTrue(self.view.is_open())
        self.assertEqual(json.loads(self.view.run("close")), {"card": "closed"})
        self.assertEqual(self.ui.events[-1], ("close",))
        self.assertFalse(self.view.is_open())

    def test_card_items_say_whether_they_are_reminders(self):
        reminder = dict(entry("r-1111", "call the dentist", label="10:00"), kind="reminder")
        self.client.items = [reminder, entry("t-2222", "buy tape")]
        self.view.run("agenda")
        card = self.ui.cards()[0]
        self.assertEqual([i["kind"] for i in card["items"]], ["reminder", "task"])

    def test_agenda_caps_at_six_and_counts_more(self):
        self.client.items = [entry("t-%04d" % n, "item %d" % n) for n in range(9)]
        out = json.loads(self.view.run("agenda"))
        card = self.ui.cards()[0]
        self.assertEqual(len(card["items"]), 6)
        self.assertEqual(card["more"], 3)
        self.assertEqual(len(out["items"]), 8)
        self.assertEqual(out["total"], 9)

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

    def test_clicked_open_switches_to_the_project_view(self):
        self.view.clicked_open("dummy", "journal")
        self.view._drain()
        card = self.ui.cards()[-1]
        self.assertEqual((card["view"], card["slug"], card["part"]), ("project", "dummy", "journal"))
        self.assertTrue(self.view.is_open())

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


if __name__ == "__main__":
    unittest.main()
