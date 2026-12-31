"""The Lab Hub (lab_hub.py): its snapshot, the sources' schedule and failures, the chat and
state it keeps from the overlay's messages, the card readers, build(), and its two routes on
the tablet server (which runs for real on a loopback port), and the drops (what's on the tablet)."""
import http.client
import json
import tempfile
import threading
import time
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

import lab_hub
from handover import Handover
from claude_sessions import Sessions
from lab_hub import (LabHub, UiFeed, agents_card, drops_card, printer_card, projects_card,
                     todo_card)
from tablet.hub import Tablet
from tablet.server import guard
from tablet.store import ShownStore
from ui_bridge import UiBridge


class Clock:
    def __init__(self, t=100.0):
        self.t = t

    def __call__(self):
        return self.t


def hub(sources, **kw):
    clock = Clock()
    kw.setdefault("started", clock.t - 3600)  # Appy has been up an hour (on the monotonic clock)
    h = LabHub(sources, clock=lambda: 1_000_000 + clock.t, monotonic=clock, **kw)
    return h, clock


class SnapshotTests(unittest.TestCase):
    def test_each_source_lands_on_its_card(self):
        h, _ = hub({"printer": lambda: {"percent": 46}, "music": lambda: None}, version="jv4.5.7")
        h.refresh(force=True)
        snap = h.snapshot()
        self.assertEqual(snap["cards"], {"printer": {"percent": 46}, "music": None})
        self.assertEqual(snap["stale"], [])
        self.assertEqual(snap["appy"], {"state": "idle", "lines": [], "version": "jv4.5.7",
                                        "uptime_s": 3600, "context": None})

    def test_appys_uptime_counts_on(self):
        h, clock = hub({})
        before = h.snapshot()["appy"]["uptime_s"]
        clock.t += 90
        self.assertEqual(h.snapshot()["appy"]["uptime_s"], before + 90)

    def test_the_context_is_the_last_one_the_overlay_was_told(self):
        ui = UiBridge()
        h, _ = hub({})
        ui.add_tap(h.on_ui)
        v = h.snapshot()["v"]
        ui.context(41250, 98000)
        snap = h.snapshot()
        self.assertEqual(snap["appy"]["context"], {"tokens": 41250, "limit": 98000})
        self.assertGreater(snap["v"], v)  # the board fetches it again
        v = snap["v"]
        ui.context(41250, 98000)  # the same again: nothing new
        self.assertEqual(h.snapshot()["v"], v)
        h.on_ui({"type": "context", "tokens": "lots"})  # not the overlay's shape: ignored
        self.assertEqual(h.snapshot()["appy"]["context"], {"tokens": 41250, "limit": 98000})

    def test_a_source_is_read_on_its_own_schedule(self):
        reads = []
        h, clock = hub({"fast": (lambda: reads.append("fast") or 1, 5.0),
                        "slow": (lambda: reads.append("slow") or 2, 30.0)})
        h.refresh()
        clock.t += 6
        h.refresh()
        clock.t += 25
        h.refresh()
        self.assertEqual(reads, ["fast", "slow", "fast", "fast", "slow"])

    def test_a_failing_source_keeps_its_last_value_and_is_stale(self):
        state = {"up": True}

        def desk():
            if not state["up"]:
                raise ConnectionError("down")
            return {"total": 3}
        h, _ = hub({"todo": desk, "printer": lambda: {"percent": 5}})
        h.refresh(force=True)
        state["up"] = False
        h.refresh(force=True)
        snap = h.snapshot()
        self.assertEqual(snap["cards"]["todo"], {"total": 3})
        self.assertEqual(snap["stale"], ["todo"])
        self.assertEqual(snap["cards"]["printer"], {"percent": 5})

    def test_a_source_that_never_worked_has_no_card(self):
        h, _ = hub({"todo": lambda: 1 / 0})
        h.refresh(force=True)
        self.assertEqual(h.snapshot()["cards"], {})
        self.assertEqual(h.snapshot()["stale"], ["todo"])

    def test_a_new_value_bumps_the_version_and_the_same_one_doesnt(self):
        value = {"v": 1}
        h, _ = hub({"x": lambda: dict(value)})
        h.refresh(force=True)
        v1 = h.snapshot()["v"]
        h.refresh(force=True)
        self.assertEqual(h.snapshot()["v"], v1)
        value["v"] = 2
        h.refresh(force=True)
        self.assertEqual(h.snapshot()["v"], v1 + 1)


class ChatTests(unittest.TestCase):
    def test_final_transcripts_and_replies_become_lines(self):
        h, _ = hub({})
        h.on_ui({"type": "transcript", "text": "how long's left on the print?", "is_final": True})
        h.on_ui({"type": "transcript", "text": "how long", "is_final": False})
        h.on_ui({"type": "response", "text": "About an hour and twelve.", "expression": "happy"})
        h.on_ui({"type": "response", "text": "   "})
        h.on_ui({"type": "widget", "widget": "weather"})
        lines = h.snapshot()["appy"]["lines"]
        self.assertEqual([(l["who"], l["text"]) for l in lines],
                         [("you", "how long's left on the print?"), ("appy", "About an hour and twelve.")])

    def test_only_the_last_lines_are_kept_and_long_ones_are_cut(self):
        h, _ = hub({})
        for i in range(lab_hub.CHAT_LINES + 3):
            h.on_ui({"type": "response", "text": f"line {i}"})
        h.on_ui({"type": "response", "text": "x" * 1000})
        lines = h.snapshot()["appy"]["lines"]
        self.assertEqual(len(lines), lab_hub.CHAT_LINES)
        self.assertEqual(len(lines[-1]["text"]), lab_hub.TEXT_MAX)
        self.assertTrue(lines[-1]["text"].endswith("…"))

    def test_state_follows_status_and_ignores_unknown_ones(self):
        h, _ = hub({})
        h.on_ui({"type": "status", "state": "thinking", "label": "thinking"})
        h.on_ui({"type": "status", "state": "dancing"})
        self.assertEqual(h.snapshot()["appy"]["state"], "thinking")

    def test_wait_returns_when_something_changes(self):
        h, _ = hub({})
        h.monotonic = time.monotonic
        since = h.snapshot()["v"]
        threading.Timer(0.05, lambda: h.on_ui({"type": "response", "text": "hi"})).start()
        start = time.monotonic()
        self.assertGreater(h.wait(since, 5.0), since)
        self.assertLess(time.monotonic() - start, 2.0)
        self.assertEqual(h.wait(h.snapshot()["v"], 0.05), h.snapshot()["v"])

    def test_the_ui_bridge_taps_every_message(self):
        ui = UiBridge()
        h, _ = hub({})
        ui.add_tap(h.on_ui)
        ui.add_tap(lambda p: 1 / 0)  # a broken tap is printed, never raised
        ui.response("Dummy's off.")
        ui.status("speaking")
        self.assertEqual(h.snapshot()["appy"]["lines"][-1]["text"], "Dummy's off.")
        self.assertEqual(h.snapshot()["appy"]["state"], "speaking")


class CardTests(unittest.TestCase):
    def test_printer_card_drops_the_bookkeeping(self):
        card = printer_card({"state": "printing", "file": "bracket_v3", "percent": 46,
                             "minutes_left": 72, "layer": 142, "layers": 310, "error": None,
                             "light": True, "job": "j-1", "news": False, "asked": False})
        self.assertEqual(card, {"state": "printing", "file": "bracket_v3", "percent": 46,
                                "minutes_left": 72, "layer": 142, "layers": 310, "error": None})

    def test_printer_card_with_the_reports_detail(self):
        summary = {"state": "printing", "file": "bracket_v3", "percent": 46, "minutes_left": 72,
                   "layer": 142, "layers": 310, "error": None, "job": "j-1"}
        more = {"plate": 1, "nozzle_mm": 0.4, "filament": {"type": "PLA", "name": "PLA Basic",
                                                          "color": "#000000", "remain": 80},
                "temps": None, "speed": "standard", "started_at": 1797770000, "other": 1}
        card = printer_card(summary, more)
        self.assertEqual(card["filament"]["name"], "PLA Basic")
        self.assertEqual(set(card), {"state", "file", "percent", "minutes_left", "layer", "layers",
                                     "error", "plate", "nozzle_mm", "filament", "temps", "speed",
                                     "started_at"})

    def test_todo_card(self):
        agenda = {"total": 12, "items": [
            {"id": "t-1", "text": "Call the dentist", "label": "today 10:00", "kind": "reminder",
             "prio": None, "overdue": False, "project": None},
            {"id": "t-2", "text": "Networks homework", "label": "Mon", "kind": "task",
             "prio": 1, "overdue": True, "project": "uni"}] * 15}
        card = todo_card(agenda, date(2026, 12, 20))
        self.assertEqual(card["total"], 12)
        self.assertEqual(len(card["items"]), lab_hub.TODO_ITEMS)  # 30 given, capped
        self.assertEqual(card["items"][1], {"id": "t-2", "text": "Networks homework", "label": "Mon",
                                            "overdue": True, "prio": 1, "kind": "task",
                                            "project": "uni"})
        with self.assertRaises(ConnectionError):
            todo_card(None)

    def test_projects_card(self):
        card = projects_card([{"slug": "dummy", "title": "Dummy", "open": 4, "changed": "2026-12-03"},
                              {"slug": "appy", "open": 0}])
        self.assertEqual(card, [{"slug": "dummy", "title": "Dummy", "open": 4, "changed": "2026-12-03"},
                                {"slug": "appy", "title": "appy", "open": 0, "changed": ""}])
        with self.assertRaises(ConnectionError):
            projects_card(None)

    def test_agents_card_orders_and_forgets_old_finished_sessions(self):
        now = 1_000_000.0
        rows = [
            SimpleNamespace(id="a", project="appy", repo="", cwd="", branch="feat/x", state="running", since=now - 60),
            SimpleNamespace(id="b", project="", repo="", cwd="/home/t/dev/dummy-fw", branch="", state="waiting", since=now - 30),
            SimpleNamespace(id="c", project="lab-hub", repo="", cwd="", branch="", state="finished", since=now - 600),
            SimpleNamespace(id="d", project="old", repo="", cwd="", branch="", state="finished", since=now - 7 * 3600),
            SimpleNamespace(id="e", project="dead", repo="", cwd="", branch="", state="running", since=now),
        ]
        sessions = SimpleNamespace(all=lambda: rows, is_alive=lambda sid: sid != "e")
        card = agents_card(sessions, now)
        self.assertEqual([(r["name"], r["state"]) for r in card],
                         [("dummy-fw", "waiting"), ("appy", "running"), ("lab-hub", "finished")])

    def test_agents_card_reads_real_sessions(self):
        s = Sessions(pid_alive=lambda pid: True)
        s.event({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": "/home/t/dev/appy"})
        card = agents_card(s, time.time())
        self.assertEqual(len(card), 1)
        self.assertEqual(card[0]["state"], "running")


class FakeTablet:
    dummy_url = "http://127.0.0.1:8080"

    def __init__(self):
        self.lab_hub = None

    def probe(self, url):
        return True


class DummyCardTests(unittest.TestCase):
    def link(self, state, read_at=100.0):
        return SimpleNamespace(last_state=(state, read_at) if state is not None else None)

    def test_his_uptime_and_arm_link_count_on_from_the_last_state_read(self):
        link = self.link({"live": True, "uptime_s": 3600, "arm_link": "usb", "arm_up_s": 600})
        card = lab_hub.dummy_card(True, link, now=lambda: 130.4)
        self.assertEqual(card, {"up": True, "uptime_s": 3630, "link": "usb", "link_up_s": 630})

    def test_a_lost_or_simulated_arm(self):
        lost = self.link({"uptime_s": 50, "arm_link": None, "arm_up_s": None})
        self.assertEqual(lab_hub.dummy_card(True, lost, now=lambda: 100.0),
                         {"up": True, "uptime_s": 50, "link": None, "link_up_s": None})
        sim = self.link({"uptime_s": 50, "arm_link": "sim", "arm_up_s": None})
        self.assertEqual(lab_hub.dummy_card(True, sim, now=lambda: 100.0)["link"], "sim")
        odd = self.link({"uptime_s": "a while", "arm_link": "bluetooth", "arm_up_s": 5})
        self.assertEqual(lab_hub.dummy_card(True, odd, now=lambda: 100.0),
                         {"up": True, "uptime_s": None, "link": None, "link_up_s": None})

    def test_nothing_known_is_null(self):
        nothing = {"up": True, "uptime_s": None, "link": None, "link_up_s": None}
        self.assertEqual(lab_hub.dummy_card(True, None), nothing)  # no robots
        self.assertEqual(lab_hub.dummy_card(True, self.link(None, None)), nothing)  # not read yet
        self.assertEqual(lab_hub.dummy_card(True, self.link({"live": True})), {**nothing})  # an older one
        down = lab_hub.dummy_card(False, self.link({"uptime_s": 9, "arm_link": "usb", "arm_up_s": 1}))
        self.assertEqual(down, {**nothing, "up": False})

    def test_build_reads_the_robots_link(self):
        link = self.link({"uptime_s": 10, "arm_link": "wifi", "arm_up_s": 4}, read_at=time.monotonic())
        link.state = mock.Mock(side_effect=AssertionError("a fresh state isn't asked for again"))
        robots = SimpleNamespace(dummy=SimpleNamespace(link=link))
        h = lab_hub.build({}, version="jv", tablet=FakeTablet(), robots=robots, parse=BuildTests.parse)
        h.refresh(force=True)
        card = h.snapshot()["cards"]["dummy"]
        self.assertEqual((card["link"], card["uptime_s"] >= 10), ("wifi", True))

    def test_build_asks_for_a_stale_state_off_the_hubs_thread(self):
        asked = threading.Event()
        link = self.link({"uptime_s": 10, "arm_link": "usb", "arm_up_s": 4},
                         read_at=time.monotonic() - lab_hub.DUMMY_STATE_S - 1)
        link.state = lambda: asked.set() or {"live": True}
        robots = SimpleNamespace(dummy=SimpleNamespace(link=link))
        h = lab_hub.build({}, version="jv", tablet=FakeTablet(), robots=robots, parse=BuildTests.parse)
        h.refresh(force=True)
        self.assertTrue(asked.wait(2))


class DummyStateTests(unittest.TestCase):
    """An older RobotArmControl has no "arm" event: a minute-old state is asked for again."""

    def setUp(self):
        self.now = [1000.0]
        self.spawned = []
        self.link = SimpleNamespace(last_state=None, state=mock.Mock(return_value={}))
        self.ds = lab_hub.DummyState(self.link, every_s=60.0, monotonic=lambda: self.now[0],
                                     spawn=self.spawned.append)

    def test_a_fresh_state_is_left_alone(self):
        self.link.last_state = ({"arm_link": "usb"}, 990.0)
        self.ds.nudge()
        self.assertEqual(self.spawned, [])

    def test_a_stale_or_missing_state_is_asked_for_once_a_minute(self):
        self.ds.nudge()  # none read yet
        self.assertEqual(len(self.spawned), 1)
        self.spawned[0]()
        self.link.state.assert_called_once()
        self.now[0] += 30
        self.ds.nudge()  # his server didn't answer (still none): not again within the minute
        self.assertEqual(len(self.spawned), 1)
        self.link.last_state = ({"arm_link": "usb"}, 900.0)
        self.now[0] += 31
        self.ds.nudge()
        self.assertEqual(len(self.spawned), 2)

    def test_a_failing_ask_is_printed_not_raised(self):
        self.link.state = mock.Mock(side_effect=RuntimeError("boom"))
        self.ds.nudge()
        with mock.patch("builtins.print") as out:
            self.spawned[0]()
        self.assertIn("boom", out.call_args.args[0])


class BuildTests(unittest.TestCase):
    parse = (lambda js: json.loads(js).get("on"), lambda js, n: json.loads(js)["outlets"].get(n))

    def test_off_without_the_tablet_or_with_the_switch(self):
        self.assertIsNone(lab_hub.build({}, version="jv", tablet=None, parse=self.parse))
        self.assertIsNone(lab_hub.build({"APPY_LAB_HUB": "0"}, version="jv", tablet=FakeTablet(),
                                        parse=self.parse))

    def test_a_source_for_each_part_that_is_there(self):
        tablet = FakeTablet()
        printer = SimpleNamespace(summary=lambda: {"state": "idle", "percent": 0})
        led = SimpleNamespace(status=lambda: '{"on": true}')
        strip = SimpleNamespace(outlets=[{"name": "usb"}, {"name": "dummy"}],
                                status=lambda: '{"outlets": {"usb": true, "dummy": false}}')
        h = lab_hub.build({}, version="jv4.5.7", tablet=tablet, printer=printer,
                          led_strip=led, power_strip=strip, parse=self.parse)
        self.assertIs(tablet.lab_hub, h)
        h.refresh(force=True)
        cards = h.snapshot()["cards"]
        self.assertEqual(sorted(cards), ["dummy", "home", "printer", "strip"])
        self.assertEqual(cards["strip"], {"can_switch": True, "switching": {}, "error": None})
        self.assertEqual(cards["home"], {"led": True, "outlets": {"usb": True, "dummy": False}})
        self.assertEqual(cards["dummy"], {"up": True, "uptime_s": None, "link": None, "link_up_s": None})
        self.assertNotIn("plate", cards["printer"])  # a printer without detail(): the old card
        printer.detail = lambda: {"plate": 2, "nozzle_mm": 0.4}
        h = lab_hub.build({}, version="jv", tablet=FakeTablet(), printer=printer, parse=self.parse)
        h.refresh(force=True)
        self.assertEqual(h.snapshot()["cards"]["printer"]["plate"], 2)
        self.assertIsNone(h.snapshot()["cards"]["printer"]["speed"])
        self.assertIsNone(h.store)  # a tablet without a store has no drops

    def test_the_model_is_read_on_its_own_thread_and_goes_with_the_hub(self):
        card = {"open": None, "printing": None}
        calls = []
        models = SimpleNamespace(name="model", read=lambda: card, start=lambda: calls.append("start"),
                                 stop=lambda: calls.append("stop"), path=lambda i: Path(f"/x/{i}.stl"))
        host = SimpleNamespace(name="nas", read=lambda: {"up": True}, start=lambda: None, stop=lambda: None)
        h = lab_hub.build({}, version="jv", tablet=FakeTablet(), hosts=[host], models=models, parse=self.parse)
        self.assertEqual(calls, [])
        h.refresh(force=True)
        self.assertEqual(h.snapshot()["cards"]["model"], card)
        self.assertEqual(h.snapshot()["cards"]["nas"], {"up": True})
        self.assertEqual(h.model("abc"), Path("/x/abc.stl"))
        h.start()
        h.stop()
        self.assertEqual(calls, ["start", "stop"])
        h = lab_hub.build({}, version="jv", tablet=FakeTablet(), parse=self.parse)  # as lite's
        h.refresh(force=True)
        self.assertNotIn("model", h.snapshot()["cards"])
        self.assertRaises(KeyError, h.model, "abc")

    def test_drops_come_from_the_tablets_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            tablet = FakeTablet()
            tablet.store = ShownStore(Path(tmp))
            tablet.store.add_text("text", "hello")
            h = lab_hub.build({}, version="jv", tablet=tablet, parse=self.parse)
            h.refresh(force=True)
            self.assertIs(h.store, tablet.store)
            self.assertEqual([i["caption"] for i in h.snapshot()["cards"]["drops"]["items"]], [""])


def png(w=40, h=20) -> bytes:
    return cv2.imencode(".png", np.full((h, w, 3), 128, np.uint8))[1].tobytes()


class DropsTests(unittest.TestCase):
    """A drop is an item on the tablet's SHOWN list (a real ShownStore in a temp dir)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ShownStore(Path(self.tmp.name) / "shown")

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, when, fn, *args, **kw):
        with mock.patch("tablet.store._now", return_value=when):
            return fn(*args, **kw)

    def test_the_card_lists_what_is_shown_newest_first(self):
        look = self.add("2026-12-20T11:52:00", self.store.add_image, "look", png(), "the laptop screen · 11:52")
        snippet = self.add("2026-12-20T12:24:00", self.store.add_text, "text",
                           "```python\ndef solve_ik(target, q0):\n    return q0\n```", caption="def solve_ik(target, q0):")
        card = drops_card(self.store.shown())
        self.assertEqual([i["id"] for i in card["items"]], [snippet["id"], look["id"]])
        first, second = card["items"]
        self.assertEqual(first, {"id": snippet["id"], "kind": "text", "type": "code",
                                 "caption": "def solve_ik(target, q0):", "from": "appy",
                                 "at": round(datetime(2026, 12, 20, 12, 24).timestamp()),
                                 "seq": snippet["shown_seq"], "group": None})
        self.assertEqual((second["type"], second["from"], second["w"], second["h"]), ("image", "workstation", 40, 20))
        self.assertGreater(first["seq"], second["seq"])

    def test_kept_but_never_shown_is_not_a_drop(self):
        self.store.add_image("look", png(), "the laptop screen", show=False)
        self.assertEqual(drops_card(self.store.shown()), {"items": []})

    def test_a_text_with_prose_is_text_and_a_whiteboard_is_from_the_whiteboard(self):
        self.store.add_text("whiteboard", "# Gripper\n\n- rib 3 mm", caption="Gripper", group="whiteboard-x")
        row = drops_card(self.store.shown())["items"][0]
        self.assertEqual((row["type"], row["from"], row["group"]), ("text", "whiteboard", "whiteboard-x"))

    def test_shown_again_moves_it_up(self):
        a = self.store.add_text("text", "a")
        self.store.add_text("text", "b")
        before = drops_card(self.store.shown())["items"]
        self.store.show(a["id"])
        after = drops_card(self.store.shown())["items"]
        self.assertEqual(after[0]["id"], a["id"])
        self.assertGreater(after[0]["seq"], max(i["seq"] for i in before))

    def test_opening_a_drop(self):
        h = LabHub({})
        h.store = self.store
        image = self.store.add_image("look", png(), "screen")
        snippet = self.store.add_text("text", "```\nx = 1\n```\n\n```\ny = 2\n```")
        drawn = self.store.add_text("text", "Plan:\n\n```mermaid\ngraph TD; A-->B\n```", draw=lambda src: png(8, 8))
        self.assertEqual(h.drop(image["id"]), self.store.root / image["file"])
        self.assertEqual(h.drop(snippet["id"])["text"], "x = 1\n\ny = 2")
        opened = h.drop(drawn["id"])
        self.assertEqual(opened["type"], "text")
        self.assertNotIn("text", opened)
        img = opened["blocks"][1]
        self.assertEqual(img, {"t": "img", "file": f"{drawn['id']}-1.png", "w": 8, "h": 8})
        self.assertEqual(h.drop(drawn["id"], img["file"]), self.store.root / img["file"])

    def test_only_what_is_shown_opens(self):
        h = LabHub({})
        with self.assertRaises(KeyError):
            h.drop("anything")  # no tablet
        h.store = self.store
        hidden = self.store.add_image("look", png(), "screen", show=False)
        shown = self.store.add_image("look", png(), "screen")
        for bad in [(hidden["id"], None), ("nope", None), (shown["id"], hidden["file"]),
                    (shown["id"], "index.json"), (shown["id"], "../x.png")]:
            with self.assertRaises(KeyError, msg=bad):
                h.drop(*bad)


def bridge(**callbacks):
    b = UiBridge(get_effort=lambda: "low", get_mode=lambda: "banter", **callbacks)
    return b


class FeedTests(unittest.TestCase):
    def setUp(self):
        self.ui = bridge()
        self.feed = UiFeed(self.ui)
        self.ui.add_tap(self.feed.on_ui)

    def test_a_new_board_gets_the_chat_then_what_a_new_overlay_is_told(self):
        self.ui.status("thinking")
        self.ui.transcript("weather?")
        self.ui.widget({"widget": "weather", "city": "Sibiu", "temp_c": 3})
        self.ui.response("Cold.", "neutral")
        got = self.feed.wait(0, "", 0)
        self.assertTrue(got["reset"])
        self.assertEqual(got["seq"], 4)
        kinds = [m["type"] for m in got["messages"]]
        # the chat first (no weather card: it was a passing one), then the replay
        self.assertEqual(kinds[:2], ["transcript", "response"])
        self.assertEqual(kinds[2:], ["effort", "mode", "status", "desk_card_close", "usage_card_close"])

    def test_a_bubble_he_was_cut_off_in(self):
        self.ui.response("Before.")
        self.ui.transcript("weather?")
        self.ui.response("Let me check.")
        self.ui.response("It is sunny and dry.")
        seen = self.feed.wait(0, "", 0)
        self.ui.response_cut("It is", 1)
        got = self.feed.wait(seen["seq"], seen["boot"], 0)
        self.assertEqual(got["messages"], [{"type": "response_cut", "text": "It is", "bubbles": 1}])

        def after_a_reload():
            return [m["text"] for m in self.feed.wait(0, "", 0)["messages"] if "text" in m]
        self.assertEqual(after_a_reload(), ["Before.", "weather?", "Let me check.", "It is"])
        self.ui.response_cut("", 2)
        self.assertEqual(after_a_reload(), ["Before.", "weather?"])

    def test_the_other_appys_chat_starts_a_waiting_board_over(self):
        self.ui.response("Newest.", "happy")
        first = self.feed.wait(0, "", 0)
        got = []
        t = threading.Thread(target=lambda: got.append(self.feed.wait(first["seq"], first["boot"], 5)))
        t.start()
        time.sleep(0.05)
        began = time.monotonic()
        self.feed.take([{"id": "a", "at": 100.0, "who": "you", "text": "hi"},
                        {"id": "b", "at": 101.0, "who": "appy", "text": "Hello."}])
        t.join(3)
        self.assertLess(time.monotonic() - began, 1)
        self.assertTrue(got[0]["reset"])
        self.assertNotEqual(got[0]["boot"], first["boot"])
        self.assertEqual([m["text"] for m in got[0]["messages"][:3]], ["hi", "Hello.", "Newest."])
        self.assertNotIn("_ts", got[0]["messages"][0])
        self.assertRegex(got[0]["messages"][0]["_at"], r"^\d\d:\d\d$")
        again = self.feed.wait(got[0]["seq"], got[0]["boot"], 0)  # and then it's an ordinary feed
        self.assertFalse(again["reset"])

    def test_then_only_what_is_new(self):
        first = self.feed.wait(0, "", 0)
        self.ui.response("Hi.", "happy")
        self.ui.status("idle")
        got = self.feed.wait(first["seq"], first["boot"], 0)
        self.assertFalse(got["reset"])
        self.assertEqual([m["type"] for m in got["messages"]], ["response", "status"])
        self.assertEqual(got["messages"][0]["expression"], "happy")

    def test_the_wait_returns_when_a_message_comes(self):
        first = self.feed.wait(0, "", 0)
        threading.Timer(0.05, lambda: self.ui.wake()).start()
        t0 = time.monotonic()
        got = self.feed.wait(first["seq"], first["boot"], 5)
        self.assertLess(time.monotonic() - t0, 2)
        self.assertEqual(got["messages"], [{"type": "wake"}])

    def test_a_restart_or_falling_behind_starts_over(self):
        first = self.feed.wait(0, "", 0)
        self.assertTrue(self.feed.wait(first["seq"], "another-boot", 0)["reset"])
        for i in range(lab_hub.FEED_KEEP + 5):
            self.ui.status("thinking" if i % 2 else "idle")
        self.assertTrue(self.feed.wait(first["seq"], first["boot"], 0)["reset"])
        self.assertTrue(self.feed.wait(10 ** 9, first["boot"], 0)["reset"])

    def test_board_only_messages(self):
        overlay = []
        self.ui.add_tap(overlay.append)
        first = self.feed.wait(0, "", 0)
        m = {"type": "smartboard_push", "id": "p-00000001", "item": "m-1", "title": "a", "at": 1}
        self.feed.push(m)
        got = self.feed.wait(first["seq"], first["boot"], 0)
        self.assertEqual(got["messages"], [m])
        self.assertEqual(got["seq"], first["seq"] + 1)
        self.assertEqual(overlay, [])  # never told to the overlay
        self.assertNotIn(m, self.feed.wait(0, "", 0)["messages"])  # nor kept as the chat

    def test_pending_pushes_ride_every_reset(self):
        m = {"type": "smartboard_push", "id": "p-00000001", "item": "m-1", "title": "a", "at": 1}
        self.feed.board_replay = lambda: [m]
        self.ui.response("Hi.", "happy")
        for _ in range(2):
            got = self.feed.wait(0, "", 0)
            self.assertTrue(got["reset"])
            self.assertEqual(got["messages"][-1], m)

    def test_a_failing_board_replay_still_resets(self):
        def broken():
            raise OSError("disk")
        self.feed.board_replay = broken
        got = self.feed.wait(0, "", 0)
        self.assertTrue(got["reset"])
        self.assertEqual(got["messages"][-1]["type"], "usage_card_close")

    def test_overlay_only_never_reaches_the_board(self):
        first = self.feed.wait(0, "", 0)
        for kind in lab_hub.OVERLAY_ONLY:
            self.ui.emit({"type": kind, "items": [], "selected": None, "id": "m-1", "to": "tablet"})
        self.ui.response("Hi.", "happy")
        got = self.feed.wait(first["seq"], first["boot"], 0)
        self.assertEqual([m["type"] for m in got["messages"]], ["response"])
        replay = self.ui.replay
        self.ui.replay = lambda: replay() + [{"type": "screenshots", "items": [], "selected": None},
                                             {"type": "screenshots_close"}]
        kinds = [m["type"] for m in self.feed.wait(0, "", 0)["messages"]]
        self.assertFalse(set(kinds) & set(lab_hub.OVERLAY_ONLY))
        self.assertIn("usage_card_close", kinds)

    def test_the_boards_clicks_reach_the_brain_like_the_overlays(self):
        seen = []
        ui = bridge(on_user_text=lambda t: seen.append(("text", t)),
                    on_desk_done=lambda i: seen.append(("done", i)),
                    on_set_effort=lambda e: seen.append(("effort", e)))
        feed = UiFeed(ui)
        feed.act({"type": "user_text", "text": " hello "})
        feed.act({"type": "desk_done", "id": "t-1"})
        feed.act({"type": "set_effort", "effort": "bogus"})   # ignored, like the overlay's
        self.assertEqual(seen, [("text", "hello"), ("done", "t-1")])

    def test_typed_messages_show_on_both_screens(self):
        ui = bridge(on_user_text=lambda t: None)
        feed = UiFeed(ui)
        ui.add_tap(feed.on_ui)
        ui.loop, ui.clients = object(), set()   # no overlay connected: emit only taps
        feed.act({"type": "user_text", "text": "from the board"})
        ui.handle({"type": "user_text", "text": "from the desk"})  # the overlay's own
        got = feed.wait(0, "", 0)["messages"]
        self.assertEqual([m.get("text") for m in got if m["type"] == "transcript"],
                         ["from the board", "from the desk"])
        for bad in ({"type": "wake"}, {"type": "response", "text": "x"}, "user_text", None):
            with self.assertRaises(ValueError):
                feed.act(bad)


class PictureTests(unittest.TestCase):
    """The smartboard's pictures and pages (screenshots/): a real Library and Smartboard on
    temp dirs; nothing reaches a board."""

    def setUp(self):
        from screenshots.library import Library
        from screenshots.smartboard import Smartboard
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.mine = root / "mine"
        self.mine.mkdir()
        (self.mine / "wide.png").write_bytes(png(1000, 400))
        self.library = Library(self.mine, root / "board", root / "cache")
        self.board = Smartboard(root / "cache" / "pending.json", self.library)
        self.hub, self.clock = hub({})
        self.hub.library, self.hub.smartboard = self.library, self.board
        self.item = self.library.items()[0]["id"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_what_was_pushed_is_served(self):
        with self.assertRaises(KeyError):
            self.hub.picture(self.item)
        with self.assertRaises(KeyError):
            self.hub.picture(self.item, thumb=True)
        self.board.push(self.item)
        full = cv2.imread(str(self.hub.picture(self.item)))
        self.assertEqual((full.shape[1], full.shape[0]), (1000, 400))
        thumb = cv2.imread(str(self.hub.picture(self.item, thumb=True)))
        self.assertLessEqual(max(thumb.shape[:2]), 256)
        with self.assertRaises(KeyError):
            LabHub({}).picture(self.item)

    def test_a_source_added_later_is_in_the_snapshot(self):
        self.hub.add_source("pictures", lambda: {"items": self.library.board_strip()}, 5.0)
        self.hub.refresh(force=True)
        self.assertEqual(self.hub.snapshot()["cards"]["pictures"], {"items": []})

    def test_a_page_back(self):
        seen = []
        self.hub.on_page = seen.append
        item = self.hub.smartboard_page(png(30, 20))
        self.assertEqual(seen, [item])
        self.assertEqual(item["source"], "smartboard")

        def broken(item):
            raise RuntimeError("panel gone")
        self.hub.on_page = broken
        self.assertEqual(self.hub.smartboard_page(png(30, 20))["source"], "smartboard")
        with self.assertRaises(ValueError):
            self.hub.smartboard_page(b"GIF89a")
        with self.assertRaises(KeyError):
            LabHub({}).smartboard_page(png(30, 20))

    def test_acks_through_the_hub(self):
        msg = self.board.push(self.item)
        self.assertEqual(self.hub.smartboard_ack([msg["id"]]), 1)
        with self.assertRaises(ValueError):
            self.hub.smartboard_ack("x")
        with self.assertRaises(KeyError):
            LabHub({}).smartboard_ack([msg["id"]])


class DeskTests(unittest.TestCase):
    def test_a_desk_change_reads_the_lists_again(self):
        h, clock = hub({"todo": lambda: 1, "projects": lambda: 2, "printer": lambda: 3})
        h.refresh(force=True)
        h.on_ui({"type": "desk_committed", "kind": "done", "summary": "x"})
        read_at = {s.name: s.read_at for s in h._sources}
        self.assertEqual((read_at["todo"], read_at["projects"]), (0.0, 0.0))
        self.assertNotEqual(read_at["printer"], 0.0)

    def test_a_project_for_the_projects_card(self):
        h, _ = hub({})
        with self.assertRaises(KeyError):
            h.desk("dummy", "overview")
        asked = []
        h.desk_build = lambda slug, part: asked.append((slug, part)) or {"payload": {"slug": slug}}
        self.assertEqual(h.desk(" dummy ", "bogus"), {"payload": {"slug": "dummy"}})
        self.assertEqual(asked, [("dummy", "overview")])
        with self.assertRaises(ValueError):
            h.desk("", "spec")


class SwitchTests(unittest.TestCase):
    def make(self, result=None, block=None):
        calls = []

        def switcher(name, on):
            calls.append((name, on))
            if block:
                block.wait(5)
            return result
        h, clock = hub({"home": lambda: {"led": False, "outlets": {"usb": True, "plug1": False}}})
        h._switcher, h._has_led = switcher, True
        h.refresh(force=True)
        return h, calls

    def test_a_switch_shows_as_switching_then_reads_the_strip_again(self):
        gate = threading.Event()
        h, calls = self.make(block=gate)
        h.switch("plug1", True)
        self.assertEqual(h.snapshot()["cards"]["strip"]["switching"], {"plug1": True})
        with self.assertRaises(LookupError):
            h.switch("plug1", False)  # still going
        gate.set()
        for _ in range(100):
            if not h.snapshot()["cards"]["strip"]["switching"]:
                break
            time.sleep(0.02)
        self.assertEqual(calls, [("plug1", True)])
        self.assertEqual(h.snapshot()["cards"]["strip"], {"can_switch": True, "switching": {}, "error": None})
        self.assertEqual(h._sources[0].read_at, 0.0)  # HOME is read again on the next tick

    def test_the_new_state_shows_before_the_strip_is_read_again(self):
        gate = threading.Event()
        h, _ = self.make(block=gate)
        h.refresh(force=True)
        before = h.snapshot()["cards"]["home"]["outlets"]["plug1"]
        h.switch("plug1", not before)
        gate.set()
        for _ in range(100):
            if not h.snapshot()["cards"]["strip"]["switching"]:
                break
            time.sleep(0.02)
        self.assertEqual(h.snapshot()["cards"]["home"]["outlets"]["plug1"], not before)

    def test_a_strip_off_the_wifi_holds_nothing_up(self):
        stuck, reads = threading.Event(), []

        def home():
            stuck.wait(10)
            raise RuntimeError("the strips don't answer")
        h = LabHub({"home": (home, 30.0), "music": (lambda: reads.append(1) or {"n": len(reads)}, 0.0)})
        h.start()
        self.addCleanup(h.stop)
        self.addCleanup(stuck.set)
        end = time.monotonic() + 5
        while len(reads) < 2 and time.monotonic() < end:
            time.sleep(0.05)
        self.assertGreaterEqual(len(reads), 2)

    def test_strips_that_dont_answer_keep_their_last_state(self):
        answers = ['{"outlets": {"lamp": true}}', '{"error": "timeout"}']
        strip = type("S", (), {"outlets": [{"name": "lamp"}], "status": lambda self: answers.pop(0)})()
        h = lab_hub.build({}, version="x", tablet=FakeTablet(), power_strip=strip)
        h.refresh(force=True)
        h.refresh(force=True)
        snap = h.snapshot()
        self.assertEqual((snap["cards"]["home"]["outlets"], "home" in snap["stale"]), ({"lamp": True}, True))

    def test_a_failed_switch_says_so(self):
        h, _ = self.make(result="the strip is offline")
        h.switch("led", False)
        for _ in range(100):
            if h.snapshot()["cards"]["strip"]["error"]:
                break
            time.sleep(0.02)
        self.assertEqual(h.snapshot()["cards"]["strip"]["error"]["text"], "the strip is offline")

    def test_bad_switches(self):
        h, calls = self.make()
        with self.assertRaises(ValueError):
            h.switch("plug9", True)
        with self.assertRaises(ValueError):
            h.switch("usb", "yes")
        plain, _ = hub({})
        with self.assertRaises(KeyError):
            plain.switch("usb", True)
        self.assertEqual(calls, [])

    def test_strip_switch_talks_to_the_right_strip(self):
        led = SimpleNamespace(set=lambda on=None: json.dumps({"on": on}))
        strip = SimpleNamespace(switch=lambda n, on: json.dumps({"error": "No outlet"} if n == "x" else {"outlets": {}}))
        self.assertIsNone(lab_hub.strip_switch(led, strip, "led", True))
        self.assertIsNone(lab_hub.strip_switch(led, strip, "usb", False))
        self.assertEqual(lab_hub.strip_switch(led, strip, "x", False), "No outlet")
        self.assertEqual(lab_hub.strip_switch(None, strip, "led", True), "there's no LED strip")


class WakeTests(unittest.TestCase):
    """Dummy's wake-up from the board. Fakes only: the real one moves the arm."""

    def make(self, result=None, block=None):
        calls = []

        def waker():
            calls.append("wake")
            if block is not None:
                block.wait(5)
            if isinstance(result, Exception):
                raise result
            return result or {"ok": True, "job": 11, "steps": ["power on", "live on"]}
        h, clock = hub({"dummy": lambda: {"up": False}})
        h._waker = waker
        forgot = []
        h.after_wake = lambda: forgot.append(True)
        h.refresh(force=True)
        return h, calls, forgot

    def settle(self, h):
        for _ in range(100):
            if not h.snapshot()["cards"]["dummy"]["waking"]:
                return
            time.sleep(0.02)

    def test_waking_shows_until_it_is_done_then_dummy_is_read_again(self):
        gate = threading.Event()
        h, calls, forgot = self.make(block=gate)
        self.assertEqual(h.snapshot()["cards"]["dummy"],
                         {"up": False, "can_wake": True, "waking": False, "error": None})
        h.dummy("wake")
        self.assertTrue(h.snapshot()["cards"]["dummy"]["waking"])
        with self.assertRaises(LookupError):
            h.dummy("wake")  # still going
        gate.set()
        self.settle(h)
        self.assertEqual(calls, ["wake"])
        self.assertEqual(forgot, [True])
        self.assertEqual(h.snapshot()["cards"]["dummy"]["error"], None)
        self.assertEqual(h._sources[0].read_at, 0.0)

    def test_a_failed_wake_says_why(self):
        h, _, _ = self.make(result={"error": "the arm didn't show up within 20 s"})
        h.dummy("wake")
        self.settle(h)
        self.assertEqual(h.snapshot()["cards"]["dummy"]["error"]["text"], "the arm didn't show up within 20 s")
        h2, _, _ = self.make(result=RuntimeError("boom"))
        h2.dummy("wake")
        self.settle(h2)
        self.assertEqual(h2.snapshot()["cards"]["dummy"]["error"]["text"], "RuntimeError: boom")

    def test_busy_with_a_voice_wake_or_bedtime_is_a_409_and_says_nothing(self):
        h, calls, _ = self.make()
        h.wake_busy = lambda: True
        with self.assertRaises(LookupError):
            h.dummy("wake")
        self.assertEqual(calls, [])
        # it got busy between the check and the wake-up: Dummy's own lock says so, and the card
        # shows no error (the other wake-up or bedtime says how it went)
        h2, _, _ = self.make(result={"error": "I'm already waking him up or putting him to bed", "busy": True})
        h2.dummy("wake")
        self.settle(h2)
        self.assertIsNone(h2.snapshot()["cards"]["dummy"]["error"])

    def test_once_he_is_up_there_is_nothing_to_wake_and_no_old_failure(self):
        state = {"up": False}
        h, clock = hub({"dummy": lambda: dict(state)})
        h._waker = lambda: {"error": "Dummy's app didn't come up within 90 s"}
        h.refresh(force=True)
        h.dummy("wake")
        self.settle(h)
        self.assertEqual(h.snapshot()["cards"]["dummy"]["error"]["text"], "Dummy's app didn't come up within 90 s")
        state["up"] = True  # he came up after all (or by hand)
        h.refresh(force=True)
        self.assertEqual(h.snapshot()["cards"]["dummy"],
                         {"up": True, "can_wake": False, "waking": False, "error": None})
        state["up"] = False
        h.refresh(force=True)
        self.assertIsNone(h.snapshot()["cards"]["dummy"]["error"])  # cleared, not back

    def test_a_wake_up_given_up_on_doesnt_flap_the_card(self):
        first, second = threading.Event(), threading.Event()
        gates = iter([first, second])
        h, clock = hub({"dummy": lambda: {"up": False}})

        def waker():
            next(gates).wait(5)
            return {"error": "stalled"}
        h._waker = waker
        h.refresh(force=True)
        h.dummy("wake")
        clock.t += lab_hub.WAKE_S + 1  # given up on: the card stops saying waking
        self.assertFalse(h.snapshot()["cards"]["dummy"]["waking"])
        h.dummy("wake")  # a new tap is let through (Dummy's own lock still keeps it to one)
        self.assertTrue(h.snapshot()["cards"]["dummy"]["waking"])
        first.set()  # the old one ends: the new one still owns the card
        time.sleep(0.1)
        self.assertEqual(h.snapshot()["cards"]["dummy"]["waking"], True)
        self.assertIsNone(h.snapshot()["cards"]["dummy"]["error"])
        second.set()
        self.settle(h)
        self.assertEqual(h.snapshot()["cards"]["dummy"]["error"]["text"], "stalled")

    def test_only_wake_and_only_when_it_is_on(self):
        h, calls, _ = self.make()
        for bad in ("sleep", None, "WAKE"):
            with self.assertRaises(ValueError):
                h.dummy(bad)
        plain, _ = hub({"dummy": lambda: {"up": True}})
        with self.assertRaises(KeyError):
            plain.dummy("wake")
        plain.refresh(force=True)
        self.assertEqual(plain.snapshot()["cards"]["dummy"], {"up": True})  # no can_wake
        self.assertEqual(calls, [])

    def test_the_probe_forgets_a_cached_down(self):
        from tablet.hub import ArmProbe
        probe = ArmProbe(now=lambda: 0.0)
        answers = iter([False, True])
        with mock.patch.object(ArmProbe, "_connect", side_effect=lambda url: next(answers)):
            self.assertFalse(probe("http://x:1"))
            self.assertFalse(probe("http://x:1"))  # cached a minute
            probe.forget()
            self.assertTrue(probe("http://x:1"))

    def test_build_wires_it_only_with_the_switch(self):
        robots = SimpleNamespace(dummy=object(), wake_for_hub=lambda: {"ok": True})
        tablet = FakeTablet()
        off = lab_hub.build({}, version="jv", tablet=tablet, robots=robots, parse=BuildTests.parse)
        self.assertIsNone(off._waker)
        on = lab_hub.build({"APPY_HUB_WAKE": "1"}, version="jv", tablet=tablet, robots=robots,
                           parse=BuildTests.parse)
        self.assertIs(on._waker, robots.wake_for_hub)
        self.assertFalse(on.wake_busy())
        busy = SimpleNamespace(dummy=object(), wake_for_hub=lambda: {}, dummy_busy=lambda: True)
        self.assertTrue(lab_hub.build({"APPY_HUB_WAKE": "1"}, version="jv", tablet=tablet, robots=busy,
                                      parse=BuildTests.parse).wake_busy())
        no_dummy = lab_hub.build({"APPY_HUB_WAKE": "1"}, version="jv", tablet=tablet,
                                 robots=SimpleNamespace(dummy=None), parse=BuildTests.parse)
        self.assertIsNone(no_dummy._waker)


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Tablet(Path(self.tmp.name), probe=lambda url: False)
        self.assertTrue(self.t.start("127.0.0.1", 0))

    def tearDown(self):
        self.t.stop()
        self.tmp.cleanup()

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.t.port, timeout=10)
        conn.request("GET", path)
        resp = conn.getresponse()
        body = json.loads(resp.read())
        conn.close()
        return resp.status, body

    def post(self, path, data):
        conn = http.client.HTTPConnection("127.0.0.1", self.t.port, timeout=10)
        conn.request("POST", path, json.dumps(data), {"Content-Type": "application/json"})
        resp = conn.getresponse()
        body = json.loads(resp.read())
        conn.close()
        return resp.status, body

    def test_the_overlays_twin(self):
        seen = []
        ui = bridge(on_user_text=seen.append)
        h = LabHub({})
        h.feed = UiFeed(ui)
        ui.add_tap(h.feed.on_ui)
        self.t.lab_hub = h
        ui.response("Hello.", "happy")
        status, body = self.get("/api/tablet/hub/ui?since=0")
        self.assertEqual(status, 200)
        self.assertTrue(body["reset"])
        first = dict(body["messages"][0])
        self.assertRegex(first.pop("_at"), r"^\d\d:\d\d$")  # each bubble's own time
        self.assertEqual(first, {"type": "response", "text": "Hello.", "expression": "happy"})
        self.assertEqual(self.post("/api/tablet/hub/ui", {"type": "user_text", "text": "hi"}), (200, {"ok": True}))
        self.assertEqual(seen, ["hi"])
        self.assertEqual(self.post("/api/tablet/hub/ui", {"type": "wake"})[0], 400)
        self.assertEqual(self.get("/api/tablet/hub/ui?since=x")[0], 400)

    def test_the_handover_routes(self):
        h, other = LabHub({}), Handover(mode=lambda: "banter", effort=lambda: "none")
        self.t.lab_hub = h
        self.assertEqual(self.get("/api/tablet/hub/handover")[0], 404)
        self.assertEqual(self.post("/api/tablet/hub/handover", other.export())[0], 404)
        h.handover = Handover(mode=lambda: "focus", effort=lambda: "low", on_chat=h.take)
        status, doc = self.get("/api/tablet/hub/handover")
        self.assertEqual((status, doc["mode"], doc["chat"]), (200, "focus", []))
        for _ in range(45):
            other.on_ui({"type": "response", "text": "ă" * 1000})
        other.on_ui({"type": "response", "text": "Print's done."})
        status, body = self.post("/api/tablet/hub/handover", other.export())  # the fullest one fits
        self.assertEqual((status, body["ok"]), (200, True))
        self.assertGreater(body["added"], 5)
        self.assertEqual(h.snapshot()["appy"]["lines"][-1]["text"], "Print's done.")
        self.assertGreater(self.get(f"/api/tablet/hub/handover?since={doc['rev']}")[1]["rev"], doc["rev"])
        self.assertEqual(self.post("/api/tablet/hub/handover", {"format": 9})[0], 400)
        self.assertEqual(self.get("/api/tablet/hub/handover?since=x")[0], 400)
        # from the LAN: only a paired device
        for method in ("GET", "POST"):
            self.assertEqual(guard(method, "/api/tablet/hub/handover", "192.168.0.69", "192.168.0.200:8003",
                                   None, "application/json", False)[0], 401)

    def test_the_strip_switch_route(self):
        h, _ = SwitchTests().make()
        self.t.lab_hub = h
        self.assertEqual(self.post("/api/tablet/hub/switch", {"name": "usb", "on": False}), (202, {"ok": True}))
        self.assertEqual(self.post("/api/tablet/hub/switch", {"name": "nope", "on": False})[0], 400)
        self.t.lab_hub = LabHub({})
        self.assertEqual(self.post("/api/tablet/hub/switch", {"name": "usb", "on": False})[0], 404)
        self.assertEqual(self.get("/api/tablet/hub/ui?since=0")[0], 404)  # no feed

    def test_the_project_route(self):
        h = LabHub({})
        h.desk_build = lambda slug, part: ({"payload": {"view": "project", "slug": slug, "part": part}}
                                           if slug == "dummy" else {"error": "No project", "status": 404})
        self.t.lab_hub = h
        self.assertEqual(self.get("/api/tablet/hub/desk?slug=dummy&part=spec"),
                         (200, {"view": "project", "slug": "dummy", "part": "spec"}))
        self.assertEqual(self.get("/api/tablet/hub/desk?slug=nope")[0], 404)
        self.assertEqual(self.get("/api/tablet/hub/desk")[0], 400)

    def get_raw(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.t.port, timeout=10)
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        return resp.status, resp.getheader("Content-Type"), body

    def post_raw(self, path, body: bytes, ctype="image/png", length=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.t.port, timeout=10)
        conn.putrequest("POST", path)
        conn.putheader("Content-Type", ctype)
        conn.putheader("Content-Length", str(len(body) if length is None else length))
        conn.endheaders()
        try:
            conn.send(body)
            resp = conn.getresponse()
            status, data = resp.status, json.loads(resp.read())
        finally:
            conn.close()
        return status, data

    def smartboard(self):
        from screenshots.library import Library
        from screenshots.smartboard import Smartboard
        root = Path(self.tmp.name)
        self.mine, self.boards = root / "mine", root / "boards"
        self.mine.mkdir()
        (self.mine / "wide.png").write_bytes(png(3000, 1500))
        h = LabHub({})
        h.library = Library(self.mine, self.boards, root / "cache")
        h.smartboard = Smartboard(root / "cache" / "pending.json", h.library)
        self.t.lab_hub = h
        return h

    def test_the_model_route(self):
        from bambu_model import BambuModel
        root = Path(self.tmp.name) / "models"
        root.mkdir()
        (root / "0123456789abcdef.stl").write_bytes(b"\x00stl\xff")
        (root / "printing.json").write_text("{}")
        h = LabHub({})
        self.t.lab_hub = h
        route = "/api/tablet/hub/model/"
        self.assertEqual(self.get(route + "0123456789abcdef")[0], 404)  # no Bambu Studio reader
        h.models = BambuModel(lambda: None, cache=root, proc=Path(self.tmp.name) / "proc")
        self.assertEqual(self.get_raw(route + "0123456789abcdef"),
                         (200, "application/octet-stream", b"\x00stl\xff"))
        for bad in ("f" * 16, "0123", "printing.json", "", "../models/printing", "0123456789abcdef.stl"):
            self.assertEqual(self.get(route + bad)[0], 404, bad)
        self.t.lab_hub = None
        self.assertEqual(self.get(route + "0123456789abcdef")[0], 404)

    def test_the_picture_routes(self):
        h = self.smartboard()
        item = h.library.items()[0]["id"]
        self.assertEqual(self.get(f"/api/tablet/hub/pictures/{item}")[0], 404)
        self.assertEqual(self.get(f"/api/tablet/hub/pictures/{item}/thumb")[0], 404)
        push = h.smartboard.push(item)
        status, ctype, raw = self.get_raw(f"/api/tablet/hub/pictures/{item}")
        self.assertEqual((status, ctype), (200, "image/png"))
        img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual((img.shape[1], img.shape[0]), (2048, 1024))
        conn = http.client.HTTPConnection("127.0.0.1", self.t.port, timeout=10)
        conn.request("GET", f"/api/tablet/hub/pictures/{item}")
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.getheader("Cache-Control"), "no-cache")
        status, ctype, raw = self.get_raw(f"/api/tablet/hub/pictures/{item}/thumb")
        self.assertEqual((status, ctype), (200, "image/jpeg"))
        self.assertLessEqual(max(cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR).shape[:2]), 256)
        self.assertEqual(self.post("/api/tablet/hub/smartboard/ack", {"ids": [push["id"]]}),
                         (200, {"ok": True, "acked": 1}))
        self.assertEqual(self.post("/api/tablet/hub/smartboard/ack", {"ids": "x"})[0], 400)
        self.assertEqual(self.post("/api/tablet/hub/smartboard/ack", {"ids": [], "reason": 5})[0], 400)
        h.smartboard = None
        self.assertEqual(self.get(f"/api/tablet/hub/pictures/{item}")[0], 404)
        self.assertEqual(self.post("/api/tablet/hub/smartboard/ack", {"ids": []})[0], 404)

    def test_a_full_board_says_so_in_its_ack(self):
        h = self.smartboard()
        fulls = []
        h.smartboard.on_full = lambda: fulls.append(1)
        push = h.smartboard.push(h.library.items()[0]["id"])
        self.assertEqual(self.post("/api/tablet/hub/smartboard/ack", {"ids": [push["id"]], "reason": "full"}),
                         (200, {"ok": True, "acked": 1}))
        self.assertEqual(fulls, [1])

    def test_reading_handwriting(self):
        from handwriting import READ_MAX, Reader
        from tests.test_look import FakeClient
        url = "/api/tablet/hub/read"
        self.assertEqual(self.post_raw(url, png(30, 20))[0], 404)
        h = self.t.lab_hub = LabHub({})
        self.assertEqual(self.post_raw(url, png(30, 20))[0], 404)
        h.reader = Reader(FakeClient(reply="play Intro"), "gemma")
        self.assertEqual(self.post_raw(url, png(30, 20)), (200, {"text": "play Intro"}))
        self.assertEqual(h.snapshot()["appy"]["lines"], [])  # not in the chat
        self.assertEqual(self.post_raw(url, b"GIF89a" + bytes(40))[0], 400)
        self.assertEqual(self.post_raw(url, png(30, 20), ctype="application/json")[0], 415)
        self.assertEqual(self.post_raw(url, png(10, 10)[:30], length=READ_MAX + 1)[0], 413)
        h.reader = Reader(FakeClient(error=TimeoutError()), "gemma")
        self.assertEqual(self.post_raw(url, png(30, 20)), (502, {"error": "couldn't read it"}))
        self.assertEqual(guard("POST", url, "192.168.0.69", "192.168.0.200:8003", None, "image/png", False)[0], 401)

    def test_page_upload_refusals(self):
        from screenshots.library import PAGE_MAX
        from tests.test_screenshots_library import crafted_png
        h = self.smartboard()
        status, body = self.post_raw("/api/tablet/hub/smartboard/page", png(300, 200))
        self.assertEqual(status, 201)
        self.assertTrue(body["ok"])
        self.assertRegex(body["id"], r"^b-smartboard-")
        self.assertEqual(len(list(self.boards.iterdir())), 1)
        self.assertEqual(self.post_raw("/api/tablet/hub/smartboard/page", b"GIF89a" + b"\0" * 64)[0], 400)
        self.assertEqual(self.post_raw("/api/tablet/hub/smartboard/page", crafted_png(50000, 10))[0], 400)
        status, body = self.post_raw("/api/tablet/hub/smartboard/page", png(10, 10)[:30], length=PAGE_MAX + 1)
        self.assertEqual(status, 413)
        self.assertEqual(self.post_raw("/api/tablet/hub/smartboard/page", png(10, 10),
                                       ctype="application/json")[0], 415)
        self.assertEqual(len(list(self.boards.iterdir())), 1)
        h.smartboard = None
        self.assertEqual(self.post_raw("/api/tablet/hub/smartboard/page", png(10, 10))[0], 404)
        self.assertEqual(len(list(self.boards.iterdir())), 1)

    def test_the_drops_routes(self):
        h = lab_hub.build({}, version="jv", tablet=self.t, parse=BuildTests.parse)
        image = self.t.store.add_image("look", png(), "the laptop screen · 11:52")
        snippet = self.t.store.add_text("text", "```python\nprint(1)\n```", caption="print(1)")
        hidden = self.t.store.add_image("look", png(), "not shown", show=False)
        h.refresh(force=True)
        status, body = self.get("/api/tablet/hub")
        self.assertEqual([i["id"] for i in body["cards"]["drops"]["items"]], [snippet["id"], image["id"]])
        status, ctype, raw = self.get_raw(f"/api/tablet/hub/drops/{image['id']}")
        self.assertEqual((status, ctype), (200, "image/jpeg"))
        self.assertEqual(raw, (self.t.store.root / image["file"]).read_bytes())
        self.assertEqual(self.get(f"/api/tablet/hub/drops/{snippet['id']}"),
                         (200, {"id": snippet["id"], "type": "code", "caption": "print(1)",
                                "blocks": [{"t": "code", "text": "print(1)"}], "text": "print(1)"}))
        self.assertEqual(self.get(f"/api/tablet/hub/drops/{hidden['id']}")[0], 404)
        self.assertEqual(self.get(f"/api/tablet/hub/drops/{image['id']}/{hidden['file']}")[0], 404)
        self.assertEqual(self.get("/api/tablet/hub/drops/..%2Findex.json")[0], 404)
        # pruned between finding it and reading it (something new was shown): a 404, not a 500
        with mock.patch.object(h, "drop", return_value=self.t.store.root / "gone.jpg"):
            self.assertEqual(self.get(f"/api/tablet/hub/drops/{image['id']}")[0], 404)
        self.t.lab_hub = None
        self.assertEqual(self.get(f"/api/tablet/hub/drops/{image['id']}")[0], 404)

    def test_the_dummy_route(self):
        h, calls, _ = WakeTests().make()
        self.t.lab_hub = h
        self.assertEqual(self.post("/api/tablet/hub/dummy", {"action": "sleep"})[0], 400)
        self.assertEqual(self.post("/api/tablet/hub/dummy", {"action": "wake"}), (202, {"ok": True}))
        for _ in range(100):
            if calls:
                break
            time.sleep(0.02)
        self.assertEqual(calls, ["wake"])
        h.wake_busy = lambda: True
        self.assertEqual(self.post("/api/tablet/hub/dummy", {"action": "wake"})[0], 409)
        self.t.lab_hub = LabHub({})
        self.assertEqual(self.post("/api/tablet/hub/dummy", {"action": "wake"})[0], 404)
        args = ("POST", "/api/tablet/hub/dummy", "192.168.0.50", "192.168.0.200:8003", None,
                "application/json")
        self.assertEqual(guard(*args, False)[0], 401)

    def test_the_drops_need_pairing_from_the_lan(self):
        args = ("GET", "/api/tablet/hub/drops/s1-abc", "192.168.0.50", "192.168.0.200:8003", None, None)
        self.assertEqual(guard(*args, False)[0], 401)
        self.assertIsNone(guard(*args, True))

    def test_no_hub_no_route(self):
        self.assertEqual(self.get("/api/tablet/hub")[0], 404)
        self.assertEqual(self.get("/api/tablet/hub/wait?since=1")[0], 404)

    def test_the_snapshot_and_the_wait(self):
        h = LabHub({"printer": lambda: {"percent": 46}}, version="jv4.5.7")
        h.refresh(force=True)
        self.t.lab_hub = h
        status, body = self.get("/api/tablet/hub")
        self.assertEqual(status, 200)
        self.assertEqual(body["cards"], {"printer": {"percent": 46}})
        threading.Timer(0.05, lambda: h.on_ui({"type": "response", "text": "hi"})).start()
        status, body2 = self.get(f"/api/tablet/hub/wait?since={body['v']}")
        self.assertEqual(status, 200)
        self.assertGreater(body2["v"], body["v"])
        self.assertEqual(self.get("/api/tablet/hub/wait?since=x")[0], 400)


if __name__ == "__main__":
    unittest.main()
