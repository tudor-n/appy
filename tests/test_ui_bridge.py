import threading
import unittest

from fastapi.testclient import TestClient

from ui_bridge import UiBridge


def receive(ws, timeout: float = 2.0) -> dict:
    """ws.receive_json() that fails instead of hanging when nothing arrives."""
    box = []
    t = threading.Thread(target=lambda: box.append(ws.receive_json()), daemon=True)
    t.start()
    t.join(timeout)
    if not box:
        raise AssertionError("no message from the bridge")
    return box[0]


class UiBridgeTests(unittest.TestCase):
    def test_late_client_gets_the_current_status(self):
        # "booting" is sent while the overlay is usually still reconnecting; a client
        # that connects afterwards must still see it
        bridge = UiBridge(get_effort=lambda: "none")
        bridge.status("booting")
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            first, second = receive(ws), receive(ws)
        self.assertEqual(first, {"type": "effort", "value": "none"})
        self.assertEqual(second, {"type": "status", "state": "booting", "label": "booting"})

    def test_client_gets_the_mode_on_connect(self):
        bridge = UiBridge(get_mode=lambda: "focus")
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            self.assertEqual(receive(ws), {"type": "mode", "value": "focus"})

    def test_mode_is_sent(self):
        bridge = UiBridge()
        sent = []
        bridge.emit = sent.append
        bridge.mode("banter")
        self.assertEqual(sent, [{"type": "mode", "value": "banter"}])

    def test_a_tablet_note_is_sent(self):
        bridge = UiBridge()
        sent = []
        bridge.emit = sent.append
        bridge.note("n-1", "M3 x 12\nfour", "14:02")
        self.assertEqual(sent, [{"type": "note", "id": "n-1", "text": "M3 x 12\nfour", "at": "14:02"}])

    def test_replays_only_the_latest_status(self):
        bridge = UiBridge()
        bridge.status("booting")
        bridge.status("idle")
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            self.assertEqual(receive(ws)["state"], "idle")

    def test_no_status_yet_sends_nothing_extra(self):
        bridge = UiBridge(get_effort=lambda: "low")
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            self.assertEqual(receive(ws), {"type": "effort", "value": "low"})
            ws.send_json({"type": "user_text", "text": "  "})  # nothing else queued

    def test_compact_message_calls_on_compact(self):
        calls = []
        bridge = UiBridge(on_compact=lambda: calls.append("compact"))
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            ws.send_json({"type": "compact"})
            ws.send_json({"type": "user_text", "text": "  "})  # ignored; flushes the first
        self.assertEqual(calls, ["compact"])

    def test_late_client_gets_proposals(self):
        bridge = UiBridge()
        bridge.memory_proposals([{"slug": "bench"}])
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            self.assertEqual(receive(ws), {"type": "memory_proposals", "items": [{"slug": "bench"}]})

    def test_memory_committed_is_sent(self):
        bridge = UiBridge()
        sent = []
        bridge.emit = sent.append
        bridge.memory_committed("approved", "added the HUD")
        bridge.memory_committed("approved", "added the HUD", ["The HUD runs on a Pi."], ["old"], "abc")
        self.assertEqual(sent, [
            {"type": "memory_committed", "kind": "approved", "summary": "added the HUD",
             "facts": [], "dropped": [], "commit": ""},
            {"type": "memory_committed", "kind": "approved", "summary": "added the HUD",
             "facts": ["The HUD runs on a Pi."], "dropped": ["old"], "commit": "abc"}])

    def test_memory_decision_and_undo_reach_callbacks(self):
        calls = []
        bridge = UiBridge(on_memory_decision=lambda *a: calls.append(a),
                          on_memory_undo=lambda commits: calls.append("undo"))
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            ws.send_json({"type": "memory_decision", "slug": "bench", "decision": "accept"})
            ws.send_json({"type": "memory_decision", "slug": "bench", "decision": "edit", "text": "# B\n"})
            ws.send_json({"type": "memory_undo"})
            ws.send_json({"type": "user_text", "text": "  "})  # flushes
        self.assertEqual(calls, [("bench", "accept", None, None), ("bench", "edit", "# B\n", None), "undo"])

    def test_edit_decision_carries_before(self):
        calls = []
        bridge = UiBridge(on_memory_decision=lambda *a: calls.append(a))
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            ws.send_json({"type": "memory_decision", "slug": "bench", "decision": "edit",
                          "text": "# B\n", "before": "# A\n"})
            ws.send_json({"type": "user_text", "text": "  "})
        self.assertEqual(calls, [("bench", "edit", "# B\n", "# A\n")])

    def test_bad_decisions_ignored(self):
        calls = []
        bridge = UiBridge(on_memory_decision=lambda *a: calls.append(a))
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            for bad in ({"slug": "bench", "decision": "maybe"}, {"decision": "accept"},
                        {"slug": "", "decision": "accept"}, {"slug": "bench", "decision": "edit"},
                        {"slug": "bench", "decision": "edit", "text": "   "}):
                ws.send_json({"type": "memory_decision", **bad})
            ws.send_json({"type": "user_text", "text": "  "})
        self.assertEqual(calls, [])


    def test_memory_undo_carries_commits(self):
        calls = []
        bridge = UiBridge(on_memory_undo=calls.append)
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            ws.send_json({"type": "memory_undo"})
            ws.send_json({"type": "memory_undo", "commits": ["c3", "c2"]})
            ws.send_json({"type": "memory_undo", "commits": "c3"})  # malformed: ignored
            ws.send_json({"type": "memory_undo", "commits": [3]})
            ws.send_json({"type": "user_text", "text": "  "})
        self.assertEqual(calls, [None, ["c3", "c2"]])

    def test_desk_clicks_reach_callbacks(self):
        calls = []
        bridge = UiBridge(on_desk_done=lambda i: calls.append(("done", i)),
                          on_desk_undone=lambda i: calls.append(("undone", i)),
                          on_desk_open=lambda s, p: calls.append(("open", s, p)),
                          on_desk_projects=lambda: calls.append(("projects",)),
                          on_desk_undo=lambda c: calls.append(("undo", c)))
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            ws.send_json({"type": "desk_done", "id": "t-aaaa"})
            ws.send_json({"type": "desk_undone", "id": "t-aaaa"})
            ws.send_json({"type": "desk_done"})  # malformed: ignored
            ws.send_json({"type": "desk_open", "slug": "dummy", "part": "journal"})
            ws.send_json({"type": "desk_open", "slug": "dummy"})
            ws.send_json({"type": "desk_projects"})
            ws.send_json({"type": "desk_undo"})
            ws.send_json({"type": "desk_undo", "commits": ["c2", "c1"]})
            ws.send_json({"type": "desk_undo", "commits": [3]})
            ws.send_json({"type": "user_text", "text": "  "})
        self.assertEqual(calls, [("done", "t-aaaa"), ("undone", "t-aaaa"),
                                 ("open", "dummy", "journal"), ("open", "dummy", "overview"),
                                 ("projects",),
                                 ("undo", None), ("undo", ["c2", "c1"])])

    def test_desk_card_is_replayed_until_closed(self):
        bridge = UiBridge()
        bridge.desk_card({"view": "agenda", "title": "TO DO", "items": [], "more": 0})
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            self.assertEqual(receive(ws), {"type": "widget", "widget": "desk",
                                           "view": "agenda", "title": "TO DO",
                                           "items": [], "more": 0})
        sent = []
        bridge.emit = sent.append
        bridge.desk_card_close()
        self.assertEqual(sent, [{"type": "desk_card_close"}])
        self.assertIsNone(bridge.last_desk)
        with TestClient(bridge.app).websocket_connect("/ws") as ws:  # the closed state is
            self.assertEqual(receive(ws), {"type": "desk_card_close"})

    def test_a_new_brain_closes_a_desk_card_left_by_the_last_run(self):
        # the overlay outlives the brain: a card it still shows must not linger
        bridge = UiBridge(get_mode=lambda: "banter")
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            self.assertEqual(receive(ws), {"type": "mode", "value": "banter"})
            self.assertEqual(receive(ws), {"type": "desk_card_close"})

    def test_a_sticky_usage_card_is_replayed_until_closed(self):
        bridge = UiBridge()
        card = {"widget": "usage", "five_hour": {"pct": 81.0, "resets_at": 5}, "seven_day": None,
                "updated_at": 1, "sticky": True}
        sent = []
        bridge.emit = sent.append
        bridge.usage_card(card)
        self.assertEqual(sent, [{"type": "widget", **card}])
        self.assertTrue(bridge.usage_card_open())
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            self.assertEqual(receive(ws), {"type": "desk_card_close"})
            self.assertEqual(receive(ws), {"type": "widget", **card})
        bridge.usage_card_close()
        self.assertEqual(sent[-1], {"type": "usage_card_close"})
        self.assertFalse(bridge.usage_card_open())
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            self.assertEqual(receive(ws), {"type": "desk_card_close"})
            self.assertEqual(receive(ws), {"type": "usage_card_close"})

    def test_an_announced_usage_card_is_not_replayed_and_fades(self):
        clock = [100.0]
        bridge = UiBridge(clock=lambda: clock[0])
        bridge.emit = lambda payload: None
        bridge.usage_card({"widget": "usage", "five_hour": None, "seven_day": None,
                           "updated_at": None, "sticky": False})
        self.assertIsNone(bridge.last_usage)
        self.assertTrue(bridge.usage_card_open())
        clock[0] += 15
        self.assertFalse(bridge.usage_card_open())

    def test_usage_card_clicked_away(self):
        calls = []
        bridge = UiBridge(on_usage_card_closed=lambda: calls.append("closed"))
        bridge.emit = lambda payload: None
        bridge.usage_card({"widget": "usage", "sticky": True})
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            ws.send_json({"type": "usage_card_closed"})
            ws.send_json({"type": "user_text", "text": "  "})
        self.assertEqual(calls, ["closed"])
        self.assertFalse(bridge.usage_card_open())

    def test_desk_pill_and_error_events(self):
        bridge = UiBridge()
        sent = []
        bridge.emit = sent.append
        bridge.desk_committed("add", "Added: x", "abc", what="task", detail="Fifi: x",
                              new_project="Fifi")
        bridge.desk_error("nope")
        self.assertEqual(sent, [{"type": "desk_committed", "kind": "add",
                                 "summary": "Added: x", "commit": "abc", "what": "task",
                                 "detail": "Fifi: x", "new_project": "Fifi"},
                                {"type": "desk_error", "text": "nope"}])

    def test_memory_error_event(self):
        bridge = UiBridge()
        sent = []
        bridge.emit = sent.append
        bridge.memory_error("couldn't undo")
        self.assertEqual(sent, [{"type": "memory_error", "text": "couldn't undo"}])

    def test_memory_settings_event_and_replay(self):
        bridge = UiBridge()
        sent = []
        bridge.emit = sent.append
        bridge.memory_settings(True)
        self.assertEqual(sent, [{"type": "memory_settings", "auto_approve": True}])
        del bridge.emit
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            self.assertEqual(receive(ws), {"type": "memory_settings", "auto_approve": True})

    def test_memory_auto_approve_inbound(self):
        calls = []
        bridge = UiBridge(on_memory_auto_approve=calls.append)
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            ws.send_json({"type": "memory_auto_approve", "on": True})
            ws.send_json({"type": "memory_auto_approve", "on": "yes"})
            ws.send_json({"type": "memory_auto_approve"})
            ws.send_json({"type": "memory_auto_approve", "on": False})
            ws.send_json({"type": "user_text", "text": "  "})
        self.assertEqual(calls, [True, False])

    def test_memory_committed_auto_kind(self):
        from ui_bridge import MEMORY_KINDS
        self.assertIn("auto", MEMORY_KINDS)


class ScreenshotsPanelTests(unittest.TestCase):
    ITEM = {"id": "m-1", "source": "mine", "label": "Screenshot", "title": "a", "at": 1,
            "path": "/tmp/a.png", "thumb": ""}

    def test_screenshots_panel_replays_while_open(self):
        bridge = UiBridge()
        sent = []
        bridge.emit = sent.append
        bridge.screenshots([self.ITEM], "m-1")
        payload = {"type": "screenshots", "items": [self.ITEM], "selected": "m-1"}
        self.assertEqual(sent, [payload])
        self.assertIn(payload, bridge.replay())
        bridge.screenshots_close()
        self.assertEqual(sent[-1], {"type": "screenshots_close"})
        self.assertNotIn(payload, bridge.replay())
        self.assertIn({"type": "screenshots_close"}, bridge.replay())
        bridge.screenshot_sent("m-1", "tablet")
        self.assertEqual(sent[-1], {"type": "screenshot_sent", "id": "m-1", "to": "tablet", "error": None})
        bridge.screenshot_sent("m-1", "smartboard", "The smartboard isn't set up.")
        self.assertEqual(sent[-1]["error"], "The smartboard isn't set up.")

    def test_a_new_client_gets_the_open_panel(self):
        bridge = UiBridge()
        bridge.emit = lambda payload: None
        bridge.screenshots([self.ITEM], None)
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            self.assertEqual(receive(ws), {"type": "desk_card_close"})
            self.assertEqual(receive(ws), {"type": "usage_card_close"})
            self.assertEqual(receive(ws), {"type": "screenshots", "items": [self.ITEM], "selected": None})

    def test_screenshot_messages_reach_their_callbacks(self):
        seen = []
        bridge = UiBridge()
        bridge.on_screenshot_select = lambda i: seen.append(("select", i))
        bridge.on_screenshot_send = lambda i, to: seen.append(("send", i, to))
        bridge.on_screenshots_closed = lambda: seen.append(("closed",))
        bridge.emit = lambda payload: None
        bridge.screenshots([self.ITEM], None)
        bridge.handle({"type": "screenshot_select", "id": "m-1"})
        bridge.handle({"type": "screenshot_send", "id": "m-1", "to": "smartboard"})
        bridge.handle({"type": "screenshot_send", "id": "m-1", "to": "fridge"})
        bridge.handle({"type": "screenshot_select", "id": 3})
        bridge.handle({"type": "screenshot_send", "id": "", "to": "tablet"})
        bridge.handle({"type": "screenshots_closed"})
        self.assertEqual(seen, [("select", "m-1"), ("send", "m-1", "smartboard"), ("closed",)])
        self.assertIsNone(bridge.last_screenshots)
        self.assertIn({"type": "screenshots_close"}, bridge.replay())

    def test_without_callbacks_nothing_breaks(self):
        bridge = UiBridge()
        bridge.handle({"type": "screenshot_select", "id": "m-1"})
        bridge.handle({"type": "screenshot_send", "id": "m-1", "to": "tablet"})
        bridge.handle({"type": "screenshots_closed"})


if __name__ == "__main__":
    unittest.main()
