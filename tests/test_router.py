"""The router table: every phrase from the 9 Dec QA round 2 (harness scenarios2.py: weather_tp,
weather_fp, remind_rel, memory_route, midnight) with the ForcedCall it must give.

Measured on the model (docs/qa, report 2 §4-§6): weather false positives 50/100, weather
questions reaching the tool 90/100, relative reminders at the right time 44%, memory vs desk in
the right place 50% (35% "saved" with no write), and "tomorrow" after midnight 0/30."""
import datetime
import json
import os
import time
import unittest

import tools
from tools import ForcedCall

# The harness clock: Tue 8 Dec 2026, 21:30
NOW = datetime.datetime(2026, 12, 8, 21, 30)
PROJECTS = [{"slug": "dummy", "title": "Dummy robot arm"}, {"slug": "fifi", "title": "Fifi"}]


class StubMemory:
    def remember(self, text, slug=None):
        return json.dumps({"slug": slug or "core", "line": f"- {text}"})


class StubDesk:
    def add(self, **fields):
        return json.dumps({"ok": True})

    def run(self, action, **args):
        return json.dumps({"ok": True})

    def is_open(self):
        return False

    def projects(self):
        return []


def reminder(remind, text):
    return ForcedCall("desk_add", {"kind": "reminder", "remind": remind, "text": text},
                      pinned=("remind", "kind"))


class RouterCase(unittest.TestCase):
    def setUp(self):
        tools.set_memory(StubMemory())
        tools.set_desk(StubDesk())
        tools.set_desk_projects(PROJECTS)

    def tearDown(self):
        tools.set_memory(None)
        tools.set_desk(None)
        tools.set_desk_projects([])

    def route(self, text, recent=(), now=NOW, reply=""):
        return tools.forced_call(text, frozenset(recent), now=now, last_reply=reply)


class StubDJ:
    state = "playing"

    def riff_state(self):
        return self.state


class HouseRouterTests(RouterCase):
    """A forced round offers one tool, so a wrong guess throws the model's right call away
    (22 Dec 2026: "can you turn off the printer?" only ever ran printer_status)."""

    def setUp(self):
        super().setUp()
        self.dj = StubDJ()
        tools.set_dj(self.dj)
        tools.set_printer(object())
        tools.set_led_strip(object())
        tools.set_power_strip(type("Strip", (), {"names": ["lamp", "dummy"]})())
        for off in (tools.set_dj, tools.set_printer, tools.set_led_strip, tools.set_power_strip):
            self.addCleanup(off, None)

    def name(self, text, recent=()):
        call = self.route(text, recent)
        return call and (call.name, (call.fallback_args or {}).get("action"))

    def test_plain_leds_and_lamp_are_forced(self):
        for text, on in (("led strip off", False), ("leds on", True), ("turn off the leds", False),
                         ("turn the leds off", False), ("can you turn off the led strip?", False),
                         ("Appy, switch the led lights on please", True)):
            self.assertEqual(self.route(text), ForcedCall("led_strip_set", {"on": on}, pinned=("on",)), text)
        for text, on in (("turn on the lamp", True), ("lamp off please", False)):
            self.assertEqual(self.route(text), ForcedCall(
                "power_strip_switch", {"outlet": "lamp", "on": on}, pinned=("outlet", "on")), text)

    def test_anything_less_plain_is_the_models(self):
        for text in ("leds on?", "are the leds on?", "the leds are off", "don't turn off the leds",
                     "did you turn off the leds?", "turn the leds off in 10 minutes", "lights off",
                     "turn off the leds and the lamp", "turn on the led on gpio 4",
                     "led on", "turn it off", "why are the leds off", "should i turn off the lamp?",
                     "turn off dummy"):
            self.assertIsNone(self.route(text), text)

    def test_not_without_the_strips(self):
        tools.set_led_strip(None)
        tools.set_power_strip(None)
        self.assertIsNone(self.route("leds off"))
        self.assertIsNone(self.route("lamp off"))

    def test_a_wrong_guess_isnt_forced(self):
        for text in ("can you turn off the printer?", "can you pause the print?", "could you stop the print?",
                     "can you print this?", "how do i print this in petg?",
                     "could you set the leds to a snow white", "can you put on some rain sounds",
                     "what's the temperature in the lab?", "what's the temperature in here?",
                     "play a light show on the leds", "play kiss by prince and turn the lights red",
                     "play that again", "play the last song again", "queue this"):
            self.assertIsNone(self.route(text), text)

    def test_the_printer_and_figures_of_speech_start_no_song(self):
        # each searched Spotify for those words and played what came up
        for text in ("queue the print", "queue the next plate", "queue up another print", "play the recording",
                     "play the timelapse from the print", "play back what I said", "play it by ear",
                     "play a prank on Dummy"):
            self.assertIsNone(self.route(text), text)
        for text in ("queue Fingerprints by Eminem", "queue the printer by nobody", "play pranks by the band",
                     "play the record by boygenius", "play Back in Black by AC/DC", "play back to black"):
            self.assertEqual(self.name(text)[0], "play_music", text)

    def test_a_huge_time_is_no_crash(self):
        # nothing catches an error here: it ended the main loop, and Appy with it
        tools.set_desk(object())
        self.addCleanup(tools.set_desk, None)
        self.assertEqual(tools.forced_call("remind me in 99999999999999 minutes to stretch", frozenset()),
                         ForcedCall("desk_add", None))

    def test_the_right_ones_still_are(self):
        for text in ("how's the print?", "is the print done?", "how long left on the print?", "is the printer on?"):
            self.assertEqual(self.name(text), ("printer_status", None), text)
        for text in ("what's the temperature outside?", "will it snow tomorrow?"):
            self.assertEqual(self.name(text), ("get_weather", None), text)
        for text, action in (("play the music", "resume"), ("play again", "resume"), ("stop playing", "pause"),
                             ("music off", "pause"), ("turn off the music", "pause"),
                             ("skip to the next song", "next"), ("whats playing", "now_playing")):
            self.assertEqual(self.name(text), ("music_control", action), text)
        for text in ("play some led zeppelin", "play blinding lights", "play video killed the radio star"):
            self.assertEqual(self.name(text)[0], "play_music", text)

    def test_small_talk_before_a_play_request(self):
        # live 23 Dec: not forced, and Appy said "Playing The Red" with no call
        for text, query in (("yeah that's nice. play chevelle the red", "chevelle the red"),
                            ("yeah that\u2019s nice. play chevelle the red", "chevelle the red"),
                            ("yeah, play the red by chevelle", "the red by chevelle"),
                            ("haha nice! play blinding lights", "blinding lights"),
                            ("thanks bud. play drive by incubus", "drive by incubus")):
            self.assertEqual(self.route(text), ForcedCall("play_music", {"query": query, "kind": "track"}), text)
        for text in ("turn on the lamp. play the red", "yeah that's nice. play it", "no don't play the red",
                     "that's nice, you should play chess", "nice. play chess with me", "did you play the red",
                     "yeah that's nice", "nice. play the red and turn the lights red", "i like how you play the red"):
            self.assertIsNone(self.route(text), text)

    def test_play_the_noun_after_small_talk_isnt_a_request(self):
        # review of #143: each started a random song
        for text in ("nice play bro", "good play man", "great play there", "no play time today",
                     "that's fair play to him", "that's cool. play store is down again",
                     "haha nice play", "yeah nice play bro"):
            self.assertIsNone(self.route(text), text)
        for text in ("yeah play the red", "ok yeah play the red", "nah bro, play the red", "nice.  play the red",
                     "yes please play the red", "haha nice! play the red"):
            self.assertEqual(self.route(text), ForcedCall("play_music", {"query": "the red", "kind": "track"}), text)

    def test_behind_small_talk_only_a_plain_play_x_is_forced(self):
        # second review of #143: "yeah, play ..." often answers Appy, or isn't about music. All of
        # these are the model's, as they were before small talk was looked through
        for text in (
                # points back at what was just said
                "yes play it now", "yeah play that one instead", "yeah play the one you mentioned",
                "yes play one of those", "yeah play both songs", "yeah play the first song", "yes, play the first one",
                "no, play the other song", "no, play the other version", "no, play the last one", "yeah play it again",
                "yes, play whatever you want", "yeah, play them all", "nah, play me the other one",
                # not a request, or not for music
                "Nice. Play button works now.", "yeah play button is broken", "Cool. Play services is broken again.",
                "actually play is broken in the overlay", "no, play is what i said, not pause",
                "yeah play testing went well", "yeah play time is over", "that's cool. play store is down again",
                "yeah play with dummy", "nah play with the settings first", "yeah play dead",
                # a second ask
                "yeah play the red then turn off the lamp", "yeah play the red. turn off the lamp",
                "yeah, play the red by chevelle and remind me in 10 minutes to stretch"):
            self.assertIsNone(self.route(text), text)
        for text in ("nice. play the red, what's the weather tomorrow", "nice. play some music. what's the weather tomorrow"):
            self.assertEqual(self.name(text)[0], "get_weather", text)

    def test_other_ways_to_lead_in(self):
        for text in ("alright. play the red", "nice\u2026 play the red", "yes, can you play the red",
                     "Yeah, that\u2019s nice. Play the red."):
            self.assertEqual(self.route(text), ForcedCall("play_music", {"query": "the red", "kind": "track"}), text)

    def test_without_small_talk_nothing_changed(self):
        for text in ("play whatever you want", "play whatever you like", "play both", "play the other one",
                     "play with fire by sam tinnesz", "play time by pink floyd"):
            self.assertEqual(self.name(text)[0], "play_music", text)

    def test_small_talk_counts_as_words_while_the_mic_hears_the_music(self):
        long = "yeah that's really nice man. play the red by chevelle for me now"
        self.assertIsNone(tools.music_call(long, strict=True))
        self.assertIsNotNone(tools.music_call("yeah, play the red", strict=True))

    def test_turn_it_up_after_the_leds_isnt_the_music(self):
        self.assertIsNone(self.route("turn it up", {"led_strip_set"}))
        self.assertEqual(self.name("turn it up"), ("music_control", "volume_up"))
        self.assertEqual(self.name("turn it up", {"led_strip_set", "music_control"}), ("music_control", "volume_up"))


class WeatherRouterTests(RouterCase):
    def test_weather_questions_reach_the_tool(self):
        # weather_tp; "how cold is it outside?" was answered from thin air 10/10 in base
        cases = {"how cold is it outside?": 0, "is it cold out?": 0, "do i need a jacket tomorrow?": 1,
                 "is it raining?": 0, "what's the temperature outside?": 0,
                 "should i take an umbrella tmrw?": 1, "will it snow tommorow?": 1,
                 "how's the weather looking for the weekend?": 4, "is it gonna rain later?": 0,
                 "how windy is it today?": 0, "what's the weather?": 0,
                 "do I need an umbrella": 0, "how many degrees outside": 0,
                 "hi there. what's the weather btw": 0, "will it rain tomorow": 1,
                 # a weather word beats the music veto (a real one, 6 Dec)
                 "show me the weather and the current song playin without sayin anythin please": 0,
                 # review of #51: terse requests main forced
                 "whats the weather": 0, "hows the weather lookin bro": 0, "weather": 0,
                 "weather tmr": 1, "the weather tmrw": 1, "weather for saturday pls": 4,
                 "forecast for the weekend": 4, "any rain today": 0, "rain later": 0,
                 "any snow coming this week": 0, "so will it rain later": 0,
                 "do i need to wear a jacket today": 0}
        for text, day in cases.items():
            with self.subTest(text):
                self.assertEqual(self.route(text), ForcedCall("get_weather", {"day": day}))

    def test_follow_ups_after_a_weather_answer(self):
        recent = {"get_weather"}
        for text in ("and 3 hours from now?", "and right now again?", "wb in 2 days", "tomorrow?",
                     "how about at 5 pm today", "and saturday?", "and tmrw?"):
            with self.subTest(text):
                self.assertEqual(self.route(text, recent).name, "get_weather")
                self.assertIsNone(self.route(text))

    def test_not_weather(self):
        # weather_fp: forced weather 50/100 in base; with the turn before as recent tools
        cases = [("not purple rain though", {"play_music"}),
                 ("i'm seein a bit of snow actually", ()),
                 ("what's playin now?", {"get_weather"}),
                 ("there'll be a carpet of snow by the weekend, gotta change the tires", ()),
                 ("that's cold bro", ()), ("this track is fire", ()),
                 ("the print bed is hot, careful", ()), ("cool, play some ac/dc", {"get_weather"}),
                 ("it's raining bugs in my code tonight lol", ()),
                 ("play cold as ice by foreigner", ()), ("thanks", {"get_weather"}),
                 ("where's my jacket?", ()), ("my coffee is cold", {"get_weather"}),
                 ("play the next song now", {"get_weather"}), ("see you tomorrow", {"get_weather"}),
                 # real ones main forced (the replay of 1,141 utterances, 9 Dec)
                 ("there'll be a carpet of snow at that point", ()),
                 ("don't worry you're staying white, we're not making a rainbow party up in here", ()),
                 ("i can't trust you with dummy control when he's holding 400 degrees of soldering iron", ()),
                 ("journal. 1st full test run worked 50%, it ran 30 cm forward, turned 180 degrees", ()),
                 # review of #51: statements with a weather word, and things that aren't weather
                 ("the rain is so loud bro", ()), ("the wind is howling fam", ()),
                 ("rain on me by lady gaga is a banger", ()), ("this song is like purple rain fr", ()),
                 ("what a storm", ()), ("the snow leopard is cool", ()),
                 ("what's the temperature of the bed?", ()), ("is the nozzle at 210 degrees?", ()),
                 ("how's the cloud backup going?", ()), ("should i wear my jacket to the party or nah", ())]
        for text, recent in cases:
            with self.subTest(text):
                self.assertIsNone(self.route(text, recent))

    GREETING = "[happy] Evening, sir. Light snow out there, about 2 degrees. How was the day?"

    def test_a_question_back_after_appy_spoke_about_the_weather(self):
        # no weather word in it, and no get_weather call before it: the greeting had the weather
        # from its seed, and the model made up a temperature and a sky
        for text in ("what's it reading?", "whats it reading", "so what's it at right now?", "what's it like out there?",
                     "how cold?", "is it that cold?", "is it still that bad?",
                     "really? how bad is it?", "actually it's quite warm", "no, it's pretty warm actually",
                     "it\u2019s not that cold", "it feels warmer", "what's the temp?", "and tomorrow?",
                     "what about saturday"):
            with self.subTest(text):
                self.assertEqual(getattr(self.route(text, reply=self.GREETING), "name", None), "get_weather")
                self.assertIsNone(self.route(text))
                self.assertIsNone(self.route(text, reply="Evening, sir. How was the day?"))
        self.assertEqual(self.route("and tomorrow?", reply=self.GREETING).fallback_args, {"day": 1})

    def test_small_talk_after_appy_spoke_about_the_weather(self):
        for text in ("pretty good, you?", "it was alright", "thanks", "nice", "yeah it's snowing", "yeah it's cold", "it's pretty cold",
                     "how's it going?",
                     "what's up?", "what's it called?", "what are you up to tonight?", "what's on my list today?",
                     "how about tomorrow", "it's quite warm in here", "my coffee is cold", "that's cold bro",
                     "it's cool", "that's cool", "it's fine", "it's been a long day", "is it done?", "is it good?",
                     "how bad is the traffic?", "it's a warm welcome", "see you tomorrow", "how much is it?",
                     "it's hot in the lab", "actually it's quite late"):
            with self.subTest(text):
                self.assertNotEqual(getattr(self.route(text, reply=self.GREETING), "name", None), "get_weather")

    def test_light_snow_is_weather_and_a_snow_white_light_isnt(self):
        self.assertEqual(self.route("is that light snow outside?"), ForcedCall("get_weather", {"day": 0}))
        self.assertIsNone(self.route("can you make the light snow white?"))

    def test_other_readings_arent_the_weather(self):
        for reply in ("The nozzle's at 210 degrees, sir.", "It's snowing, and the print's at 60%.",
                      "Your cloud usage is at 40%.", "The leds are on a snow white."):
            with self.subTest(reply):
                self.assertIsNone(self.route("what's it reading?", reply=reply))

    def test_ways_appy_says_the_weather(self):
        for reply in ("Morning, sir. 12.5\u00b0C and clear.", "It's a chilly one, sir.", "Bit of fog this morning.",
                      "Snowing out there. Want the lights on?"):
            with self.subTest(reply):
                self.assertEqual(getattr(self.route("what's it reading?", reply=reply), "name", None), "get_weather")


class ReminderRouterTests(RouterCase):
    def test_relative_reminders_get_their_time_from_the_clock(self):
        # remind_rel: the right time 44% in base ("2 hours" 1/10, "20 minutes" 1/10, "45 min" 0/10)
        cases = {
            "remind me in 2 hours to turn off the soldering iron":
                reminder("2026-12-08 23:30", "Turn off the soldering iron"),
            "remind me in 20 minutes to check the print": reminder("2026-12-08 21:50", "Check the print"),
            "remind me in half an hour to call mom": reminder("2026-12-08 22:00", "Call mom"),
            "in an hour remind me to take the pizza out": reminder("2026-12-08 22:30", "Take the pizza out"),
            "remind me in 45 min to move the car": reminder("2026-12-08 22:15", "Move the car"),
            "remind me to call mom in 10 mins please": reminder("2026-12-08 21:40", "Call mom"),
            "ok, remind me in an hour and a half to stretch": reminder("2026-12-08 23:00", "Stretch"),
            "can you remind me in 5 minutes to flip the board?": reminder("2026-12-08 21:35", "Flip the board"),
            "remind me in 1h to check the resin": reminder("2026-12-08 22:30", "Check the resin"),
            "remind me in three hours about the oven": reminder("2026-12-09 00:30", "The oven"),
            # review of #51: compound durations, and fillers out of the text
            "remind me in 1 hour 30 minutes to check": reminder("2026-12-08 23:00", "Check"),
            "remind me in 1 hour and 30 minutes to check": reminder("2026-12-08 23:00", "Check"),
            "remind me in 2h 15m to check": reminder("2026-12-08 23:45", "Check"),
            "remind me in 1.5 hours to check": reminder("2026-12-08 23:00", "Check"),
            "remind me in 90 minutes to check": reminder("2026-12-08 23:00", "Check"),
            "remind me in 2 hours bro to eat": reminder("2026-12-08 23:30", "Eat"),
            "remind me in 1m to stretch": reminder("2026-12-08 21:31", "Stretch"),
        }
        for text, call in cases.items():
            with self.subTest(text):
                self.assertEqual(self.route(text), call)

    def test_clock_times(self):
        cases = {
            "remind me at 9 tomorrow to fuel the car": reminder("2026-12-09 09:00", "Fuel the car"),
            "remind me tomorrow at 9 to put fuel in the w124":
                reminder("2026-12-09 09:00", "Put fuel in the w124"),
            "remind me at 21:45 to stretch": reminder("2026-12-08 21:45", "Stretch"),
            "remind me at 10 pm to water the plants": reminder("2026-12-08 22:00", "Water the plants"),
            "remind me at 10 to go to bed": reminder("2026-12-08 22:00", "Go to bed"),
            "remind me at 7 to fuel the car": reminder("2026-12-09 07:00", "Fuel the car"),
            "remind me tomorrow at 3 to call the bank": reminder("2026-12-09 15:00", "Call the bank"),
            "remind me at 7:30 tomorrow morning to take the bins out":
                reminder("2026-12-09 07:30", "Take the bins out"),
            "remind me tonight at 11 to check the print": reminder("2026-12-08 23:00", "Check the print"),
        }
        for text, call in cases.items():
            with self.subTest(text):
                self.assertEqual(self.route(text), call)
        afternoon = datetime.datetime(2026, 12, 8, 14, 0)
        self.assertEqual(self.route("remind me about the meeting at 3", now=afternoon),
                         reminder("2026-12-08 15:00", "The meeting"))
        self.assertEqual(self.route("remind me at 12 to eat", now=afternoon.replace(hour=8)),
                         reminder("2026-12-08 12:00", "Eat"))

    def test_a_bare_hour_is_the_next_waking_one(self):
        # mock-main QA run: left to the model, "remind me at 3 about the meeting with popescu" said
        # at 21:30 was saved for 03:00 5/5 while Appy said "3 PM tomorrow". A bare hour is now the
        # next such time between 07:00 and 23:59 ("at 11" at 21:30 is still 23:00 tonight)
        night = datetime.datetime(2026, 12, 6, 0, 30)
        cases = (("remind me about the meeting at 3", NOW, reminder("2026-12-09 15:00", "The meeting")),
                 ("remind me at 3 to call the bank", night, reminder("2026-12-06 15:00", "Call the bank")),
                 ("remind me at 1 to check", NOW, reminder("2026-12-09 13:00", "Check")),
                 ("remind me at 11 to go to bed", NOW, reminder("2026-12-08 23:00", "Go to bed")),
                 ("remind me at 12 to call", NOW, reminder("2026-12-09 12:00", "Call")))
        for text, now, call in cases:
            with self.subTest(text):
                self.assertEqual(self.route(text, now=now), call)

    def test_unsure_times_are_left_to_the_model(self):
        # a phrase the resolver doesn't fully read isn't pinned. Still a reminder: desk_add is forced
        for text, now in (("remind me in the morning to fuel the car", NOW),
                          ("remind me in 10 minutes to call alex and in 20 to call mom", NOW),
                          ("remind me at 9 or 10 to call", NOW)):
            with self.subTest(text):
                self.assertEqual(self.route(text, now=now), ForcedCall("desk_add", None))

    def test_minutes_across_a_dst_change(self):
        # the clock in Bucharest goes 03:00 -> 04:00 on 29 Mar 2026: 90 minutes after 02:30 is 05:00
        old = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Bucharest"
        time.tzset()
        try:
            self.assertEqual(self.route("remind me in 90 minutes to sleep",
                                        now=datetime.datetime(2026, 3, 29, 2, 30)),
                             reminder("2026-03-29 05:00", "Sleep"))
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()

    def test_reminders_the_model_still_dates(self):
        # no time, or one the code doesn't resolve (a weekday): the model picks, as before
        for text in ("remind me to look into the workbench nas", "remind me to order more filament",
                     "remind me about the dentist", "remind me to call the dentist friday at 10"):
            with self.subTest(text):
                self.assertEqual(self.route(text), ForcedCall("desk_add", None))

    def test_not_reminders(self):
        for text in ("remind me what we did in 2 hours yesterday", "remind me what time the shop opens",
                     "i'll be back in 20 minutes", "the print finishes at 9 tomorrow",
                     # review of #51: questions and negations aren't requests
                     "did you remind me at 9?", "why didn't you remind me at 9 to call mom",
                     "don't remind me in 20 minutes", "remember to remind me at 9",
                     "can you not remind me in 20 minutes"):
            with self.subTest(text):
                call = self.route(text)
                self.assertFalse(call and call.fallback_args and call.fallback_args.get("remind"), call)

    def test_the_turn_clock_by_default(self):
        # main stamps the message with tools.turn_time(): the router reads the same clock
        tools.new_turn("remind me in 20 minutes to check the print", now=NOW)
        try:
            self.assertEqual(tools.forced_call("remind me in 20 minutes to check the print", frozenset()),
                             reminder("2026-12-08 21:50", "Check the print"))
        finally:
            tools.new_turn("")

    def test_no_desk_no_reminder(self):
        tools.set_desk(None)
        self.assertIsNone(self.route("remind me in 20 minutes to check the print"))


class MidnightTests(RouterCase):
    """Before 05:00 he hasn't slept: his "tomorrow" is the calendar today (report 2 §5.3: 0/10
    in base, and a stamp hint moved the reminder into `due`)."""

    def test_effective_today(self):
        for clock, day in (("2026-12-06 00:30", 5), ("2026-12-06 04:59", 5), ("2026-12-06 05:01", 6),
                           ("2026-12-05 23:59", 5), ("2026-12-06 12:00", 6)):
            with self.subTest(clock):
                now = datetime.datetime.fromisoformat(clock)
                self.assertEqual(tools.effective_today(now), datetime.date(2026, 12, day))

    def test_reminder_tomorrow_after_midnight(self):
        now = datetime.datetime(2026, 12, 6, 0, 30)
        self.assertEqual(self.route("remind me tomorrow at 9 to put fuel in the w124", now=now),
                         reminder("2026-12-06 09:00", "Put fuel in the w124"))
        self.assertEqual(self.route("remind me at 9 to put fuel in the w124", now=now),
                         reminder("2026-12-06 09:00", "Put fuel in the w124"))
        self.assertEqual(self.route("remind me in 2 hours to sleep", now=now),
                         reminder("2026-12-06 02:30", "Sleep"))

    def test_weather_tomorrow_after_midnight(self):
        # the router's day is pinned then: the model counts from the calendar date
        now = datetime.datetime(2026, 12, 6, 1, 10)
        self.assertEqual(self.route("what's the weather like tomorrow?", now=now),
                         ForcedCall("get_weather", {"day": 0}, pinned=("day",)))
        self.assertEqual(self.route("what's the weather like the day after tomorrow?", now=now),
                         ForcedCall("get_weather", {"day": 1}, pinned=("day",)))
        self.assertEqual(self.route("what's the weather like tomorrow?",
                                    now=datetime.datetime(2026, 12, 6, 5, 10)),
                         ForcedCall("get_weather", {"day": 1}))

    def test_weather_day(self):
        night = datetime.datetime(2026, 12, 6, 1, 10)  # Sun, still Saturday for him
        cases = {"tomorrow": 0, "tommorrow": 0, "day after tomorrow": 1, "today": 0, "tonight": 0,
                 "sunday": 0, "monday": 1, "in 2 days": 1, "the weekend": 0}
        for text, day in cases.items():
            with self.subTest(text):
                self.assertEqual(tools.weather_day(text, night), day)
        # a weekday name counts from the calendar date: at Sat 00:30, "friday" is next Friday
        self.assertEqual(tools.weather_day("weather on friday?", datetime.datetime(2026, 12, 5, 0, 30)), 6)
        self.assertEqual(tools.weather_day("weather on saturday?", datetime.datetime(2026, 12, 5, 0, 30)), 0)
        self.assertEqual(tools.weather_day("tmr", datetime.date(2026, 12, 6)), 1)
        self.assertEqual(tools.weather_day("the weekend", datetime.date(2026, 12, 12)), 0)  # a Saturday
        self.assertEqual(tools.weather_day("the weekend", datetime.date(2026, 12, 13)), 0)  # a Sunday


class MemoryRouterTests(RouterCase):
    def test_memory_vs_desk(self):
        # memory_route: the right place 40/80 in base, and "saved" with no write 28/80
        cases = {
            "the fucking sensor bracket broke. have to reprint it. note that please": ForcedCall("desk_add", None),
            "remember that the meeting with my professor is on friday": ForcedCall("desk_add", None),
            "remember that dummy's wrist servo is an MG996R": ForcedCall("desk_add", None),
            "note that the printer nozzle is 0.4": ForcedCall("desk_add", None),
            "remember that i hate country music":
                ForcedCall("memory_remember", {"text": "i hate country music", "slug": "music"}),
            "remember my sister's name is ana": ForcedCall("memory_remember", {"text": "my sister's name is ana"}),
            # the fact is a pronoun: only the model knows the song, never save "i like it"
            "nice. remember that i love this song": ForcedCall("memory_remember", None),
            "ok cool, remember i like this one": ForcedCall("memory_remember", None),
            "remember that i like it": ForcedCall("memory_remember", None),
            "remember it": ForcedCall("memory_remember", None),
            # "remember" later in the message
            "haha nice. remember that my sister's name is ana":
                ForcedCall("memory_remember", {"text": "my sister's name is ana"}),
            "you didn't remember it right. remember that i like this song by prince":
                ForcedCall("memory_remember", None),
            "bro remember that i hate country music":
                ForcedCall("memory_remember", {"text": "i hate country music", "slug": "music"}),
            "remember that i'm allergic to peanuts": ForcedCall("memory_remember", {"text": "i'm allergic to peanuts"}),
            # review of #51: facts about him, not desk items
            # ("arm" would name the fixture's "Dummy robot arm": a project word goes to the desk)
            "remember that i broke my leg when i was 12":
                ForcedCall("memory_remember", {"text": "i broke my leg when i was 12"}),
            "remember that i always reprint parts in petg":
                ForcedCall("memory_remember", {"text": "i always reprint parts in petg"}),
            "remember that tonight's vibe is lofi": ForcedCall("memory_remember", {"text": "tonight's vibe is lofi"}),
            # report 4: no fact verb, but about him ("I'll add that to your music notes", no call, 6/8)
            "remember that jazz puts me to sleep": ForcedCall("memory_remember", {"text": "jazz puts me to sleep"}),
            "remember that metal keeps me focused": ForcedCall("memory_remember", {"text": "metal keeps me focused"}),
            "remember that coffee after 6 messes with my sleep":
                ForcedCall("memory_remember", {"text": "coffee after 6 messes with my sleep"}),
            "this song broke my heart. remember that": ForcedCall("memory_remember", None),
            "the exam went well. remember that": ForcedCall("memory_remember", None),
            "i snapped my fingers to the beat, remember that": ForcedCall("memory_remember", None),
            "BTW, the fume extractor is broken. Remember that!": ForcedCall("memory_remember", None),
        }
        for text, call in cases.items():
            with self.subTest(text):
                self.assertEqual(self.route(text), call)

    def test_a_music_dislike_falls_back_to_the_djs_note(self):
        """Report 4: Gemma skipped the forced save of "i hate country music" 8/8 and the fallback,
        with no slug, filed it in core: the DJ reads only the music note's Dislike lines."""
        music = {"remember that i hate country music": "i hate country music",
                 "remember that i don't like songs by creed": "i don't like songs by creed",
                 "remember that i hate hello by adele": "i hate hello by adele",
                 }
        for text, fact in music.items():
            with self.subTest(text):
                self.assertEqual(self.route(text),
                                 ForcedCall("memory_remember", {"text": fact, "slug": "music"}))
        # a dislike that may not be music: core, as before (no fallback lost 2/8 of them)
        for text, fact in (("remember that i hate mondays", "i hate mondays"),
                           ("remember that i hate nickelback", "i hate nickelback")):
            with self.subTest(text):
                self.assertEqual(self.route(text), ForcedCall("memory_remember", {"text": fact}))
        # an artist the DJ knows
        tools.set_dj(type("DJ", (), {"names_artist": lambda self, w: w.lower() == "nickelback",
                                     "names_playlist": lambda self, w: False})())
        try:
            self.assertEqual(self.route("remember that i hate nickelback"),
                             ForcedCall("memory_remember", {"text": "i hate nickelback", "slug": "music"}))
        finally:
            tools.set_dj(None)
        # likes stay as they were: core keeps them (memory_remember)
        self.assertEqual(self.route("remember that i love ac/dc"),
                         ForcedCall("memory_remember", {"text": "i love ac/dc"}))

    def test_a_later_note_is_not_a_fact(self):
        # "note" only at the start: later in a message it's mostly news for the journal (replay)
        self.assertIsNone(self.route("fucking finally! note the test run and the finale of phase 1"))

    def test_questions_are_not_saved(self):
        # the one replay regression of the round-2 candidate
        for text in ("remember anything about planned future updates/versions for you, appy?",
                     "remember anything about planned future updates for you appy",
                     "you remember anything about any updates?", "nice. remember what i told you?",
                     "ok. remember when fifi drove off the desk", "so, remember the kenny loggins song?",
                     # review of #51: reminiscing, not a save
                     "lol, remember that guy from the meetup", "haha, remember that video i showed you",
                     "man, remember that party last friday", "remember that guy from the meetup",
                     # about him, but reminiscing
                     "remember that guy who sold me the servos", "lol remember that time you woke me up",
                     "remember that video you sent me"):
            with self.subTest(text):
                self.assertIsNone(self.route(text))

    def test_desk_without_memory(self):
        tools.set_memory(None)
        self.assertEqual(self.route("the sensor bracket broke. note that"), ForcedCall("desk_add", None))
        self.assertIsNone(self.route("remember that i hate country music"))

    def test_desky_needs_the_desk(self):
        tools.set_desk(None)
        self.assertEqual(self.route("BTW, the fume extractor is broken. Remember that!"),
                         ForcedCall("memory_remember", None))


if __name__ == "__main__":
    unittest.main()
