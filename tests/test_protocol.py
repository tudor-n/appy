"""Cross-language drift check: the Python side must only use values the Rust UI knows."""
import re
import unittest
from pathlib import Path

from streaming import VALID_EXPRESSIONS
from ui_bridge import MEMORY_DECISIONS, MEMORY_KINDS, VALID_EFFORTS

PROTOCOL_RS = Path(__file__).resolve().parent.parent / "appy-ui" / "src" / "protocol.rs"

# Every state the Python backend can put in a "status" message
PYTHON_STATES = {"idle", "thinking", "speaking", "booting"}


def snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def rust_enum(name: str) -> dict[str, str]:
    """Map variant -> wire name for a fieldless `pub enum` in protocol.rs."""
    src = PROTOCOL_RS.read_text()
    m = re.search(rf"pub enum {name} \{{(.*?)\n\}}", src, re.DOTALL)
    assert m, f"enum {name} not found in {PROTOCOL_RS}"
    variants, rename = {}, None
    for line in m.group(1).splitlines():
        line = line.strip()
        r = re.match(r'#\[serde\(rename = "(\w+)"\)\]', line)
        if r:
            rename = r.group(1)
            continue
        v = re.match(r"(\w+),", line)
        if v:
            variants[v.group(1)] = rename or snake(v.group(1))
            rename = None
    return variants


def rust_struct_fields(name: str) -> set[str]:
    src = PROTOCOL_RS.read_text()
    block = re.search(rf"pub struct {name} \{{(.*?)\n\}}", src, re.DOTALL).group(1)
    return set(re.findall(r"pub (\w+):", block))


class ProtocolDriftTests(unittest.TestCase):
    def test_weather_card_matches_rust_widget(self):
        import json

        import tools

        fields = rust_struct_fields("WeatherReport")
        now = tools.weather_card(json.dumps({
            "city": "X", "current": {"temp_c": 1, "condition": "c", "code": 0, "is_day": True},
        }))
        forecast = tools.weather_card(json.dumps({"city": "X", "forecast": {
            "weekday": "Saturday", "high_c": 5, "low_c": 0, "condition": "c", "code": 61}}))
        for card in (now, forecast):
            self.assertEqual(card.pop("widget"), "weather")
            self.assertEqual(set(card), fields)

    def test_music_card_matches_rust_widget(self):
        import json

        from dj import DJ

        class Riff:
            def is_running(self):
                return True

            def status(self):
                return "Playing"

            def now_playing(self):
                return {"title": "Karma Police", "artist": "Radiohead", "album": "OK Computer"}

        card = DJ(Riff(), None).music_card("music_control", json.dumps(
            {"title": "Karma Police", "artist": "Radiohead", "album": "OK Computer", "state": "playing",
             "repeat": "song"}))
        self.assertEqual(card.pop("widget"), "music")
        self.assertEqual(set(card), rust_struct_fields("MusicReport"))

    def test_playback_states_known_to_ui(self):
        import dj

        self.assertLessEqual(set(dj.CARD_STATES), set(rust_enum("PlaybackState").values()))

    def test_weather_icons_are_known_to_ui(self):
        import tools

        python_icons = {icon for pair in tools.WMO_ICON.values() for icon in pair}
        self.assertLessEqual(python_icons, set(rust_enum("WeatherIcon").values()))

    def test_expressions_match(self):
        self.assertEqual(set(rust_enum("Expression").values()), set(VALID_EXPRESSIONS))

    def test_efforts_match(self):
        self.assertEqual(set(rust_enum("Effort").values()), set(VALID_EFFORTS))

    def test_modes_match(self):
        import tools

        self.assertEqual(set(rust_enum("Mode").values()), set(tools.VALID_MODES))

    def test_status_states_are_known_to_ui(self):
        self.assertLessEqual(PYTHON_STATES, set(rust_enum("AppyState").values()))

    def test_tablet_note_matches_rust_variant(self):
        from ui_bridge import UiBridge

        sent = []
        bridge = UiBridge()
        bridge.emit = sent.append
        bridge.note("n-1", "text", "14:02")
        (payload,) = sent
        src = PROTOCOL_RS.read_text()
        block = re.search(r"\n    Note \{(.*?)\n    \},", src, re.DOTALL)
        self.assertIsNotNone(block, "BackendEvent::Note not found in protocol.rs")
        fields = set(re.findall(r"^\s+(\w+): String,", block.group(1), re.MULTILINE))
        self.assertEqual(fields | {"type"}, set(payload))
        self.assertEqual(payload["type"], snake("Note"))

    def test_transcript_from_field(self):
        from ui_bridge import UiBridge

        sent = []
        bridge = UiBridge()
        bridge.emit = sent.append
        bridge.transcript("hi", is_final=True, origin="phone")
        bridge.transcript("hello")
        self.assertEqual(sent, [
            {"type": "transcript", "text": "hi", "is_final": True, "from": "phone"},
            {"type": "transcript", "text": "hello", "is_final": True}])  # unchanged for his voice
        src = PROTOCOL_RS.read_text()
        block = re.search(r"\n    Transcript \{(.*?)\n    \},", src, re.DOTALL)
        self.assertIsNotNone(block, "BackendEvent::Transcript not found in protocol.rs")
        self.assertIn('#[serde(default, rename = "from")]', block.group(1))
        self.assertIn("origin: Option<String>,", block.group(1))

    def test_usage_card_matches_rust_widget(self):
        import tempfile
        from pathlib import Path

        from claude_usage import UsageStore, card

        with tempfile.TemporaryDirectory() as tmp:
            store = UsageStore(Path(tmp) / "u.json", now=lambda: 1000.0)
            store.update({"rate_limits": {"five_hour": {"used_percentage": 81, "resets_at": 5000}}})
            payload = card(store, sticky=True)
        self.assertEqual(payload.pop("widget"), snake("Usage"))
        self.assertEqual(set(payload), rust_struct_fields("UsageCard"))
        self.assertEqual(set(payload["five_hour"]), rust_struct_fields("UsageWindow"))

    def test_whiteboard_card_matches_rust_widget(self):
        # a real card from the whiteboard job (test_whiteboard_job's fakes), as the bridge sends it
        from tests.test_whiteboard_job import JobTests
        from ui_bridge import UiBridge

        case = JobTests("test_a_good_board_sends_one_card")
        case.setUp()
        try:
            case.make().start("fifi")
            (card,) = case.cards
        finally:
            case.doCleanups()
        sent = []
        bridge = UiBridge()
        bridge.emit = sent.append
        bridge.whiteboard_card(card)
        (payload,) = sent
        self.assertEqual(payload.pop("type"), "widget")
        self.assertEqual(payload.pop("widget"), snake("Whiteboard"))
        self.assertEqual(set(payload), rust_struct_fields("WhiteboardCard"))

    def test_whiteboard_card_close_messages_are_known_to_ui(self):
        import inspect

        import ui_bridge

        src = PROTOCOL_RS.read_text()
        self.assertIn("\n    WhiteboardCardClose,", src)  # BackendEvent
        self.assertIn("\n    WhiteboardCardClosed,", src)  # ClientEvent: clicked away
        self.assertIn('"whiteboard_card_closed"', inspect.getsource(ui_bridge))
        self.assertIn('"whiteboard_card_close"', inspect.getsource(ui_bridge))

    def test_usage_card_close_messages_are_known_to_ui(self):
        from ui_bridge import UiBridge

        sent = []
        bridge = UiBridge()
        bridge.emit = sent.append
        bridge.usage_card_close()
        src = PROTOCOL_RS.read_text()
        self.assertEqual(sent, [{"type": snake("UsageCardClose")}])
        self.assertIn("\n    UsageCardClose,", src)  # BackendEvent
        self.assertIn("\n    UsageCardClosed,", src)  # ClientEvent: the card clicked away
        import inspect

        import ui_bridge
        self.assertIn('"usage_card_closed"', inspect.getsource(ui_bridge))

    def test_memory_kinds_and_decisions_match(self):
        kinds = set(rust_enum("MemoryKind").values()) - {"other"}
        self.assertEqual(kinds, set(MEMORY_KINDS))
        self.assertEqual(set(rust_enum("Decision").values()), set(MEMORY_DECISIONS))

    def test_memory_proposal_fields_match(self):
        import memory_client

        self.assertEqual(rust_struct_fields("Proposal"), set(memory_client.PROPOSAL_FIELDS) | {"error"})

    def test_desk_kinds_match(self):
        import desk_view

        kinds = set(rust_enum("DeskKind").values()) - {"other"}
        self.assertEqual(kinds, set(desk_view.DESK_KINDS))

    def test_desk_card_fields_match(self):
        import datetime
        import json
        import tempfile
        from pathlib import Path

        from appy_memory.desk import Desk
        from desk_view import DeskView

        class Ui:
            def __init__(self):
                self.cards = []

            def desk_card(self, payload):
                self.cards.append(payload)

            def desk_card_close(self):
                pass

            def desk_committed(self, *args):
                pass

            def desk_error(self, text):
                pass

        class Client:
            """DeskView's client, answered by a real Desk."""

            def __init__(self, desk):
                self.desk = desk

            def agenda(self, project=None):
                return self.desk.agenda(project)

            def projects(self):
                return self.desk.projects()

            def view(self, project, part):
                return self.desk.view(project, part)

        now = datetime.datetime(2026, 12, 3, 9, 0)
        with tempfile.TemporaryDirectory() as tmp:
            desk = Desk(Path(tmp)).open()
            desk.add("task", "order servos", project="dummy", due="2026-12-01", prio="high", now=now)
            desk.add("task", "buy tape", now=now)
            desk.add("reminder", "call the dentist", project="dummy", remind="2026-12-03 10:00", now=now)
            desk.add("spec", "servos: 6", project="dummy", section="Servos", now=now)
            desk.add("journal", "flashed it", project="dummy", now=now)
            desk.add("note", "ask about gears", project="dummy", now=now)
            ui = Ui()
            view = DeskView(Client(desk), ui)
            for action, args in (("agenda", {}), ("agenda", {"project": "dummy"}), ("projects", {}),
                                 *(("open", {"project": "dummy", "part": p})
                                   for p in ("overview", "spec", "tasks", "journal", "notes"))):
                self.assertNotIn("error", json.loads(view.run(action, **args)), (action, args))
        self.assertEqual(len(ui.cards), 8)

        def check(obj, struct):
            self.assertLessEqual(set(obj), rust_struct_fields(struct), (struct, obj))

        keys_seen = set()
        for card in ui.cards:
            keys_seen |= set(card)
            check(card, "DeskCard")
            for item in card.get("items", []):
                check(item, "DeskItem")
            for project in card.get("projects", []):
                check(project, "DeskProject")
            for section in card.get("sections", []):
                check(section, "SpecSection")
                for line in section["lines"]:
                    check(line, "SpecLine")
            for day in card.get("days", []):
                check(day, "JournalDay")
            for line in card.get("lines", []):
                check(line, "NoteLine")
        # the fixtures really exercised every view's fields
        self.assertEqual(keys_seen, rust_struct_fields("DeskCard"))
        self.assertEqual(set(rust_enum("DeskView").values()) - {"unknown"},
                         {"agenda", "projects", "project"})
        self.assertEqual(set(rust_enum("DeskPart").values()),
                         {"overview", "spec", "tasks", "journal", "notes"})


if __name__ == "__main__":
    unittest.main()
