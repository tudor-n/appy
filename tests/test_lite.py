"""The lite Appy (lite.py): standby and active, who's told what and when, and what he won't do.
Everything he reaches is a fake: no model, memory service, printer, strip or port but loopback's."""
import http.client
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import lite as lite_mod
import printer_news
import startup
import tools
from compaction import SUMMARY_ACK, SUMMARY_PREFIX
from handover import Handover
from lite import KEEP_DUMMY_ON, LEASE_S, QUIET_S, GuardedStrip, Lite
from power_strip import PowerStrip
from printer import Event, Told
from printer_news import PrinterNews
from self_block import self_block
from tests.fakes import prompt_sent, FakeClient, capture_stdout, text_chunk

FINISHED = Event("finished", "J1", "gripper_v3", 0, None)
ROOT = Path(__file__).resolve().parents[1]


class FakePrinter:
    def __init__(self, data):
        self.told, self.on_event, self.state = Told(data / "told.json"), None, "finished"

    def summary(self):
        return {"state": self.state, "job": "J1", "file": "gripper_v3", "percent": 100, "minutes_left": 0,
                "layer": 1, "layers": 1, "error": None}

    def status_json(self):
        return json.dumps(self.summary())

    def schemas(self):
        return [{"type": "function", "function": {"name": "printer_status", "description": "",
                                                  "parameters": {"type": "object", "properties": {}}}}]

    def start(self): ...
    def stop(self): ...


class FakeHttp:
    """The memory service (desk and memory) on the Mac: every call is recorded."""

    def __init__(self, items=()):
        self.calls, self.items, self.down = [], list(items), False

    def _answer(self, method, path, **kw):
        self.calls.append((method, path))
        if self.down:
            raise ConnectionError("no Mac")
        body = {"core": "He likes tea.", "index": "", "items": self.items, "projects": [], "view": "agenda"}
        return SimpleNamespace(status_code=200, is_success=True, text="", json=lambda: body,
                               raise_for_status=lambda: None)

    def get(self, path, **kw):
        return self._answer("GET", path, **kw)

    def post(self, path, **kw):
        return self._answer("POST", path, **kw)

    def request(self, method, path, **kw):
        return self._answer(method, path, **kw)


class LiteCase(unittest.TestCase):
    def setUp(self):
        self.out = capture_stdout(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.addCleanup(tools.reset_mode)
        for setter in (tools.set_memory, tools.set_desk, tools.set_power_strip, tools.set_led_strip,
                       tools.set_printer, tools.set_dj):
            self.addCleanup(setter, None)
        self.t = 1000.0
        self.strip_calls = []
        self.make()

    def make(self, items=(), scripts=None, memory=True, fifi=None):
        from memory_client import MemoryClient
        self.http = FakeHttp(items)
        self.client = FakeClient(scripts or [], responder=None if scripts else
                                 lambda kw: iter([text_chunk("[neutral] Sure thing.")]))

        def run(cmd, **kw):
            self.strip_calls.append(cmd[2:])
            out = {"outlets": {"soldering_iron": False, "dummy": True, "lamp": True}}
            return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")
        strip = PowerStrip("strip", [{"name": n} for n in ("soldering_iron", "dummy", "lamp")], run=run)
        self.printer = FakePrinter(self.data)
        self.lite = Lite(client=self.client, model="m", prompt="You are Appy.",
                         memory=MemoryClient(self.http, "x") if memory else None, printer=self.printer,
                         power_strip=strip, env={}, data=self.data, clock=lambda: self.t,
                         now=lambda: datetime(2026, 12, 22, 14, 0), preheat=False, fifi=fifi)
        self.said = []
        self.lite.ui.add_tap(lambda m: m.get("type") == "response" and self.said.append(m["text"]))

    def role(self, active=True, here=True, planned=True, **more):
        return self.lite.on_role({"active": active, "here": here, "planned": planned, **more})

    def run_for(self, seconds, step=0.5, renew=True):
        """Time passes: the ticker's and the worker's work, hub-server repeating the role."""
        end = self.t + seconds
        while self.t < end:
            self.t += step
            if renew and self.lite.role._active:
                self.role(True, self.lite.role._here)
            self.lite.tick()
            while self.lite.step():
                pass

    def type(self, text):
        self.lite.hub.feed.act({"type": "user_text", "text": text})


class FifiCardTests(LiteCase):
    """Fifi's card with the workstation off: the lite one asks her himself, and only looks."""

    def setUp(self):
        super().setUp()
        from robots.fifi import Fifi
        from robots.link import RobotLink
        from tests.fake_fifi import FakeFifi
        self.fifi = FakeFifi()
        self.addCleanup(self.fifi.close)
        self.make(fifi=Fifi(RobotLink("fifi", self.fifi.url)))

    def card(self):
        self.lite.fifi_watch.poll()
        self.lite.hub.refresh(force=True)
        return self.lite.hub.snapshot()["cards"].get("fifi")

    def test_on_standby_she_isnt_asked(self):
        self.assertIsNone(self.card())
        self.assertEqual(self.fifi.requests, [])

    def test_her_card(self):
        self.role(True)
        card = self.card()
        self.assertEqual((card["up"], card["doing"], card["battery_pct"]), (True, "standing", 82))

    def test_she_was_charging_as_the_workstation_went_off(self):
        self.fifi.battery = 97
        self.role(True, cards={"fifi": {"up": True, "charging": True, "battery_pct": None}})
        self.assertEqual((self.card()["charging"], self.card()["battery_pct"]), (True, None))

    def test_odd_cards_from_the_other_one(self):
        for odd in (None, 3, "x", []):
            self.role(False)
            self.role(True, cards={"fifi": odd})
        self.assertFalse(self.card()["charging"])

    def test_he_only_looks(self):
        self.fifi.battery = 5
        self.role(True)
        self.card()
        self.run_for(10)
        self.assertEqual(self.said, [])
        self.assertNotIn("fifi", json.dumps([t["function"]["name"] for t in self.lite.agent.tools]))

    def test_without_her_address(self):
        self.make()
        self.role(True)
        self.assertIsNone(self.lite.fifi_watch)
        self.lite.hub.refresh(force=True)
        self.assertNotIn("fifi", self.lite.hub.snapshot()["cards"])


class LabPollersTests(unittest.TestCase):
    """The NAS's and the Mac's cards: ssh to the Mac only with LITE_MAC_SSH."""

    def mac(self, env):
        hosts = []
        with mock.patch("lab_hosts.http_json", return_value={"data": []}), \
                mock.patch("lab_hosts.ssh_run", side_effect=lambda host, s: hosts.append(host) or ""):
            pollers = lite_mod.lab_pollers({"NAS_URL": "", **env})
            for p in pollers:
                p.poll()
        return [p.name for p in pollers], hosts

    def test_no_ssh_by_default(self):
        self.assertEqual(self.mac({}), (["mac"], []))
        self.assertEqual(self.mac({"MAC_SSH": "macmini"}), (["mac"], []))  # the workstation's own login
        self.assertEqual(self.mac({"LITE_MAC_SSH": " "}), (["mac"], []))

    def test_ssh_with_a_key_of_his_own(self):
        self.assertEqual(self.mac({"LITE_MAC_SSH": "macmini-stats", "MAC_SSH": "macmini"}),
                         (["mac"], ["macmini-stats"]))

    def test_never_the_workstation(self):
        self.assertEqual([p.name for p in lite_mod.lab_pollers({})], ["nas", "mac"])


class StandbyTests(LiteCase):
    def test_a_quiet_minute_calls_nothing(self):
        self.printer.on_event(FINISHED)
        for _ in range(60):
            self.run_for(1)
            self.lite.hub.refresh()
        self.lite.handover.receive(self.other().export())  # the workstation's chat comes in too
        self.run_for(5)
        self.assertEqual((self.client.calls, self.http.calls, self.strip_calls), ([], [], []))
        self.assertIn("printer", self.lite.hub.snapshot()["cards"])

    def test_its_defaults_dont_replace_the_workstations_settings(self):
        got = []
        there = Handover(mode=lambda: "focus", effort=lambda: "low", on_settings=lambda *a: got.append(a))
        there.receive(self.lite.handover.export())  # lite just started
        self.assertEqual(got, [])
        self.lite.handover.receive(there.export())
        doc = self.lite.handover.export()
        self.assertEqual((doc["mode"], doc["effort"]), ("focus", "low"))
        self.lite._set_effort("high")
        back = Handover(mode=lambda: "banter", effort=lambda: "none", on_settings=lambda *a: got.append(a))
        back.receive(self.lite.handover.export())
        self.assertEqual(got, [("focus", "high")])

    def other(self):
        other = Handover(mode=lambda: "focus", effort=lambda: "low")
        other.on_ui({"type": "transcript", "text": "my cat is Mia"})
        other.on_ui({"type": "response", "text": "Noted, Mia."})
        return other

    def test_the_board_cant_use_him(self):
        for call in (lambda: self.type("hi"), lambda: self.lite.hub.feed.act({"type": "desk_done", "id": "t-1"})):
            with self.assertRaises(LookupError):
                call()
        self.role(cards={"home": {"led": None, "outlets": {"lamp": True}}})
        self.role(active=False)
        with self.assertRaises(LookupError):
            self.lite.hub.switch("lamp", False)
        self.assertEqual(self.said, [])

    def test_silence_from_hub_server_ends_it(self):
        self.role()
        self.run_for(1)
        self.run_for(LEASE_S - 2, renew=False)
        self.assertTrue(self.lite.role.active)
        self.run_for(2, renew=False)
        self.assertFalse(self.lite.role.active)
        self.assertFalse(self.lite._was_active)  # and his log is put away

    def test_no_heavy_library_is_needed(self):
        code = ("import sys\n"
                "class B:\n"
                " def find_spec(self,n,p=None,t=None):\n"
                "  if n.split('.')[0] in {'cv2','torch','onnxruntime','sounddevice','faster_whisper',"
                "'kokoro_onnx','transformers'}: raise ImportError('blocked '+n)\n"
                "sys.meta_path.insert(0,B())\n"
                "import lite, tablet.hub, tablet.server\n"
                "from presence.state import led_on\n")
        got = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(got.returncode, 0, got.stderr[-400:])


class HandwritingTests(LiteCase):
    def test_he_reads_the_boards_handwriting(self):
        reader = self.lite.hub.reader
        self.assertIs(reader.client, self.client)
        self.assertEqual((reader.model, reader.hints()), ("m", ""))  # no music here: no library

    def test_with_music_his_artists_go_along(self):
        self.lite.music = SimpleNamespace(library=SimpleNamespace(artists=lambda: ["The xx", "AC/DC"]))
        self.assertEqual(self.lite.hub.reader.hints(), "The xx, AC/DC")


class ActiveTests(LiteCase):
    def test_he_answers_as_himself(self):
        self.lite.handover.receive(StandbyTests.other(self).export())
        self.role()
        self.type("what's my cat called?")
        self.run_for(1)
        self.assertEqual(self.said[-1], "Sure thing.")
        sent = self.client.calls[0]["messages"]
        self.assertIn("He likes tea.", prompt_sent(self.client.calls[0]))
        self.assertIn(lite_mod.lite_prompt(False), prompt_sent(self.client.calls[0]))
        self.assertIn("[Earlier, on the workstation or here: a record", sent[3]["content"])
        self.assertEqual(tools.current_mode(), "focus")  # as the workstation's was left
        names = {t["function"]["name"] for t in self.client.calls[0]["tools"]}
        self.assertIn("desk_add", names)
        self.assertIn("power_strip_switch", names)
        for absent in ("play_music", "music_control", "look", "apps", "send_screenshot", "claude_usage",
                       "whiteboard", "dummy", "dummy_power", "show_on_tablet", "take_break"):
            self.assertNotIn(absent, names)
        self.assertIn("needs the Appy on the workstation", self.lite._run_tool("look", "{}"))

    def test_a_forced_call_is_only_for_what_he_has(self):
        self.role()
        for name, forced in (("look", False), ("printer_status", True)):
            before = len(self.client.calls)
            with mock.patch.object(tools, "forced_call", lambda *a, **k: tools.ForcedCall(name, {})):
                self.type("go on")
                self.run_for(1)
            self.assertEqual(self.client.calls[before].get("tool_choice") == "required", forced, name)
        result = [m for m in self.client.calls[-1]["messages"] if m["role"] == "tool"][-1]["content"]
        self.assertIn("gripper_v3", result)  # the real read, not an error the model papers over

    def test_a_question_back_about_his_own_weather_is_forced(self):
        self.role()
        for reply, forced in (("Evening, sir. Snowing out there.", True), ("Evening, sir.", False)):
            self.lite.agent.record_said("hey", reply, "neutral")
            before = len(self.client.calls)
            self.type("what's it reading?")
            with mock.patch.dict(tools.TOOL_MAP, get_weather=lambda day=0: '{"error":"offline"}'):
                self.run_for(1)
            self.assertEqual(self.client.calls[before].get("tool_choice") == "required", forced, reply)

    def test_a_remark_about_the_song_playing_gets_the_song(self):
        self.role()
        now = {"state": "playing", "title": "Paper Comets", "artist": "Mira Vale"}
        tools.set_dj(SimpleNamespace(music_control=lambda action: json.dumps(now), riff_state=lambda: "playing"))
        for text, told in (("that's my jam", True), ("how tall is a giraffe", False)):
            self.type(text)
            self.run_for(1)
            sent = self.client.calls[-1]
            self.assertEqual("Paper Comets by Mira Vale" in sent["messages"][-1]["content"], told, text)
            self.assertNotEqual(sent.get("tool_choice"), "required")

    def test_he_never_pretends_to_play_music(self):
        self.role()
        for text in ("play my liked songs", "play some music", "play Creep by Radiohead"):
            self.type(text)
            self.run_for(1)
            self.assertEqual(self.said[-1], lite_mod.NO_MUSIC, text)
        self.assertEqual(self.client.calls, [])  # nobody to claim it plays
        self.assertEqual(self.lite.agent.messages[-1]["content"], lite_mod.NO_MUSIC)
        self.assertEqual(self.lite.status.state, "idle")
        for text, told in (("get the music going again", True), ("skip this one", True), ("put on some jazz", True),
                           ("what's playing?", True), ("how's the printer?", False),
                           ("add solder to my list", False)):
            before = len(self.client.calls)
            self.type(text)
            self.run_for(1)
            sent = self.client.calls[before]["messages"][-1]["content"]
            self.assertEqual(lite_mod.NO_MUSIC_HINT in sent, told, text)

    def test_the_cards_are_there_before_he_has_read_them(self):
        home = {"led": None, "outlets": {"lamp": True, "dummy": True}}
        self.role(cards={"home": home, "todo": {"total": 0, "items": []}, "agents": [1], "printer": {"state": "x"}})
        snap = self.lite.hub.snapshot()
        self.assertEqual(snap["cards"]["home"], home)
        self.assertIn("home", snap["stale"])
        self.assertNotIn("agents", snap["cards"])
        self.assertNotIn("dummy", snap["cards"])
        self.lite.hub.refresh()
        self.assertNotIn("home", self.lite.hub.snapshot()["stale"])

    def test_going_to_standby_lets_the_answer_finish(self):
        def answer(kw):
            self.role(active=False)
            return iter([text_chunk("[neutral] Still here.")])
        self.client.responder = answer
        self.role()
        self.type("hi")
        self.run_for(1)
        self.assertEqual(self.said, ["Still here."])
        self.assertEqual(self.lite.handover.export()["chat"][-1]["text"], "Still here.")
        self.assertFalse(self.lite._was_active)

    def test_dummys_outlet_stays_on(self):
        strip = self.lite.power
        for outlet, off in (("dummy", False), ("Dummy ", "off"), ("all", False), ("dummy", "false")):
            self.assertEqual(json.loads(strip.switch(outlet, off)), {"error": KEEP_DUMMY_ON})
        self.assertEqual(self.strip_calls, [])
        for outlet, on in (("dummy", True), ("lamp", False), ("all", "on")):
            self.assertNotIn("error", json.loads(strip.switch(outlet, on)))
        self.assertIsInstance(strip, GuardedStrip)
        self.role()
        self.lite.hub.refresh()
        self.lite.hub.switch("dummy", False)  # from the board's POWER panel
        for _ in range(100):
            if self.lite.hub.snapshot()["cards"]["strip"]["error"]:
                break
            time.sleep(0.02)
        self.assertIn("stays on", json.dumps(self.lite.hub.snapshot()["cards"]["strip"]["error"]))
        self.assertNotIn(["off", "dummy"], self.strip_calls)


class GoodbyeTests(LiteCase):
    def feed(self):
        return [m for _, m in self.lite.hub.feed._items if m["type"] in ("response", "goodbye")]

    def test_a_typed_goodbye_is_told_after_the_reply(self):
        self.role()
        self.type("Good night, Appy")
        self.run_for(1)
        self.assertEqual([m["type"] for m in self.feed()], ["response", "goodbye"])
        self.assertEqual(self.feed()[1]["why"], "said")
        self.assertAlmostEqual(self.feed()[1]["at"], time.time(), delta=5)
        fresh = self.lite.hub.feed.wait(-1, "", 0)  # a board that loads later isn't told again
        self.assertNotIn("goodbye", [m["type"] for m in fresh["messages"]])

    def test_anything_else_isnt(self):
        self.role()
        for text in ("good night's sleep", "good night, and set an alarm for seven"):
            self.type(text)
            self.run_for(1)
        self.assertNotIn("goodbye", [m["type"] for m in self.feed()])

    def test_not_after_a_failed_turn(self):
        def answer(kw):
            raise ConnectionError("no Mac")
        self.client.responder = answer
        self.role()
        self.type("bye")
        self.run_for(1)
        self.assertEqual([m["type"] for m in self.feed()], ["response"])  # the apology

    def test_not_when_he_typed_more(self):
        self.role()
        self.type("bye")
        self.type("wait, how's the print?")
        self.run_for(1)
        self.assertEqual([m["type"] for m in self.feed()], ["response", "response"])

    def test_not_when_the_board_was_handed_back_meanwhile(self):
        def answer(kw):
            self.role(active=False)
            return iter([text_chunk("[neutral] Night.")])
        self.client.responder = answer
        self.role()
        self.type("good night")
        self.run_for(1)
        self.assertEqual([m["type"] for m in self.feed()], ["response"])

    def test_a_failure_to_tell_never_breaks_the_turn(self):
        self.role()
        with mock.patch.object(self.lite.hub.feed, "push", side_effect=RuntimeError("no")):
            self.type("bye")
            self.run_for(1)
        self.assertEqual(self.said, ["Sure thing."])
        self.assertEqual(self.lite.status.state, "idle")


class TellingTests(LiteCase):
    REMINDER = {"id": "t-1", "text": "call the dentist", "remind": "2026-12-22 11:30", "project": None}

    def announced(self):
        return [c["messages"][-1]["content"] for c in self.client.calls]

    def test_held_while_the_screensaver_is_on_then_told_once_together(self):
        self.make(items=[self.REMINDER])
        self.role(here=False)
        self.printer.on_event(FINISHED)
        self.run_for(300)
        self.assertEqual(self.client.calls, [])
        self.assertFalse(self.printer.told.has("J1", "finished"))
        self.assertEqual(self.lite.handover.export()["told"], {"prints": {}, "reminders": {}})
        self.role(here=True)
        self.run_for(3)
        self.assertEqual(len(self.client.calls), 1)
        self.assertIn("gripper_v3", self.announced()[0])
        self.assertIn("call the dentist", self.announced()[0])
        self.assertNotIn("while he was out", self.announced()[0])
        self.assertEqual(self.lite.handover.export()["told"],
                         {"prints": {"J1": ["finished"]}, "reminders": {"t-1": "2026-12-22 11:30"}})
        self.run_for(300)
        self.assertEqual(len(self.client.calls), 1)

    def test_live_news_is_told_as_it_happens(self):
        self.role()
        self.run_for(5)
        self.printer.on_event(FINISHED)
        self.run_for(2)
        self.assertEqual(self.said, ["Sure thing."])

    def test_the_screensaver_coming_on_before_the_line_is_out_keeps_it_untold(self):
        def answer(kw):
            self.role(here=False)
            return iter([text_chunk("[neutral] Print's done.")])
        self.client.responder = answer
        self.role()
        self.printer.on_event(FINISHED)
        self.run_for(2)
        self.assertFalse(self.printer.told.has("J1", "finished"))
        self.client.responder = lambda kw: iter([text_chunk("[neutral] Print's done.")])
        self.role(here=True)
        self.run_for(2)
        self.assertTrue(self.printer.told.has("J1", "finished"))

    def test_an_unplanned_takeover_waits_a_minute(self):
        self.printer.on_event(FINISHED)
        self.role(planned=False)
        self.run_for(QUIET_S - 1)
        self.assertEqual(self.client.calls, [])
        self.type("hi")  # him it answers at once
        self.run_for(0.5)
        self.assertEqual(len(self.client.calls), 1)
        self.run_for(3)
        self.assertEqual(len(self.client.calls), 2)

    def test_told_by_the_workstation_is_not_told_again(self):
        self.printer.on_event(FINISHED)
        there = Told(self.data / "there.json")
        there.add("J1", "finished")
        self.run_for(1)
        self.lite.handover.receive(Handover(mode=lambda: "banter", effort=lambda: "none", told=there).export())
        self.role()
        self.run_for(60)
        self.assertEqual(self.client.calls, [])

    def test_a_pause_since_resumed_is_old_news(self):
        self.role(here=False)
        self.printer.on_event(Event("paused", "J1", "gripper_v3", 40, "out of filament"))
        self.run_for(10)
        self.printer.state = "printing"
        self.role(here=True)
        self.run_for(10)
        self.assertEqual(self.client.calls, [])

    def test_without_the_model_he_still_says_it_once(self):
        def down(kw):
            raise ConnectionError("no Mac")
        self.client.responder = down
        self.role()
        self.printer.on_event(FINISHED)
        self.run_for(400)
        self.assertEqual(len(self.said), 2, self.said)  # that the model is out of reach, and the news
        self.assertEqual(self.said[-1], "The 3D printer finished gripper_v3.")
        self.assertTrue(self.printer.told.has("J1", "finished"))


    def test_told_as_the_workstation_takes_over_counts(self):
        def answer(kw):
            self.role(active=False, here=True)
            return iter([text_chunk("[neutral] Print's done.")])
        self.client.responder = answer
        self.role()
        self.printer.on_event(FINISHED)
        self.run_for(2)
        self.assertEqual(self.said, ["Print's done."])
        self.assertEqual(self.lite.handover.export()["told"]["prints"], {"J1": ["finished"]})

    def test_a_pause_the_workstation_told_isnt_told_again_but_the_next_one_is(self):
        paused = Event("paused", "J1", "gripper_v3", 40, "out of filament")
        self.printer.state = "paused"
        self.printer.on_event(paused)
        self.run_for(1)
        there = Told(self.data / "there.json")
        news = PrinterNews(lambda *a: None, lambda: "banter", lambda: True, there, quiet_s=0)
        with mock.patch.object(printer_news, "SETTLE_S", 0):
            news.event(paused)
            news.tick()
            news.result(True)
        self.lite.handover.receive(Handover(mode=lambda: "banter", effort=lambda: "none", told=there).export())
        self.role()
        self.run_for(60)
        self.assertEqual(self.client.calls, [])
        self.lite.news._wall = lambda: time.time() + 60
        self.printer.on_event(paused)
        self.lite.news.told("J1", there.export()["J1"][0])  # the old pause's mark, come late
        self.run_for(10)
        self.assertEqual(len(self.client.calls), 1)

    def test_a_start_since_cancelled_is_old_news(self):
        self.role(here=False)
        self.printer.on_event(Event("started", "J1", "gripper_v3", 40, None))
        self.run_for(10)
        self.printer.state = "cancelled"
        self.role(here=True)
        self.run_for(10)
        self.assertEqual(self.client.calls, [])

    def test_focus_keeps_a_finish_for_banter(self):
        tools.set_mode("focus")
        self.role()
        self.printer.on_event(FINISHED)
        self.run_for(30)
        self.assertEqual(self.client.calls, [])
        tools.set_mode("banter")
        self.run_for(5)
        self.assertEqual(len(self.client.calls), 1)


class StintTests(LiteCase):
    """What must hold over weeks: one stint after another."""

    def test_he_is_told_what_he_is_and_where_he_runs(self):
        self.role()
        self.run_for(1)
        self.type("hi")
        self.run_for(1)
        system = prompt_sent(self.client.calls[0])
        said = self_block(lite=True, board=True, presence=False, openers=False, alarms=True, printer=True,
                          claude=False, handwriting=True, lite_ready=False)
        self.assertIn(said, system)
        self.assertLess(system.index(startup.version_line(self.lite.version)), system.index(said))
        self.assertLess(system.index(said), system.index("[Right now]"))

    def test_the_latest_journal_news_is_in_his_prompt(self):
        answer, reads = self.http._answer, []

        def desk(method, path, **kw):
            body = {"/desk/projects": {"projects": [{"slug": "arm", "title": "Robot arm"}]},
                    "/desk/read": {"text": "## 2026-12-21\n- Pump replaced."}}.get(path)
            if body is None:
                return answer(method, path, **kw)
            reads.append(path)
            return SimpleNamespace(status_code=200, json=lambda: body)
        self.http._answer = desk
        self.role()
        self.run_for(1)
        self.type("hi")
        self.run_for(1)
        self.assertIn("arm | Robot arm\n  latest: 21 Dec: Pump replaced.\n",
                      prompt_sent(self.client.calls[0]))
        self.run_for(200)  # not read again while the stint lasts
        self.assertEqual(reads.count("/desk/read"), 1)

    def test_the_mac_away_at_the_takeover_is_asked_again(self):
        self.http.down = True
        self.role()
        self.run_for(5)
        self.http.down = False
        self.run_for(70)
        self.type("hi")
        self.run_for(1)
        self.assertIn("He likes tea.", prompt_sent(self.client.calls[0]))
        calls = len(self.http.calls)
        self.run_for(200)
        self.assertNotIn(("GET", "/context"), self.http.calls[calls:])

    def test_the_history_stays_small_without_a_model_call(self):
        for day in range(30):
            self.lite.turns.put(("handover", [{"who": w, "at": 1e9 + day * 1000 + i, "text": f"line {day} " + "word " * 60}
                                              for i in range(20) for w in ("you", "appy")]))
            self.lite.step()
        self.assertEqual(self.client.calls, [])
        self.assertLess(self.lite.agent.context_tokens(), self.lite.agent.compact_at)
        self.assertIn("line 29", self.lite.agent.messages[-2]["content"])
        self.assertEqual([m["role"] for m in self.lite.agent.messages[:3]], ["system", "user", "assistant"])

    def test_a_question_cut_off_by_the_switch_reaches_the_next_turn(self):
        there = Handover(mode=lambda: "banter", effort=lambda: "none")
        there.on_ui({"type": "transcript", "text": "add solder to my list"})
        self.lite.handover.receive(there.export())
        self.role()
        self.run_for(1)
        self.assertEqual(self.client.calls, [])  # not run again by itself: it may have been done
        self.type("did you add it?")
        self.run_for(1)
        sent = [str(m["content"]) for m in self.client.calls[0]["messages"]]
        self.assertTrue(any("add solder to my list\n(You were cut off here" in m for m in sent))
        self.type("hm")
        self.run_for(1)
        self.assertEqual(str(self.client.calls[1]["messages"]).count("You were cut off here"), 1)

    def summary(self):
        self.lite.agent.messages[1:1] = [{"role": "user", "content": SUMMARY_PREFIX + "GOAL: the gripper tonight"},
                                         {"role": "assistant", "content": SUMMARY_ACK}]

    def test_an_old_stints_summary_is_dropped_a_fresh_one_kept(self):
        for away, kept in ((60, True), (lite_mod.SUMMARY_KEPT_S, False)):
            self.role()
            self.run_for(1)
            if away == 60:
                self.summary()
            self.role(active=False)
            self.run_for(1)
            self.run_for(away, step=away / 4)
            self.role()
            self.run_for(1)
            self.assertEqual("GOAL: the gripper" in str(self.lite.agent.messages), kept)
            self.role(active=False)
            self.run_for(1)

    def test_a_compaction_reads_the_memory_again(self):
        self.role()
        self.run_for(1)
        notes, calls = self.lite.notes, len(self.http.calls)
        self.lite.agent.maybe_compact = lambda force=False: True
        self.lite._compact()
        self.assertIn(("GET", "/context"), self.http.calls[calls:])
        self.assertIsNot(self.lite.notes, notes)
        self.http.down, notes = True, self.lite.notes
        notes._attached.add("cat")
        self.lite._compact()
        self.assertIn("He likes tea.", self.lite.agent.request_messages()[1]["content"])
        self.assertIs(self.lite.notes, notes)
        self.assertEqual(notes._attached, set())

    def test_the_desk_card_isnt_shown_again_next_time(self):
        self.role()
        self.run_for(1)
        self.lite.desk.run("agenda")
        self.assertIsNotNone(self.lite.ui.last_desk)
        self.role(active=False)
        self.run_for(1)
        self.assertIsNone(self.lite.ui.last_desk)

    def wait_for(self, what):
        end = time.monotonic() + 5
        while not what() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(what())

    def test_a_saved_memory_can_be_undone_from_the_board(self):
        replies = {"/remember": {"slug": "core", "line": "- He has a cat.", "commit": "abc"},
                   "/undo": {"undone": "memory: He has a cat.", "slug": "core", "removed": ["He has a cat."],
                             "commit": "def"},
                   "/proposals": {"items": []}, "/changes": {"head": "abc", "items": []}}
        answer, sent = self.http._answer, []

        def reply(method, path, **kw):
            got = answer(method, path, **kw)
            sent.append((path, kw.get("json")))
            body = replies.get(path)
            return SimpleNamespace(**{**vars(got), "json": lambda: body}) if body else got
        self.http._answer = reply
        pills = []
        self.lite.ui.add_tap(lambda m: m.get("type") == "memory_committed" and pills.append((m["kind"], m["commit"])))
        self.role()
        self.run_for(1)
        self.lite._tool_card("memory_remember", self.lite._run_tool("memory_remember", '{"text": "He has a cat."}'))
        self.assertEqual(pills, [("remember", "abc")])
        self.lite.hub.feed.act({"type": "memory_undo", "commits": ["abc"]})
        self.wait_for(lambda: len(pills) == 2)
        self.assertEqual(pills[1], ("undo", "def"))
        self.assertIn(("/undo", {"expect": "abc"}), sent)
        self.wait_for(lambda: self.lite.agent._memory_notes)
        self.type("do I have a cat?")
        self.run_for(1)
        self.assertIn("no longer says: He has a cat.", self.client.calls[-1]["messages"][-1]["content"])

    def test_the_memory_review_runs_only_during_a_stint(self):
        self.role()
        self.run_for(1)
        first = self.lite.review
        self.assertTrue(first._thread.is_alive())
        self.role(active=False)
        self.run_for(1)
        self.assertIsNone(self.lite.review)
        first._thread.join(5)
        self.assertFalse(first._thread.is_alive())
        self.role()
        self.run_for(1)
        self.assertIsNot(self.lite.review, first)
        self.lite._put_away()

    def test_he_knows_if_only_the_other_appy_is_closed(self):
        self.role(machine=True)
        self.run_for(1)
        self.role(machine=True)
        self.type("why are you the lite one?")
        self.lite.step()
        prompt = lambda: prompt_sent(self.client.calls[-1])
        self.assertIn(lite_mod.CLOSED, prompt())
        self.assertIn("is on, but", self.lite._run_tool("look", "{}"))
        self.role(machine=False)  # then the workstation shut down
        self.type("and now?")
        self.lite.step()
        self.assertIn(lite_mod.OFF, prompt())
        self.assertNotIn(lite_mod.CLOSED, prompt())
        self.assertIn("He likes tea.", prompt())
        self.role()  # an older hub-server doesn't say
        self.assertEqual(self.lite.away, lite_mod.OFF)

    def test_print_news_kept_here_goes_to_the_workstation(self):
        self.role(here=False)
        self.printer.on_event(FINISHED)
        self.run_for(5)
        self.assertEqual([e["kind"] for e in self.lite.handover.export()["news"]], ["finished"])
        self.assertEqual(self.said, [])

    def test_dummy_cant_be_reached_and_he_is_told_so(self):
        self.role()
        for text, hinted in (("wake up dummy", True), ("dummy, wave", True), ("turn on dummy's outlet", False),
                             ("add a task to dummy: tighten the elbow", False), ("what's left on dummy?", False)):
            self.type(text)
            self.run_for(1)
            self.assertEqual("Dummy can't be reached" in self.client.calls[-1]["messages"][-1]["content"], hinted, text)

    def test_after_a_stint_standby_is_quiet_and_its_cards_old(self):
        self.role(cards={"home": {"led": None, "outlets": {"lamp": True}}})
        self.type("hi")
        self.type("turn the lamp off")
        first = self.client.responder

        def answer(kw):
            self.role(active=False)
            return first(kw)
        self.client.responder = answer
        self.lite.hub.refresh()
        self.run_for(1)
        self.assertEqual(self.said, ["Sure thing.", lite_mod.JUST_LEFT])
        self.assertEqual(self.lite.status.state, "idle")
        self.assertIn("home", self.lite.hub.snapshot()["stale"])
        with self.assertRaises(LookupError):
            self.lite.hub.desk("fifi", "spec")
        time.sleep(0.1)  # the log's upload, on its own thread
        before = len(self.client.calls), len(self.http.calls), len(self.strip_calls)
        self.run_for(60)
        self.lite.hub.refresh()
        self.assertEqual((len(self.client.calls), len(self.http.calls), len(self.strip_calls)), before)

    def test_what_he_attached_in_one_stint_attaches_again_in_the_next(self):
        self.role()
        self.run_for(1)
        first = self.lite.specs
        self.role(active=False)
        self.run_for(1)
        self.role()
        self.run_for(1)
        self.assertIsNot(self.lite.specs, first)

    def test_logs_wait_for_the_mac_without_holding_him_up(self):
        logs = self.data / "logs"
        logs.mkdir()
        for i in range(20):
            (logs / f"2026-12-01_0000{i:02}.jsonl").write_text("{}\n")
        self.http.down = True
        self.lite._upload()
        for _ in range(100):
            if self.http.calls and not self.lite._uploading.locked():
                break
            time.sleep(0.02)
        self.assertLessEqual(len(self.http.calls), 2)  # gave up at the first
        self.assertEqual(len(list(logs.iterdir())), 20)

    def test_a_turn_that_breaks_leaves_him_idle(self):
        self.role()
        with mock.patch.object(tools, "forced_call", side_effect=RuntimeError("boom")):
            self.type("hi")
            threading.Timer(0.5, self.lite._stop.set).start()
            self.lite.run()
        self.assertEqual(self.lite.status.state, "idle")


class RouteTests(LiteCase):
    def call(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.lite.tablet.port, timeout=10)
        conn.request(method, path, None if body is None else json.dumps(body), {"Content-Type": "application/json"})
        resp = conn.getresponse()
        data = json.loads(resp.read())
        conn.close()
        return resp.status, data

    def test_as_hub_server_uses_him(self):
        self.lite.tablet.start("127.0.0.1", 0)
        self.addCleanup(self.lite.tablet.stop)
        typed = {"type": "user_text", "text": "hi"}
        self.assertEqual(self.call("POST", "/api/tablet/hub/ui", typed)[0], 409)
        self.assertEqual(self.call("POST", "/api/tablet/hub/role", {"active": "yes", "here": True})[0], 400)
        self.assertEqual(self.call("POST", "/api/tablet/hub/role", {"active": True, "here": True, "planned": True}),
                         (200, {"ok": True, "active": True}))
        self.assertEqual(self.call("POST", "/api/tablet/hub/ui", typed)[0], 200)
        self.assertEqual(self.call("GET", "/api/tablet/hub/handover")[0], 200)
        self.lite.hub.on_role = None  # the workstation's Appy has no role to be given
        self.assertEqual(self.call("POST", "/api/tablet/hub/role", {"active": True, "here": True})[0], 404)


if __name__ == "__main__":
    unittest.main()
