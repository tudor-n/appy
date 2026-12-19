import unittest

from fastapi.testclient import TestClient

from ui_bridge import UiBridge
from whiteboard import close


class FakeUi:
    def __init__(self, open_=True):
        self.open, self.closed = open_, 0

    def whiteboard_card_open(self):
        return self.open

    def whiteboard_card_close(self):
        self.closed += 1
        self.open = False


class RouteTests(unittest.TestCase):
    def test_matches(self):
        for text in ("close the whiteboard", "Close the whiteboard please.",
                     "close the whiteboard card", "can you close the whiteboard, Appy?",
                     "hide the whiteboard", "dismiss the whiteboard card", "hide my whiteboard",
                     "put the whiteboard away", "put away the whiteboard", "Put the whiteboard card away",
                     "get rid of the whiteboard", "okay, could you please close the white board",
                     "um, close the whiteboard"):
            ui = FakeUi()
            self.assertEqual(close.route(text, ui, "happy"), ("Put away.", "happy"), text)
            self.assertEqual(ui.closed, 1, text)

    def test_non_matches(self):
        for text in ("close the whiteboard project", "read the whiteboard", "close the desk",
                     "close it", "put it away", "close the usage card", "what's on the whiteboard",
                     "close the whiteboard and open the desk", "photograph the whiteboard"):
            ui = FakeUi()
            self.assertIsNone(close.route(text, ui), text)
            self.assertEqual(ui.closed, 0, text)

    def test_card_not_open_falls_through(self):
        ui = FakeUi(open_=False)
        self.assertIsNone(close.route("close the whiteboard", ui))
        self.assertEqual(ui.closed, 0)


class BridgeTests(unittest.TestCase):
    def test_close_emits_and_clears_replay(self):
        bridge = UiBridge()
        sent = []
        bridge.emit = sent.append
        self.assertFalse(bridge.whiteboard_card_open())
        bridge.whiteboard_card({"title": "Plan"})
        self.assertTrue(bridge.whiteboard_card_open())
        sent.clear()
        bridge.whiteboard_card_close()
        self.assertEqual(sent, [{"type": "whiteboard_card_close"}])
        self.assertFalse(bridge.whiteboard_card_open())
        self.assertIsNone(bridge.last_whiteboard)
        with TestClient(bridge.app).websocket_connect("/ws") as ws:
            msgs = [ws.receive_json() for _ in range(3)]
        self.assertNotIn("whiteboard", [m.get("widget") for m in msgs])


class MainWiringTests(unittest.TestCase):
    def test_checked_before_claude_route(self):
        import inspect
        import main
        src = inspect.getsource(main.main)
        self.assertIn("whiteboard_close_route(user_input, ui", src)
        self.assertLess(src.index("whiteboard_close_route(user_input"), src.index("claude.route(user_input"))


if __name__ == "__main__":
    unittest.main()
