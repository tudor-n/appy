import unittest
from datetime import datetime

from presence import Hub, break_turn, bye_turn, hello_turn, remark_turn
from presence.turns import corner_words, hello_with_news, kept_line, printer_turn
from printer import Event


class FakePlaces:
    def __init__(self, place="desk", since=datetime(2026, 12, 4, 10, 20)):
        self._place, self._since = place, since
        self.resumed, self.heard_n = [], 0

    def place(self):
        return self._place

    def is_present(self):
        return self._place != "out"

    def here_for(self):
        return 42.0

    def since(self):
        return self._since

    def place_line(self):
        return f"Tudor is somewhere ({self._place})."

    def heard(self):
        self.heard_n += 1

    def resume(self):
        self.resumed.append("resume")

    def pause(self):
        self.resumed.append("pause")


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class TurnTests(unittest.TestCase):
    def test_hello_rules(self):
        back = hello_turn(600, "workbench", "banter", 15)
        self.assertIn("[presence]", back)
        self.assertIn("Don't call him by name.", back)  # Tudor: "less name calling"
        self.assertIn("10 min", back)
        self.assertIn("workbench", back)
        # every return, however short (Tudor, 2026-12-04: "we can tune it later")
        quick = hello_turn(40, "desk", "banter", 15)
        self.assertIn("quick trip", quick)
        self.assertNotIn("0 min", quick)
        self.assertIn("3 min", hello_turn(170, "desk", "banter", 15))
        for args in ((600, "desk"), (3600, "corner")):
            self.assertIsNone(hello_turn(*args, "focus", 9))

    def test_the_first_sighting_after_a_start_gets_no_hello(self):
        # 4.4: the start greets him (startup.py), on every start; the camera only on a return
        for place in ("desk", "doorway", "workbench"):
            self.assertIsNone(hello_turn(None, place, "banter", 9))
        self.assertIsNone(hello_with_news(None, "desk", "banter", 9, lambda: "news"))

    def test_a_long_trip_on_a_new_day_is_still_one_hello(self):
        text = hello_turn(9 * 3600, "doorway", "banter", 8)
        self.assertIn("9 h", text)
        self.assertIn("door", text)

    def test_no_turn_tells_the_model_about_tools(self):
        # live test 2026-12-04: it carried "No tool calls." over to Tudor's "sure"; main.py
        # turns tools off for these turns instead
        for text in (hello_turn(600, "desk", "banter", 9), bye_turn("banter"),
                     remark_turn("desk", 10, {"led": False}), break_turn("desk", 61, 16)):
            self.assertNotIn("tool", text.lower())

    def test_each_place_offers_its_own_things(self):
        # Tudor (live test): the LED strip "has no relevance" at the workbench. Each place
        # offers what his examples gave it
        everything_off = {"lamp": False, "led": False, "music": False, "dummy": False,
                          "usb": False, "tasks": ["Fix the arm"]}
        offers = {p: remark_turn(p, 15, everything_off).split("only of")[1]
                  for p in ("desk", "workbench", "corner")}
        self.assertIn("LED strip", offers["desk"])
        self.assertIn("today's tasks", offers["desk"])
        for place in ("desk", "workbench", "corner"):   # Tudor: music anywhere in the lab
            self.assertIn("music", offers[place])
        self.assertIn("music", offers["workbench"])
        self.assertIn("Dummy", offers["workbench"])
        self.assertNotIn("LED", offers["workbench"])
        self.assertNotIn("lamp", offers["workbench"])
        self.assertIn("lamp", offers["corner"])
        self.assertNotIn("LED", offers["corner"])
        self.assertIn("Make no offer", remark_turn("workbench", 15, {"led": False, "lamp": False}))
        # model check: told the lamp was on at the desk, it talked about it
        desk = remark_turn("desk", 10, {"lamp": True, "music": True, "led": False})
        self.assertNotIn("lamp", desk)
        self.assertIn("music is playing", desk)
        self.assertNotIn("music", desk.split("only of")[1])
        # Tudor (live test): "it can ask for more than 1 thing"
        whole = remark_turn("workbench", 15, everything_off)
        self.assertIn("one or more", whole)
        self.assertNotIn("at most one", whole)
        self.assertNotIn("never both", whole)

    def test_remark_turn(self):
        text = remark_turn("workbench", 15, {"music": False, "dummy": True})
        self.assertTrue(text.startswith("[presence]"))
        for words in ("workbench", "afternoon", "Dummy is on", "no music", "one or more"):
            self.assertIn(words, text)
        self.assertNotIn("rock", text)   # QA 2026-12-09: the example line went (copied)

    def test_the_workbench_offers_the_soldering_iron(self):
        # Tudor (2026-12-05): the outlet powers the iron's supply (the iron itself stays
        # unplugged for safety), so it can be offered like Dummy and the USB ports
        off = remark_turn("workbench", 15, {"soldering_iron": False, "dummy": True, "usb": True})
        self.assertIn("soldering iron's power supply is off", off)
        self.assertIn("soldering iron", off.split("only of")[1])
        self.assertNotIn("Dummy", off.split("only of")[1])
        on = remark_turn("workbench", 15, {"soldering_iron": True})
        self.assertIn("soldering iron's power supply is on", on)
        self.assertIn("Make no offer", on)
        self.assertNotIn("soldering", remark_turn("desk", 15, {"soldering_iron": False}))
        self.assertNotIn("soldering", remark_turn("corner", 15, {"soldering_iron": False}))

    def test_remark_turn_workbench_power(self):
        off = remark_turn("workbench", 15, {"dummy": False, "usb": False})
        self.assertIn("Dummy is off", off)
        self.assertIn("USB ports are off", off)
        self.assertIn("Dummy is on", remark_turn("workbench", 15, {"dummy": True, "usb": True}))

    def test_only_what_is_known_to_be_off_is_offered(self):
        # final review: a part that couldn't be read (or is on) must not be offered
        on = remark_turn("corner", 15, {"lamp": True})
        self.assertIn("Make no offer", on)
        self.assertNotIn("one or more", on)
        self.assertIn("Make no offer", remark_turn("desk", 10, {"tasks": []}))
        off = remark_turn("workbench", 15, {"music": False, "dummy": True, "usb": True})
        self.assertIn("music", off.split("only of")[1])
        self.assertNotIn("Dummy", off.split("only of")[1])
        self.assertIn("today's tasks", remark_turn("desk", 10, {"tasks": ["Fix the arm"]}).split("only of")[1])

    def test_remark_turn_corner_is_a_guess(self):
        text = remark_turn("corner", 15, {})
        self.assertIn("probably", text)
        self.assertIn("printer", text)
        self.assertNotIn("lamp is", text)
        # Tudor (live test): printer remarks only, no whiteboard
        self.assertNotIn("whiteboard", text.lower())
        self.assertNotIn("brainstorm", text.lower())

    def test_remark_turn_desk_tasks(self):
        text = remark_turn("desk", 10, {"tasks": ["Fix the arm", "Order PLA"]})
        for words in ("Fix the arm", "Order PLA", "morning"):
            self.assertIn(words, text)
        self.assertIn("nothing due today", remark_turn("desk", 10, {"tasks": []}))

    def test_break_turn(self):
        text = break_turn("desk", 62, 16)
        self.assertTrue(text.startswith("[presence]"))
        for words in ("1 h 2 min", "break", "Tell him to take a break"):
            self.assertIn(words, text)
        self.assertNotIn("lamp", text)
        # review of PR #49: no example line to copy here either
        self.assertNotIn('like: "', text)
        self.assertNotIn("boss", text)

    def test_back_at_the_desk(self):
        text = remark_turn("desk", 15, {"led": False}, back=("workbench", 25))
        self.assertIn("back at the coding desk", text)
        self.assertIn("25 min at the workbench", text)
        self.assertIn("the LED strip", text.split("only of")[1])    # the desk's offers
        corner = remark_turn("desk", 15, {}, back=("corner", 70))
        self.assertIn("1 h 10 min", corner)
        self.assertIn("printer", corner)

    def test_the_desk_offers_his_projects(self):
        # Tudor (live test 2026-12-04): "no offers for projects"
        state = {"led": True, "music": True, "tasks": [], "projects": ["Appy", "Fifi"]}
        for text in (remark_turn("desk", 21, state), remark_turn("desk", 21, state, back=("workbench", 12))):
            offers = text.split("only of")[1]
            self.assertIn("Appy, Fifi", offers)
            self.assertIn("project", offers)
        self.assertNotIn("Appy, Fifi", remark_turn("workbench", 21, state))
        self.assertIn("Make no offer", remark_turn("desk", 21, {**state, "projects": []}))

    def test_a_trip_under_a_minute(self):
        # fast mode: "after 0 min" read oddly
        text = remark_turn("desk", 21, {}, back=("workbench", 0))
        self.assertIn("after under a minute at the workbench", text)
        self.assertNotIn("0 min", text)

    def test_printer_turns(self):
        e = lambda kind, left=0, reason=None: Event(kind, "J1", "dummy_gripper_v3", left, reason)
        started = printer_turn(e("started", 134), 15, None, False)
        self.assertIn("dummy_gripper_v3", started)
        self.assertIn("2 h 14 min", started)
        self.assertIn("[presence]", started)
        self.assertIn("no greeting", started)                    # live check: "Good afternoon, sir."
        self.assertIn("say what the printer did", started)
        failed = printer_turn(e("failed", reason="out of filament"), 15, None, False)
        self.assertIn("out of filament", failed)
        self.assertIn("failed", failed)
        by_error = printer_turn(e("paused", 40, "out of filament"), 15, None, False)
        self.assertIn("paused", by_error)
        self.assertIn("It needs him", by_error)
        # live 2026-12-06: his own pause got "Looks like it needs you"
        by_him = printer_turn(e("paused", 40), 15, None, False)
        self.assertNotIn("needs him", by_him)
        self.assertIn("no error", by_him)
        self.assertIn("ask if something's wrong", by_him)
        asks = printer_turn(e("started", 134), 15, ["Appy", "DUMMY"], True)
        self.assertIn("Appy, DUMMY", asks)
        self.assertIn("what it's for", asks)
        self.assertNotIn("what it's for", printer_turn(e("started", 134), 15, ["Appy"], False))
        done = printer_turn(e("finished"), 15, ["Appy", "DUMMY"], False)
        self.assertIn("note it", done)
        self.assertIn("Appy, DUMMY", done)
        for kind in ("started", "finished", "paused", "failed"):
            self.assertIn("dummy_gripper_v3", printer_turn(e(kind), 15, None, False))

    def printer(self, state="printing", **kw):
        base = {"state": state, "file": "dummy_gripper_v3", "percent": 64, "minutes_left": 40,
                "layer": 30, "layers": 120, "error": None, "light": True, "job": "J1",
                "news": False, "asked": True}
        return {**base, **kw}

    def test_corner_while_printing(self):
        text = remark_turn("corner", 15, {"printer": self.printer(), "lamp": False})
        for words in ("dummy_gripper_v3", "64%", "40 min", "at the 3D printer"):
            self.assertIn(words, text)
        self.assertNotIn("whiteboard", text)
        self.assertNotIn("what it's for", text)                  # asked at the start
        self.assertIn("what it's for", remark_turn("corner", 15, {"printer": self.printer(asked=False)}))
        paused = remark_turn("corner", 15, {"printer": self.printer("paused", error="out of filament")})
        self.assertIn("paused", paused)
        self.assertIn("out of filament", paused)

    def test_corner_idle_or_off_is_the_whiteboard(self):
        for p in (self.printer("idle"), self.printer("off", light=None), self.printer("cancelled"),
                  self.printer("finished", news=False), self.printer("failed", news=False)):
            text = remark_turn("corner", 15, {"printer": p, "lamp": False})
            self.assertIn("whiteboard", text)
            self.assertNotIn("print", text.split("only of")[0].lower(), p["state"])

    def test_corner_news_once(self):
        done = remark_turn("corner", 15, {"printer": self.printer("finished", news=True)})
        self.assertIn("finished dummy_gripper_v3", done)
        self.assertIn("note it", done)
        failed = remark_turn("corner", 15, {"printer": self.printer("failed", news=True,
                                                                    error="out of filament")})
        self.assertIn("failed", failed)
        self.assertIn("out of filament", failed)

    def test_printer_light_offer(self):
        offers = lambda p: remark_turn("corner", 15, {"printer": p}).split("only of")[-1]
        self.assertIn("lighting up the printer", offers(self.printer("idle", light=False)))
        self.assertNotIn("lighting up", remark_turn("corner", 15, {"printer": self.printer("off", light=None)}))
        self.assertNotIn("lighting up", remark_turn("corner", 15, {"printer": self.printer("idle", light=True)}))

    def test_corner_words(self):
        self.assertEqual(corner_words(True), "probably at the 3D printer (out of the cameras' view)")
        self.assertEqual(corner_words(False), "probably at the whiteboard (out of the cameras' view)")
        self.assertEqual(corner_words(None), "probably at the 3D printer (out of the cameras' view)")

    def test_no_printer_is_todays_corner(self):
        text = remark_turn("corner", 15, {"lamp": False})
        self.assertIn("at the 3D printer", text)
        self.assertNotIn("Checking on the printer", text)   # QA 2026-12-09: no line to copy

    def test_back_at_the_desk_names_the_whiteboard(self):
        text = remark_turn("desk", 15, {"printer": self.printer("idle")}, back=("corner", 12))
        self.assertIn("12 min probably at the whiteboard", text)
        self.assertNotIn("3D printer is", text)                  # the desk says nothing else of it
        busy = remark_turn("desk", 15, {"printer": self.printer()}, back=("corner", 12))
        self.assertIn("12 min probably at the 3D printer", busy)

    def test_hello_carries_printer_news(self):
        news = "the 3D printer finished gripper while he was out"
        self.assertIn(f"Also tell him: {news}.", hello_turn(600, "desk", "banter", 15, printer=news))
        took = []
        text = hello_with_news(600, "desk", "banter", 15, lambda: took.append(1) or news)
        self.assertIn(news, text)
        self.assertEqual(took, [1])
        took.clear()
        self.assertIsNone(hello_with_news(600, "desk", "focus", 15, lambda: took.append(1) or news))
        self.assertEqual(took, [])                               # no hello: the news stays kept
        self.assertNotIn("Also", hello_with_news(600, "desk", "banter", 15, lambda: None))
        self.assertIn("Greet", hello_with_news(600, "desk", "banter", 15, None))

    def test_kept_lines(self):
        e = lambda kind, reason=None: Event(kind, "J1", "gripper", 0, reason)
        self.assertEqual(kept_line(e("finished")), "the 3D printer finished gripper while he was out")
        self.assertEqual(kept_line(e("started")), "the 3D printer started gripper while he was out")
        self.assertIn("out of filament", kept_line(e("failed", "out of filament")))
        self.assertIn("paused", kept_line(e("paused")))

    def test_bye_rules(self):
        # every time he leaves, even right after talking (Tudor, 2026-12-04); never in focus
        bye = bye_turn("banter")
        self.assertIn("room", bye)
        self.assertIn("[presence]", bye)
        self.assertIsNone(bye_turn("focus"))


class FakeRemarks:
    def __init__(self):
        self.ticks, self.resets, self.turns, self.breaks, self.results = [], 0, 0, [], []

    def tick(self, place):
        self.ticks.append(place)

    def reset(self):
        self.resets += 1

    def turn_done(self):
        self.turns += 1

    def take_break(self, on):
        self.breaks.append(on)

    def result(self, said, line=""):
        self.results.append(said)

    started = 0
    wanted = False

    def turn_started(self):
        self.started += 1

    def still_wanted(self):
        return self.wanted


class HubTests(unittest.TestCase):
    def setUp(self):
        self.places = FakePlaces()
        self.clock = Clock()
        self.hub = Hub(self.places, clock=self.clock)

    def test_the_bench_camera_for_the_whiteboard(self):
        self.assertIsNone(self.hub.bench_camera())  # no camera loop
        bench = object()
        self.hub.watcher = type("W", (), {"camera": lambda self, name: bench if name == "bench" else None})()
        self.assertIs(self.hub.bench_camera(), bench)

    def test_the_hub_follows_places_while_the_camera_sees(self):
        self.places._place = "out"
        self.assertFalse(self.hub.is_present())
        self.assertEqual(self.hub.here_for(), 42.0)

    def test_a_blind_camera_means_in_the_room_and_silent(self):
        self.places._place = "out"
        self.hub.camera_ok(False)
        self.assertTrue(self.hub.is_present())
        self.assertEqual(self.hub.place_words(), "")
        self.assertIsNone(self.hub.place_line())
        self.hub.heard()
        self.assertEqual(self.places.heard_n, 0)  # it can't see: places isn't told stale news

    def test_seeing_again_resumes_silently(self):
        self.hub.camera_ok(False)
        self.hub.camera_ok(False)
        self.hub.camera_ok(True)
        self.hub.camera_ok(True)
        self.assertEqual(self.places.resumed, ["pause", "resume"])

    def test_the_camera_starting_healthy_resumes_nothing(self):
        self.hub.camera_ok(True)
        self.assertEqual(self.places.resumed, [])

    def test_without_cameras_he_is_always_here(self):
        hub = Hub(None, clock=self.clock)
        self.clock.t += 30
        self.assertTrue(hub.is_present())
        self.assertIsNone(hub.place_line())
        self.assertEqual(hub.place_words(), "")
        self.assertEqual(hub.here_for(), 30)
        hub.heard()
        hub.camera_ok(True)

    def test_place_words(self):
        self.places._place = "workbench"
        hub = Hub(self.places, clock=self.clock, wall=lambda: datetime(2026, 12, 4, 10, 52))
        self.assertEqual(hub.place_words(), "at the workbench for 32 min")
        self.places._place = "unknown"
        self.assertEqual(self.hub.place_words(), "")
        self.places._place = "doorway"
        self.assertEqual(self.hub.place_words(), "coming in the door")

    def test_a_place_just_reached_has_no_since(self):
        # live 2026-12-04: "at the coding desk since 10:20" at 10:20 became "you've been at
        # the desk for twenty minutes"
        self.places._place = "desk"
        hub = Hub(self.places, clock=self.clock, wall=lambda: datetime(2026, 12, 4, 10, 21))
        self.assertEqual(hub.place_words(), "at the coding desk")
        hub = Hub(self.places, clock=self.clock, wall=lambda: datetime(2026, 12, 4, 10, 22))
        self.assertEqual(hub.place_words(), "at the coding desk for 2 min")

    def test_how_long_not_since_when(self):
        # live 2026-12-04: "02:31 PM" in the stamp and "since 14:28" in the place, and the model
        # made it "nearly an hour": it can't subtract a 24-hour time from a 12-hour one
        self.places._place = "desk"
        for now, words in ((datetime(2026, 12, 4, 11, 20), "for 1 h"),
                           (datetime(2026, 12, 4, 12, 35), "for 2 h 15 min")):
            hub = Hub(self.places, clock=self.clock, wall=lambda now=now: now)
            self.assertEqual(hub.place_words(), f"at the coding desk {words}")

    def test_remarks_follow_the_place_while_seeing(self):
        fake = self.hub.remarks = FakeRemarks()
        self.places._place = "workbench"
        self.hub.tick()
        self.assertEqual(fake.ticks, ["workbench"])
        self.hub.camera_ok(False)
        self.hub.tick()
        self.assertEqual(fake.ticks, ["workbench"])

    def test_blind_then_seeing_again_starts_over(self):
        fake = self.hub.remarks = FakeRemarks()
        self.hub.camera_ok(False)
        self.assertEqual(fake.resets, 0)
        self.hub.camera_ok(True)
        self.assertEqual(fake.resets, 1)

    def test_turn_started_and_still_wanted(self):
        fake = self.hub.remarks = FakeRemarks()
        fake.wanted = True
        self.hub.turn_started()
        self.assertEqual(fake.started, 1)
        self.assertTrue(self.hub.remark_wanted())
        self.assertFalse(Hub(None, clock=self.clock).remark_wanted())

    def test_passthroughs_and_no_remarks(self):
        fake = self.hub.remarks = FakeRemarks()
        self.hub.turn_done()
        self.hub.take_break(True)
        self.hub.remark_result(False)
        self.assertEqual((fake.turns, fake.breaks, fake.results), (1, [True], [False]))
        bare = Hub(None, clock=self.clock)
        for call in (bare.tick, bare.turn_done, lambda: bare.take_break(True),
                     lambda: bare.remark_result(True)):
            call()
        self.assertIsNone(bare.remarks)

    def test_hub_corner_words(self):
        self.places._place = "corner"
        hub = Hub(self.places, clock=self.clock, wall=lambda: datetime(2026, 12, 4, 10, 21))
        self.assertIn("printer/whiteboard", hub.place_words())   # no printer: as before
        hub.corner_busy = lambda: False
        self.assertEqual(hub.place_words(), "probably at the whiteboard (out of the cameras' view)")
        hub.corner_busy = lambda: True
        self.assertIn("at the 3D printer", hub.place_words())
        hub = Hub(self.places, clock=self.clock, wall=lambda: datetime(2026, 12, 4, 10, 52))
        hub.corner_busy = lambda: False
        self.assertEqual(hub.place_words(), "probably at the whiteboard (out of the cameras' view) for 32 min")

    def test_heard_reaches_places(self):
        self.hub.heard()
        self.assertEqual(self.places.heard_n, 1)


class BlindWithRealPlacesTests(unittest.TestCase):
    """The hub and the real place machine together (review: a blind camera only hid the
    place from questions; the place machine still said bye and hello)."""

    def setUp(self):
        import tempfile
        from datetime import date
        from pathlib import Path

        from presence.places import Places
        self._tmp = tempfile.TemporaryDirectory()
        self.t = [1000.0]
        self.events = []
        self.places = Places((0.8, 0.0, 1.0, 1.0),
                             on_arrive=lambda *a: self.events.append(("arrive",) + a),
                             on_leave=lambda: self.events.append("leave"),
                             state_file=Path(self._tmp.name) / "s.json", clock=lambda: self.t[0],
                             today=lambda: date(2026, 12, 4))
        self.hub = Hub(self.places, clock=lambda: self.t[0])

    def tearDown(self):
        self._tmp.cleanup()

    def test_lights_off_by_the_door_is_no_bye(self):
        self.places.observe("laptop", (0.3, 0.2, 0.6, 1.0))
        self.t[0] += 1
        self.places.observe("laptop", (0.82, 0.1, 0.98, 1.0))  # at the light switch
        self.t[0] += 1
        self.hub.camera_ok(False)                               # lights off: blind
        for _ in range(60):
            self.t[0] += 0.5
            self.places.tick()
        self.assertNotIn("leave", self.events)
        self.assertTrue(self.hub.is_present())

    def test_a_bench_sighting_while_blind_is_no_hello(self):
        self.hub.camera_ok(False)  # a dark room at startup
        self.places.observe("bench", (0.4, 0.3, 0.7, 1.0))
        self.assertEqual(self.events, [])

    def test_seeing_again_starts_from_in_the_room(self):
        self.places.observe("laptop", (0.3, 0.2, 0.6, 1.0))
        self.hub.camera_ok(False)
        self.t[0] += 600
        self.hub.camera_ok(True)
        self.places.observe("laptop", (0.3, 0.2, 0.6, 1.0))
        self.assertEqual(len(self.events), 1)  # only the first hello: no second arrival
        self.assertEqual(self.places.place(), "desk")

    def remarks(self):
        """Real remark rules with a real opener clock (first gap 4 min), on the test's clock."""
        import random

        from presence.openers import OpenerClock
        from presence.remarks import LIVELY, Remarks
        self.due = []
        openers = OpenerClock(clock=lambda: self.t[0], rng=random.Random(4), first=(240.0, 240.0))
        self.hub.remarks = Remarks(lambda *due: self.due.append(due), lambda: "banter", LIVELY,
                                   clock=lambda: self.t[0], log=lambda line: None,
                                   openers=openers, hour=lambda: 17)

    def go(self, seconds, box=None):
        for _ in range(int(seconds * 2)):
            self.t[0] += 0.5
            if box is not None:
                self.places.observe("laptop", box)
            self.places.tick()
            self.hub.tick()

    def test_out_when_the_room_went_dark_gets_the_hello_when_seen_again(self):
        # live 13 Dec 2026: he left at 16:03 (the bye), the room went dark, ~17:30 he came back
        # and the light came on. The camera seeing again put him in the corner silently: no
        # hello, and "It's getting a bit quiet over there" 26 s after he walked in
        self.remarks()
        moves = []
        self.hub.on_place(lambda place, first, away: moves.append((place, first, away)))
        desk, door = (0.3, 0.2, 0.6, 1.0), (0.82, 0.1, 0.98, 1.0)
        self.go(120, desk)                       # in the room, at the desk
        self.go(1, door)
        self.go(5)                               # out the door: the bye
        self.assertEqual(self.events[-1], "leave")
        left_at = self.t[0] - 5
        self.go(60)
        self.hub.camera_ok(False)                 # the room goes dark: blind
        self.go(87 * 60)
        self.hub.camera_ok(True)                  # the light comes on
        self.due.clear()
        self.assertEqual(self.places.place(), "out")
        self.assertFalse(self.hub.is_present())
        self.assertEqual(self.hub.place(), "out")
        self.go(120)                             # unseen: no opener for someone who's out
        self.assertEqual(self.due, [])
        self.assertEqual(self.events[-1], "leave")
        self.go(0.5, desk)                       # then he's seen at the desk: the arrival
        kind, away, first, place = self.events[-1]
        self.assertEqual((kind, first, place), ("arrive", False, "desk"))
        self.assertAlmostEqual(away, self.t[0] - left_at, delta=3)
        self.assertGreater(away, 87 * 60)
        self.assertEqual(moves[-1][:2], ("desk", False))  # Dummy hears the arrival
        self.assertAlmostEqual(moves[-1][2], away, delta=0.01)
        hello = hello_turn(away, place, "banter", 17)
        self.assertIsNotNone(hello)
        self.assertIn("after 1 h 30 min out", hello)  # the real time away

    def test_in_the_room_when_it_went_dark_is_still_silent(self):
        # unchanged: blind with him in the room, seeing again is the corner, no hello; even if
        # he left meanwhile (a blind camera can't see him go: he's seen next in the room)
        self.remarks()
        desk = (0.3, 0.2, 0.6, 1.0)
        self.go(120, desk)
        self.hub.camera_ok(False)
        self.go(87 * 60)
        self.hub.camera_ok(True)
        self.assertEqual(self.places.place(), "corner")
        self.assertTrue(self.hub.is_present())
        self.go(1, desk)
        self.assertEqual(self.places.place(), "desk")
        self.assertEqual([e for e in self.events if e[0] == "arrive"], [self.events[0]])

    def test_heard_in_the_dark_after_coming_back_is_no_hello_later(self):
        # out when it went blind, then he talked to Appy in the dark: he's back, so the light
        # coming on is the corner (as heard() is when out), and the next sighting no arrival
        desk, door = (0.3, 0.2, 0.6, 1.0), (0.82, 0.1, 0.98, 1.0)
        self.go(10, desk)
        self.go(1, door)
        self.go(5)
        self.hub.camera_ok(False)
        self.go(600)
        self.hub.heard()
        self.assertEqual(self.places.place(), "out")  # not told while blind
        self.hub.camera_ok(True)
        self.assertEqual(self.places.place(), "corner")
        self.go(1, desk)
        self.assertEqual(self.places.place(), "desk")
        self.assertEqual(self.events[-1], "leave")


class HubOpenerForwardTests(unittest.TestCase):
    def test_forwards_to_the_remarks_and_is_a_no_op_without(self):
        from presence.hub import Hub
        calls = []

        class R:
            def heard_speech(self, music):
                calls.append(("heard", music))

            def music(self, playing, by_him=False):
                calls.append(("music", playing))

            def devices(self, on):
                calls.append(("devices", on))
        hub = Hub(None)
        for call in (lambda: hub.heard_speech(True), lambda: hub.music(False),
                     lambda: hub.set_topics("topics"), lambda: hub.devices(["usb"])):
            call()                                        # no cameras: nothing happens
        hub.remarks = R()
        hub.heard_speech(True)
        hub.music(False)
        hub.devices(["usb"])
        hub.set_topics("topics")
        self.assertEqual(calls, [("heard", True), ("music", False), ("devices", ["usb"])])
        self.assertEqual(hub.remarks.topics, "topics")


class HubPlaceTests(unittest.TestCase):
    """For Dummy (robots/): where he is, and every move."""

    def test_place_and_on_place(self):
        places = FakePlaces("workbench")
        places.on_place = None
        hub = Hub(places)
        self.assertEqual(hub.place(), "workbench")
        handler = lambda place, first, away: None  # noqa: E731
        hub.on_place(handler)
        self.assertIs(places.on_place, handler)
        hub.camera_ok(False)
        self.assertIsNone(hub.place())  # a blind camera's place is unreliable (Dummy gets "unknown")

    def test_no_cameras(self):
        hub = Hub(None)
        self.assertIsNone(hub.place())
        hub.on_place(lambda *a: None)  # nothing to hook: fine


if __name__ == "__main__":
    unittest.main()
