import contextlib
import datetime
import io
import json
import unittest
from unittest import mock

import tools
from clocks import since_boot
from status import SpeechActivity, StatusTracker


class StatusTrackerTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.tracker = StatusTracker(self.sent.append)

    def test_speaking_only_once_audio_plays(self):
        # Regression: the mascot's mouth moved for ~1s before any sound, because the
        # first streamed token already counted as "speaking"
        t = self.tracker
        t.set_phase("thinking")
        t.set_phase("thinking")
        t.set_phase("replying")
        t.set_audio("queued")        # first sentence is being synthesised
        self.assertEqual(self.sent, ["thinking"])
        t.set_audio("playing")
        t.set_audio("silent")        # gap between sentences: still replying
        t.set_phase("idle")
        self.assertEqual(self.sent, ["thinking", "speaking", "idle"])

    def test_audio_outlasting_the_turn(self):
        t = self.tracker
        t.set_phase("replying")
        t.set_audio("queued")
        t.set_audio("playing")
        t.set_phase("idle")  # LLM done, audio still playing
        self.assertEqual(self.sent[-1], "speaking")
        t.set_audio("silent")
        self.assertEqual(self.sent[-1], "idle")

    def test_queued_audio_after_the_turn_keeps_thinking(self):
        t = self.tracker
        t.set_phase("replying")
        t.set_audio("queued")
        t.set_phase("idle")  # stream ended before the audio started
        self.assertEqual(self.sent, ["thinking"])
        t.set_audio("playing")
        t.set_audio("silent")
        self.assertEqual(self.sent, ["thinking", "speaking", "idle"])

    def test_trailing_speech_during_tool_round_falls_back_to_thinking(self):
        t = self.tracker
        t.set_phase("replying")
        t.set_audio("queued")
        t.set_audio("playing")
        t.set_phase("thinking")  # tool call starts while pre-tool sentence plays
        t.set_audio("silent")
        self.assertEqual(self.sent, ["thinking", "speaking", "thinking"])
        t.set_phase("replying")  # the answer streams, but isn't audible yet
        self.assertEqual(self.sent[-1], "thinking")
        t.set_audio("queued")
        t.set_audio("playing")
        self.assertEqual(self.sent, ["thinking", "speaking", "thinking", "speaking"])

    def test_rejects_unknown_audio_state(self):
        with self.assertRaises(ValueError):
            self.tracker.set_audio("loud")

    def test_force_publish_resends(self):
        self.tracker.publish(force=True)
        self.tracker.publish(force=True)
        self.tracker.publish()
        self.assertEqual(self.sent, ["idle", "idle"])

    def test_rejects_unknown_phase(self):
        with self.assertRaises(ValueError):
            self.tracker.set_phase("dancing")


    def test_message_typed_while_talking_keeps_thinking(self):
        # Regression: typing while Appy was still talking flashed "idle" when the
        # audio ended, closing the UI's "thinking" badge and opening a second one.
        t = self.tracker
        t.set_phase("replying")
        t.set_audio("playing")
        t.set_phase("idle")          # previous answer streamed, audio still playing
        t.queue_turn()               # user types the next message
        t.set_audio("silent")        # audio ends
        self.assertEqual(self.sent, ["thinking", "speaking", "thinking"])
        t.begin_turn(queued=True)    # the queued message's turn starts
        t.set_phase("replying")
        t.set_audio("playing")
        t.set_phase("idle")
        t.set_audio("silent")
        self.assertEqual(self.sent, ["thinking", "speaking", "thinking", "speaking", "idle"])

    def test_begin_turn_without_queue(self):
        self.tracker.begin_turn(queued=False)
        self.tracker.set_phase("idle")
        self.assertEqual(self.sent, ["thinking", "idle"])

    def test_late_speaking_end_does_not_hide_compacting(self):
        # The last sentence's audio can report "done" after compaction has started
        t = self.tracker
        t.set_phase("replying")
        t.set_audio("queued")
        t.set_audio("playing")
        t.set_phase("idle")
        t.set_phase("compacting")
        t.set_audio("silent")
        self.assertEqual(self.sent, ["thinking", "speaking", "compacting"])
        t.set_phase("idle")
        self.assertEqual(self.sent, ["thinking", "speaking", "compacting", "idle"])

    def test_typed_message_during_compaction_keeps_the_pill(self):
        t = self.tracker
        t.set_phase("compacting")
        t.queue_turn()
        self.assertEqual(self.sent, ["compacting"])
        t.set_phase("idle")  # compaction done: the queued message is next
        self.assertEqual(self.sent, ["compacting", "thinking"])

    def test_end_of_compaction_does_not_cancel_listening(self):
        # The user starts talking while compaction runs: the UI shows "listening"
        # (from the wake event) and must not be knocked back to idle
        t = self.tracker
        t.set_phase("compacting")
        t.heard_speech()
        t.set_phase("idle")
        self.assertEqual(self.sent, ["compacting"])
        t.begin_turn(queued=False)
        self.assertEqual(self.sent, ["compacting", "thinking"])

    def test_late_speaking_end_does_not_cancel_listening(self):
        t = self.tracker
        t.set_audio("playing")
        t.heard_speech()
        t.set_audio("silent")
        self.assertEqual(self.sent, ["speaking"])

    def test_a_voice_while_he_talks_with_the_ear_open_keeps_him_talking(self):
        # live, 31 Dec: the ear heard Appy himself, and his mouth stopped mid-sentence
        t = self.tracker
        self.assertTrue(t.heard_speech(over_him=True))  # thinking up an answer: that's Tudor
        t.begin_turn(queued=False)
        t.set_audio("playing")
        self.assertFalse(t.heard_speech(over_him=True))
        t.set_audio("silent")
        t.set_phase("idle")
        self.assertEqual(self.sent, ["thinking", "speaking", "thinking", "idle"])
        self.assertTrue(t.heard_speech())

    def test_only_a_voice_that_counts_wakes_the_overlay(self):
        import inspect
        import main
        self.assertIn("if status.heard_speech(over_him=ear.left_open):\n            ui.wake()",
                      inspect.getsource(main.main))

    def test_discarded_speech_resends_the_real_state(self):
        t = self.tracker
        t.heard_speech()
        t.speech_discarded()
        self.assertEqual(self.sent, ["idle"])
        t.set_phase("thinking")
        t.set_phase("idle")
        self.assertEqual(self.sent, ["idle", "thinking", "idle"])

    def test_announce_is_followed_by_derived_state(self):
        self.tracker.announce("booting")
        self.tracker.publish()  # still idle, but must be re-sent to clear "booting"
        self.assertEqual(self.sent, ["booting", "idle"])


class ProviderWarningTests(unittest.TestCase):
    def setUp(self):
        try:
            import voice
        except ImportError as e:  # sounddevice / kokoro not installed
            self.skipTest(str(e))
        self.warn = voice.provider_warning

    def test_warns_when_cuda_silently_fell_back_to_cpu(self):
        msg = self.warn("CUDAExecutionProvider", ["CPUExecutionProvider"])
        self.assertIn("CUDAExecutionProvider", msg)
        self.assertIn("onnxruntime-gpu", msg)

    def test_quiet_when_the_provider_is_active(self):
        self.assertIsNone(self.warn("CUDAExecutionProvider", ["CUDAExecutionProvider", "CPUExecutionProvider"]))
        self.assertIsNone(self.warn(None, ["CPUExecutionProvider"]))


class SpeechActivityTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.a = SpeechActivity(self.events.append)

    def test_playing_only_when_audio_starts(self):
        a = self.a
        a.add(); a.add()
        self.assertEqual(self.events, ["queued"])
        a.playing(); a.done()
        a.playing()  # second sentence of the same burst
        self.assertTrue(a.active)
        a.done()
        a.done()  # extra done() is ignored
        self.assertEqual(self.events, ["queued", "playing", "silent"])
        self.assertFalse(a.active)

    def test_playing_with_nothing_queued_is_ignored(self):
        self.a.playing()
        self.assertEqual(self.events, [])

    def test_failed_synthesis_goes_silent_without_playing(self):
        self.a.add(); self.a.done()
        self.assertEqual(self.events, ["queued", "silent"])

    def test_each_burst_reports_playing_again(self):
        a = self.a
        a.add(); a.playing(); a.done()
        a.add(); a.playing(); a.done()
        self.assertEqual(self.events, ["queued", "playing", "silent"] * 2)


# Shaped like Open-Meteo's response (what tools._fetch_weather caches)
FAKE_OPEN_METEO = {
    "current": {"temperature_2m": 3.7, "apparent_temperature": 1.0, "weather_code": 61,
                "wind_speed_10m": 9.0, "is_day": 1},
    "hourly": {"time": ["2026-11-26T13:00"], "temperature_2m": [4.0], "weather_code": [61],
               "precipitation_probability": [40]},
    "daily": {
        "time": [f"2026-11-{d}" for d in range(26, 33)],
        "weather_code": [61, 3, 61, 0, 2, 71, 95],
        "temperature_2m_max": [4.8, 6.0, 5.0, 7.5, 8.0, 1.0, 9.0],
        "temperature_2m_min": [1.0, 2.0, -0.4, 0.5, 1.5, -3.0, 4.0],
        "precipitation_probability_max": [80, 20, 45, 0, 10, 60, 70],
    },
}


class WeatherToolTests(unittest.TestCase):
    def setUp(self):
        self._cache = dict(tools._weather_cache)
        tools._weather_cache.update(data=FAKE_OPEN_METEO, ts=since_boot())

    def tearDown(self):
        tools._weather_cache.clear()
        tools._weather_cache.update(self._cache)

    def test_today_has_current_conditions_but_no_other_days(self):
        data = json.loads(tools.get_weather())
        self.assertEqual(data["current"]["temp_c"], 3.7)
        self.assertEqual(data["today"]["weekday"], "Thursday")
        # Other days are left out, so asking about them means calling again (and
        # that call is what shows the weather card)
        self.assertNotIn("forecast", data)
        self.assertNotIn("6.0", json.dumps(data["today"]))

    def test_forecast_day(self):
        data = json.loads(tools.run_tool("get_weather", '{"day": 2}'))
        self.assertEqual(data["forecast"]["weekday"], "Saturday")
        self.assertEqual((data["forecast"]["high_c"], data["forecast"]["low_c"]), (5.0, -0.4))

    def test_bad_days(self):
        self.assertIn("up to 6 days", tools.run_tool("get_weather", '{"day": 7}'))
        self.assertIn("up to 6 days", tools.run_tool("get_weather", '{"day": -1}'))
        self.assertIn("must be a number", tools.run_tool("get_weather", '{"day": "soon"}'))
        self.assertIn('"day":1', tools.run_tool("get_weather", '{"day": "1"}'))


class WeatherClockTests(unittest.TestCase):
    """What of today is over: the hours in next_12_hours, and the day's high and low."""

    @staticmethod
    def data(high_at=14, low_at=5):
        """Two days by the hour, from today's midnight."""
        temps = [8.0] * 48
        temps[high_at], temps[low_at] = 12.5, 3.0
        return {**FAKE_OPEN_METEO, "utc_offset_seconds": 7200,
                "hourly": {"time": [f"2026-11-{26 + h // 24}T{h % 24:02}:00" for h in range(48)],
                           "temperature_2m": temps, "weather_code": [3] * 48,
                           "precipitation_probability": [0] * 48},
                "daily": {**FAKE_OPEN_METEO["daily"], "temperature_2m_max": [12.5] * 7,
                          "temperature_2m_min": [3.0] * 7}}

    def weather(self, hour, minute, **data):
        local = datetime.datetime(2026, 11, 26, hour, minute,
                                  tzinfo=datetime.timezone(datetime.timedelta(hours=2)))

        class Clock(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return local.astimezone(tz) if tz else local.replace(tzinfo=None)

        with mock.patch.dict(tools._weather_cache, data=self.data(**data), ts=since_boot()), \
                mock.patch.object(datetime, "datetime", Clock):
            return json.loads(tools.get_weather())

    def test_the_hourly_list_has_no_past_hours(self):
        for hour, minute, first, last in ((14, 5, "15:00", "02:00"), (14, 0, "14:00", "01:00"),
                                          (23, 40, "00:00", "11:00")):
            with self.subTest(f"{hour}:{minute}"):
                hours = [h["time"] for h in self.weather(hour, minute)["next_12_hours"]]
                self.assertEqual((len(hours), hours[0], hours[-1]), (12, first, last))

    def test_a_past_high_is_marked_as_past(self):
        today = self.weather(21, 30)["today"]
        self.assertEqual(today["high_c"], 12.5)
        self.assertEqual(today["high_when"], "already past, was around 14:00")
        self.assertEqual(today["low_when"], "already past, was around 05:00")

    def test_a_coming_high_and_one_right_now(self):
        self.assertEqual(self.weather(9, 10)["today"]["high_when"], "still to come, around 14:00")
        self.assertEqual(self.weather(14, 20)["today"]["high_when"], "about now")
        self.assertEqual(self.weather(21, 30, low_at=23)["today"]["low_when"], "still to come, around 23:00")

    def test_no_hours_of_today_no_claim(self):
        data = self.data()
        data["hourly"] = {k: v[24:] for k, v in data["hourly"].items()}
        with mock.patch.object(self, "data", lambda: data):
            self.assertNotIn("high_when", self.weather(21, 30)["today"])

    def test_the_request_asks_for_the_whole_day_by_the_hour(self):
        # forecast_hours would leave out the hours before now, and with them when the high was
        with mock.patch.object(tools, "_http") as http, mock.patch.dict(tools._weather_cache):
            tools._fetch_weather()
        self.assertNotIn("forecast_hours", http.get.call_args[0][0])


class ForcedCallTests(unittest.TestCase):
    def test_weather_words_force_the_tool(self):
        for text in ["what's the weather", "will it rain later", "hi there. what's the weather btw",
                     "do I need an umbrella", "how many degrees outside", "is it snowing?"]:
            self.assertEqual(tools.forced_call(text, frozenset()).name, "get_weather", text)

    def test_time_follow_ups_only_after_a_recent_weather_turn(self):
        recent = frozenset({"get_weather"})
        for text in ["and 3 hours from now?", "and right now again?", "wb in 2 days",
                     "tomorrow?", "how about at 5 pm today", "and saturday?"]:
            self.assertEqual(tools.forced_call(text, recent).name, "get_weather", text)
            self.assertIsNone(tools.forced_call(text, frozenset()), text)

    def test_print_questions_force_the_status(self):
        # live 2026-12-06: "how's the print looking now?" got "It's still paused" from memory,
        # 15 s after it had resumed
        tools.set_printer(object())
        try:
            for text in ["how's the print looking now?", "how's the print going", "is the print done",
                         "what's the 3D printer printing right now?", "check the printer",
                         "how long left on the print", "hows the printer doing"]:
                self.assertEqual(tools.forced_call(text, frozenset()).name, "printer_status", text)
            # his answer to "which print?": said without a look, it was made up
            which = "Which print are we talking about, the bracket or something else?"
            for text in ("the 3d printer bud", "the print", "on the printer"):
                self.assertEqual(tools.forced_call(text, frozenset(), last_reply=which).name, "printer_status", text)
                self.assertIsNone(tools.forced_call(text, frozenset(), last_reply="Playing Hero."), text)
            for text in ("the bracket", "never mind", "i'll print it later when i'm home"):
                self.assertIsNone(tools.forced_call(text, frozenset(), last_reply=which), text)
            recent = frozenset({"printer_status"})
            for text in ["check", "and now?", "done yet?", "how long left?"]:
                self.assertEqual(tools.forced_call(text, recent).name, "printer_status", text)
                self.assertIsNone(tools.forced_call(text, frozenset()), text)
            for text in ["turn on the printer light", "light up the printer", "I just started a print",
                         "turn on the lamp", "nice print!"]:
                self.assertIsNone(tools.forced_call(text, frozenset()), text)
        finally:
            tools.set_printer(None)

    def test_print_questions_without_a_printer_are_left_alone(self):
        self.assertIsNone(tools.forced_call("how's the print going", frozenset()))

    def test_ordinary_messages_are_left_alone(self):
        recent = frozenset({"get_weather"})
        for text in ["thanks!", "ok cool", "my coffee is cold", "tell me a joke", "yo"]:
            self.assertIsNone(tools.forced_call(text, recent), text)

    def test_fallback_day(self):
        thursday = datetime.date(2026, 11, 26)
        cases = {
            "what's the weather": 0, "and 3 hours from now?": 0, "at 5 pm today": 0,
            "tomorrow?": 1, "the day after tomorrow": 2, "wb in 2 days": 2,
            "in three days": 3, "saturday?": 2, "on thursday": 0, "next thursday": 7,
            "monday": 4,
        }
        for text, day in cases.items():
            self.assertEqual(tools.weather_day(text, thursday), day, text)


class StateDJ:
    """A DJ stand-in that only reports Riff's state ("closed", "paused", "playing")."""

    def __init__(self, state="playing", playlists=("Gym", "Late Night Coding", "rock and shit",
                                                   "Heavy Hitters")):
        self.state = state
        self.playlists = {p.lower() for p in playlists}

    def riff_state(self):
        return self.state

    def names_playlist(self, words):
        return words.lower() in self.playlists


class MusicForcedCallTests(unittest.TestCase):
    def setUp(self):
        tools.set_dj(StateDJ("playing"))

    def tearDown(self):
        tools.set_dj(None)

    def forced(self, text, **kw):
        call = tools.forced_call(text, frozenset(), **kw)
        return (call.name, call.fallback_args) if call else None

    def test_music_commands(self):
        control = lambda action: ("music_control", {"action": action})  # noqa: E731
        play = lambda **args: ("play_music", args)  # noqa: E731
        cases = {
            "Pause.": control("pause"),
            "pause the music": control("pause"),
            "Appy, stop the music please": control("pause"),
            "resume": control("resume"),
            "unpause it": control("resume"),
            "Play.": control("resume"),
            "Skip.": control("next"),
            "skip this song": control("next"),
            "next song": control("next"),
            "next track please": control("next"),
            "previous song": control("previous"),
            "go back a song": control("previous"),
            "turn it up": control("volume_up"),
            "louder!": control("volume_up"),
            "turn it down": control("volume_down"),
            "quieter please": control("volume_down"),
            "what's playing?": control("now_playing"),
            "What song is this?": control("now_playing"),
            "what's this song": control("now_playing"),
            # seen live: "rn" and the past tense weren't checked, and the model answered
            # from memory (wrongly)
            "play something else from the same album": play(kind="same_album"),
            "can you play another one from this album?": play(kind="same_album"),
            "a different song from this album please": play(kind="same_album"),
            "play another song off this album": play(kind="same_album"),
            "what's playing rn?": control("now_playing"),
            "what's playing right now": control("now_playing"),
            "What was playing?": control("now_playing"),
            "what was that song": control("now_playing"),
            "what song was that?": control("now_playing"),
            "what was the last song": control("now_playing"),
            "what are we listening to": control("now_playing"),
            "play my liked songs": play(kind="liked"),
            "play some music": play(kind="liked"),
            "Play my gym playlist.": play(query="gym", kind="playlist"),
            "play the late night coding playlist": play(query="late night coding", kind="playlist"),
            "play some Radiohead": play(query="Radiohead", kind="artist"),
            "play something by Daft Punk": play(query="Daft Punk", kind="artist"),
            "queue Paranoid Android": play(query="Paranoid Android", kind="track", queue=True),
            "add Hello by Adele to the queue": play(query="Hello by Adele", kind="track", queue=True),
            "Play Karma Police.": play(query="Karma Police", kind="track"),
            "hey appy, can you play Bohemian Rhapsody": play(query="Bohemian Rhapsody", kind="track"),
            # live 20 Dec: "you can play some music" forced nothing, and Gemma wrote the call
            # out as text instead of making it
            "you can play some music": play(kind="liked"),
            "you could play something chill": play(query="chill", kind="vibe"),
            # live 20 Dec: "yo bud, …" forced nothing, and the call was written as text again
            "yo bud, play me should i stay or should i go": play(query="should i stay or should i go",
                                                                  kind="track"),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.forced(text), expected)

    def test_you_can_play_is_only_a_request_for_music(self):
        # review: "you can play X" is said about Dummy or a game too; only music forms count
        for text in ("you can play with Dummy", "you can play dead", "you can play that one later yourself",
                     "you could play it louder", "Appy, you could play Karma Police"):
            with self.subTest(text):
                self.assertIsNone(self.forced(text))

    def test_restart_phrases(self):
        # seen live: "restart it" reached music_control as the action "play_music"
        restart = ("music_control", {"action": "restart"})
        texts = ("restart it", "restart the song", "restart this song", "restart that one",
                 "replay the song", "replay this track", "replay that song",
                 "play it again from the start", "play this song from the beginning",
                 "play that song again from the start", "play that one from the start",
                 "start it over", "start the song over", "start that song over",
                 "play it from the top", "ok restart it", "can you restart it?")
        for text in texts:
            with self.subTest(text=text):
                self.assertEqual(self.forced(text), restart)
        self.assertEqual(self.forced("play it again"), ("music_control", {"action": "resume"}))
        # (review) "replay that" can be "say that again"; not forced
        for text in ("replay that", "replay it", "replay this"):
            with self.subTest(text=text):
                self.assertIsNone(self.forced(text))
        # only while music plays: open but paused, "restart" may be about something else
        for state in ("paused", "closed"):
            tools.set_dj(StateDJ(state))
            for text in texts:
                with self.subTest(state=state, text=text):
                    self.assertIsNone(self.forced(text))  # never a play_music with a junk query

    def test_repeat_phrases(self):
        control = lambda action: ("music_control", {"action": action})  # noqa: E731
        cases = {
            "put this on repeat": control("repeat_song"),
            "repeat this song": control("repeat_song"),
            "loop this": control("repeat_song"),
            "repeat the playlist": control("repeat_all"),
            "repeat the album": control("repeat_all"),
            "stop repeating": control("repeat_off"),
            "turn off repeat": control("repeat_off"),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.forced(text), expected)
        # his own words again, please: it looped the song and said "It's on loop."
        for text in ("repeat that", "Appy, can you repeat that?", "could you repeat that please", "can you repeat it?"):
            with self.subTest(text=text):
                self.assertIsNone(self.forced(text))
        tools.set_dj(StateDJ("closed"))
        for text in cases:
            with self.subTest(closed=text):
                self.assertIsNone(self.forced(text))

    def test_playlist_edits_pin_their_action(self):
        # seen live: "add this to my qwerty bench test playlist" called create, and a
        # second playlist of that name was made; the model's other args are kept
        for text in ("add this to my Gym playlist", "remove this from Gym"):
            with self.subTest(text=text):
                self.assertEqual(tools.forced_call(text, frozenset()).pinned, ("action",))
        for text in ("make me a heavy playlist", "save this as a playlist", "skip", "play hello"):
            with self.subTest(unpinned=text):
                self.assertEqual(tools.forced_call(text, frozenset()).pinned, ())

    def test_new_playlists_and_two_requests_are_not_forced_edits(self):
        # re-review: these were forced as add (with the whole rest as the name), and the
        # pin turned the model's create into an add, maybe into an existing playlist
        for text in ("add this to my gym playlist and make me a chill one",
                     "add this to my gym playlist and then make me a chill playlist",
                     "add this to a new playlist called Winter Bench",
                     "add this to a new playlist", "add this to a new chill playlist",
                     "add it to my new one", "put this in a new one",
                     "remove this from gym and play something chill"):
            with self.subTest(text=text):
                forced = self.forced(text)
                self.assertFalse(forced and forced[1].get("action") in ("add", "remove"), forced)
        # a name that merely has "and" in it still counts
        self.assertEqual(self.forced("add it to the rock and shit playlist"),
                         ("music_playlist", {"action": "add", "name": "rock and shit"}))

    def test_pin_only_for_the_same_playlist(self):
        force = tools.forced_call("add this to my qwerty bench test playlist", frozenset())
        self.assertTrue(force.pins({"action": "create", "name": "Qwerty Bench Test"}))
        self.assertTrue(force.pins({"action": "create", "name": "my Qwerty bench-test playlist"}))
        self.assertTrue(force.pins({"action": "create"}))
        self.assertFalse(force.pins({"action": "create", "name": "Chill Mix"}))

    def test_playlist_phrases(self):
        pl = lambda **args: ("music_playlist", args)  # noqa: E731
        cases = {
            "make me a heavy playlist": pl(action="create", vibe="heavy"),
            "Appy, make a chill playlist.": pl(action="create", vibe="chill"),
            "can you create a new workout playlist": pl(action="create", vibe="workout"),
            "make me a playlist for soldering": pl(action="create", vibe="soldering"),
            "make a playlist of sad songs": pl(action="create", vibe="sad songs"),
            "save this as a playlist": pl(action="save_session"),
            "save this session as a playlist": pl(action="save_session"),
            "save these songs to a playlist": pl(action="save_session"),
            "save this as a playlist called Friday Bench": pl(action="save_session", name="Friday Bench"),
            "make this a playlist": pl(action="save_session"),
            "make a playlist of this": pl(action="save_session"),
            "make me a playlist out of these songs": pl(action="save_session"),
            "turn this into a playlist": pl(action="save_session"),
            "add this to my Gym playlist": pl(action="add", name="Gym"),
            "add this song to Late Night Coding": pl(action="add", name="Late Night Coding"),
            "add it to the rock and shit playlist": pl(action="add", name="rock and shit"),
            "remove this from Gym": pl(action="remove", name="Gym"),
            "take this song off my gym playlist": pl(action="remove", name="gym"),
            "remove this song from my Heavy Hitters playlist": pl(action="remove", name="Heavy Hitters"),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.forced(text), expected)
        # the queue and the liked songs aren't playlists
        self.assertEqual(self.forced("add this to my queue"),
                         ("play_music", {"query": "this", "kind": "track", "queue": True}))
        self.assertIsNone(self.forced("add this to my liked songs"))
        self.assertIsNone(self.forced("add this to a playlist"))  # which one: the model asks
        self.assertIsNone(self.forced("add this to my playlist"))
        self.assertIsNone(self.forced("make me a playlist"))  # what kind: the model asks
        self.assertIsNone(self.forced("I made a playlist for the gym"))
        # not a playlist he has, nor the word "playlist": a task, a note, a reminder... the
        # model decides (reminders and notes are Appy's core features)
        for text in ("add this to my shopping list", "add that to my todo list",
                     "add it to my reminders", "add this to my calendar", "add it to my notes",
                     "delete this from my notes", "take it out of the oven",
                     "remove that from my list", "add this to my to-do list"):
            with self.subTest(not_a_playlist=text):
                self.assertIsNone(self.forced(text))
        # no playlist names to check against (none indexed yet): only "playlist" said counts
        tools.set_dj(StateDJ("playing", playlists=()))
        self.assertIsNone(self.forced("add this song to Late Night Coding"))
        self.assertEqual(self.forced("add this to my Gym playlist"), pl(action="add", name="Gym"))
        tools.set_dj(StateDJ("playing"))
        # editing needs something playing in a player that's open; making one doesn't
        tools.set_dj(StateDJ("closed"))
        self.assertIsNone(self.forced("add this to my Gym playlist"))
        self.assertIsNone(self.forced("remove this from Gym"))
        self.assertEqual(self.forced("make me a heavy playlist"), pl(action="create", vibe="heavy"))
        self.assertEqual(self.forced("save this as a playlist"), pl(action="save_session"))

    def test_vibe_phrases(self):
        vibe = lambda q: ("play_music", {"query": q, "kind": "vibe"})  # noqa: E731
        play = lambda **args: ("play_music", args)  # noqa: E731
        cases = {
            "play something heavy": vibe("heavy"),
            "put on something chill": vibe("chill"),
            "play me some smooth music": vibe("smooth"),
            "play me something chill": vibe("chill"),
            "Appy, play something for soldering at 2 am.": vibe("for soldering at 2 am"),
            "can you put on some chill songs": vibe("chill"),
            "play some heavy stuff": vibe("heavy"),
            "play some music for coding": vibe("coding"),
            "play music for a rainy day": vibe("a rainy day"),
            # not vibes: an artist, a song, plain music
            "play something by Daft Punk": play(query="Daft Punk", kind="artist"),
            "play something else by Metallica": play(query="Metallica", kind="artist"),
            "play some Radiohead": play(query="Radiohead", kind="artist"),
            "play some Metallica songs": play(query="Metallica songs", kind="artist"),
            "play some music by Queen": play(query="Queen", kind="artist"),
            "play something": play(kind="liked"),
            "play some music": play(kind="liked"),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.forced(text), expected)
        self.assertIsNone(self.forced("play something different"))
        self.assertIsNone(self.forced("put on something warm"))  # clothes, not music
        # a source after the vibe words, or a name with a vibe word in it: not a vibe
        not_vibes = {
            "play something heavy by Metallica": play(query="something heavy by Metallica", kind="track"),
            "play something from OK Computer": play(query="something from OK Computer", kind="track"),
            "play something off the new album": play(query="something off the new album", kind="track"),
            "play some Dark Tranquillity songs": play(query="Dark Tranquillity songs", kind="artist"),
            "put on some music of the eighties": None,
        }
        for text, expected in not_vibes.items():
            with self.subTest(not_vibe=text):
                self.assertEqual(self.forced(text), expected)
        artists = StateDJ("playing")
        artists.names_artist = lambda words: words.lower() == "nirvana"  # one of his artists
        tools.set_dj(artists)
        self.assertEqual(self.forced("play something Nirvana"), play(query="something Nirvana", kind="track"))
        self.assertEqual(self.forced("play something heavy"), vibe("heavy"))
        tools.set_dj(StateDJ("closed"))  # starting music needs no open player
        self.assertEqual(self.forced("play something heavy"), vibe("heavy"))

    def test_play_me_phrasings(self):
        # Seen live: "play me some Prince", "play me something different by Prince"
        play = lambda **args: ("play_music", args)  # noqa: E731
        cases = {
            "Play me some Prince.": play(query="Prince", kind="artist"),
            "play me something different by Prince": play(query="Prince", kind="artist"),
            "play something else by Metallica": play(query="Metallica", kind="artist"),
            "play music by Plini": play(query="Plini", kind="artist"),
            "play me Kiss": play(query="Kiss", kind="track"),
            "Can you play me Karma Police?": play(query="Karma Police", kind="track"),
            "play me my gym playlist": play(query="gym", kind="playlist"),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.forced(text), expected)

    def test_by_artist_phrasings(self):
        play = lambda **args: ("play_music", args)  # noqa: E731
        cases = {
            "play some music by Queen": play(query="Queen", kind="artist"),
            "play music by Plini": play(query="Plini", kind="artist"),
            "play me a song by Kiss": play(query="Kiss", kind="artist"),
            "play a song by Prince": play(query="Prince", kind="artist"),
            "play songs by Metallica": play(query="Metallica", kind="artist"),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.forced(text), expected)

    def test_vague_changes_are_left_to_the_model(self):
        # It knows what's playing; a regex guess would search for "something different"
        for text in ["play something different", "play me something else",
                     "play a different song", "play a different one"]:
            with self.subTest(text=text):
                self.assertIsNone(self.forced(text))

    def test_a_play_that_only_points_back_is_left_to_the_model(self):
        # Seen live: Appy named Chasing Cars, Tudor said "play it", and the forced call
        # searched for a song called "it" (It's Been Awhile by Staind). Only the model
        # knows what "it" is
        for state in ("playing", "paused", "closed"):
            tools.set_dj(StateDJ(state))
            for text in ["play it", "Play it.", "play that", "play this", "play that one",
                         "play this song", "play that track", "can you play it?", "Appy, play it",
                         "play it please", "play them", "play that song for me"]:
                with self.subTest(state=state, text=text):
                    self.assertIsNone(self.forced(text))
        tools.set_dj(StateDJ("playing"))
        self.assertEqual(self.forced("play it again"), ("music_control", {"action": "resume"}))
        self.assertEqual(self.forced("play this is it"),
                         ("play_music", {"query": "this is it", "kind": "track"}))

    def test_music_mentions_do_not_force(self):
        for text in ["I was listening to music earlier", "my sister plays guitar",
                     "what should I play tonight", "let's play a game", "can we play twenty questions",
                     "the next step is hard", "don't stop believing in yourself", "skip the small talk"]:
            with self.subTest(text=text):
                self.assertIsNone(self.forced(text))

    # HEARING-WORKAROUND(respeaker): delete with the workaround
    def test_strict_music_rejects_long_lyrics(self):
        lyric = "don't stop, play it again, play it all night long baby"
        self.assertIsNone(self.forced(lyric, strict_music=True))
        self.assertIsNone(self.forced("play that funky music white boy, play that funky music",
                                      strict_music=True))
        self.assertEqual(self.forced("skip", strict_music=True), ("music_control", {"action": "next"}))
        self.assertEqual(self.forced("play my gym playlist", strict_music=True),
                         ("play_music", {"query": "gym", "kind": "playlist"}))

    # HEARING-WORKAROUND(respeaker): delete with the workaround
    def test_strict_music_counts_the_command_not_his_name(self):
        # while music plays he must say "Appy": the name (and "hey", "can you") isn't
        # part of the length limit, so these are still forced
        for text, call in {
            "Hey Appy, play another one from this album": ("play_music", {"kind": "same_album"}),
            "Appy, play something else from the same album": ("play_music", {"kind": "same_album"}),
            "Hey happy, play another song from this album": ("play_music", {"kind": "same_album"}),
            "Hey Appy, can you skip this song?": ("music_control", {"action": "next"}),
        }.items():
            with self.subTest(text=text):
                self.assertEqual(self.forced(text, strict_music=True), call)

    def test_long_requests_are_fine_when_not_strict(self):
        self.assertEqual(self.forced("play that funky music white boy, play that funky music"),
                         ("play_music", {"query": "that funky music white boy, play that funky music",
                                         "kind": "track"}))

    def test_controls_need_riff_running(self):
        tools.set_dj(StateDJ("closed"))
        for text in ["skip", "pause", "turn it up", "what's playing", "play", "resume"]:
            with self.subTest(text=text):
                self.assertIsNone(self.forced(text))
        self.assertEqual(self.forced("play Karma Police"),
                         ("play_music", {"query": "Karma Police", "kind": "track"}))

    def test_ambiguous_controls_need_music_playing(self):
        tools.set_dj(StateDJ("paused"))
        for text in ["stop", "next", "go back", "what is this", "who is this", "what's this"]:
            with self.subTest(text=text):
                self.assertIsNone(self.forced(text))
        self.assertEqual(self.forced("skip this song"), ("music_control", {"action": "next"}))
        self.assertEqual(self.forced("pause"), ("music_control", {"action": "pause"}))
        self.assertEqual(self.forced("play"), ("music_control", {"action": "resume"}))
        tools.set_dj(StateDJ("playing"))
        self.assertEqual(self.forced("next"), ("music_control", {"action": "next"}))
        self.assertEqual(self.forced("stop"), ("music_control", {"action": "pause"}))

    def test_games_are_not_music(self):
        for text in ["play chess", "play hangman with me", "play a word game",
                     "play rock paper scissors", "play the role of a pirate",
                     "play devil's advocate", "let's play I spy", "play a quiz with me",
                     "play riddles"]:
            with self.subTest(text=text):
                self.assertIsNone(self.forced(text))

    def test_titles_keep_their_words(self):
        cases = {
            "play Happy": "Happy",
            "play Thanks": "Thanks",
            "play Please Please Please": "Please Please Please",
            "play Hello, please": "Hello",
            "play Hey Appy": "Hey Appy",
        }
        for text, query in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.forced(text), ("play_music", {"query": query, "kind": "track"}))
        self.assertEqual(self.forced("skip please"), ("music_control", {"action": "next"}))
        self.assertEqual(self.forced("pause, thanks"), ("music_control", {"action": "pause"}))

    def test_appy_misheard_as_happy_still_addresses_him(self):
        # seen live: Whisper wrote "Happy what's playing." and the model didn't check
        self.assertEqual(self.forced("Happy what's playing."), ("music_control", {"action": "now_playing"}))
        self.assertEqual(self.forced("Happy, skip"), ("music_control", {"action": "next"}))
        self.assertEqual(self.forced("Hey happy, play Karma Police"),
                         ("play_music", {"query": "Karma Police", "kind": "track"}))
        self.assertEqual(self.forced("play Happy"), ("play_music", {"query": "Happy", "kind": "track"}))
        self.assertIsNone(self.forced("happy birthday"))

    def test_no_dj_no_music_forcing(self):
        tools.set_dj(None)
        self.assertIsNone(self.forced("skip"))
        self.assertIsNone(self.forced("play Karma Police"))

    def test_weather_still_forced_with_dj(self):
        self.assertEqual(self.forced("what's the weather")[0], "get_weather")


class WeatherCardTests(unittest.TestCase):
    def result(self, **current):
        cur = {"temp_c": 21.4, "condition": "clear sky", "code": 0, "is_day": True, **current}
        return json.dumps({"city": "Sibiu", "current": cur})

    def test_card_for_right_now(self):
        self.assertEqual(tools.weather_card(self.result()), {
            "widget": "weather",
            "city": "Sibiu",
            "temp_c": 21.4,
            "low_c": None,
            "when": None,
            "condition": "clear sky",
            "icon": "clear",
        })

    def test_card_for_a_forecast_day(self):
        result = json.dumps({"city": "Sibiu", "day": 2, "forecast": {
            "weekday": "Saturday", "high_c": 5.0, "low_c": -0.4,
            "condition": "light rain", "code": 61}})
        card = tools.weather_card(result)
        self.assertEqual((card["temp_c"], card["low_c"], card["when"]), (5.0, -0.4, "Sat"))
        self.assertEqual(card["icon"], "rain")  # forecasts use the daytime icon

    def test_night_and_unknown_codes(self):
        self.assertEqual(tools.weather_card(self.result(is_day=False))["icon"], "clear_night")
        self.assertEqual(tools.weather_card(self.result(code=999))["icon"], "cloudy")

    def test_errors_and_garbage_give_no_card(self):
        self.assertIsNone(tools.weather_card(json.dumps({"error": "timeout"})))
        self.assertIsNone(tools.weather_card("not json"))
        self.assertIsNone(tools.weather_card(json.dumps({"current": {"temp_c": None}})))


class RunToolTests(unittest.TestCase):
    def setUp(self):
        self._orig = dict(tools.TOOL_MAP)
        tools.TOOL_MAP["echo"] = lambda **kw: json.dumps(kw)
        tools.TOOL_MAP["boom"] = lambda: 1 / 0

    def tearDown(self):
        tools.TOOL_MAP.clear()
        tools.TOOL_MAP.update(self._orig)

    def error(self, name, args):
        return json.loads(tools.run_tool(name, args))["error"]

    def test_passes_arguments(self):
        self.assertEqual(json.loads(tools.run_tool("echo", '{"a": 1}')), {"a": 1})

    def test_empty_arguments(self):
        self.assertEqual(json.loads(tools.run_tool("echo", "  ")), {})

    def test_unknown_tool(self):
        self.assertIn("Unknown tool", self.error("nope", "{}"))

    def test_bad_json(self):
        self.assertIn("Invalid JSON", self.error("echo", "{not json"))

    def test_non_object_arguments(self):
        self.assertIn("JSON object", self.error("echo", "[1, 2]"))

    def test_tool_exception(self):
        self.assertIn("ZeroDivisionError", self.error("boom", "{}"))

    def test_unexpected_argument(self):
        self.assertIn("TypeError", self.error("boom", '{"x": 1}'))


class MainShutdownTests(unittest.TestCase):
    def test_music_is_restored_first_on_shutdown(self):
        # bin/appy SIGTERMs Appy 5 s after Ctrl+C; the log upload to the Mac can take
        # longer, so the music must come back up before anything slow
        from pathlib import Path

        src = (Path(__file__).resolve().parent.parent / "main.py").read_text()
        final = src[src.rindex("    finally:\n"):]
        first = final.splitlines()[1].strip()
        self.assertTrue(first.startswith("ducker.close()"), first)
        # then the quick ones (the activity watcher's KWin script, a few ms) and the player,
        # all before the log upload
        self.assertLess(final.index("background.stop()"), final.index("log.end("))
        self.assertLess(final.index("background.stop()"), final.index("presence.stop()"))

    def test_sigterm_runs_the_shutdown(self):
        # bin/appy's SIGTERM would otherwise skip `finally` and leave spotifyd running
        from pathlib import Path

        src = (Path(__file__).resolve().parent.parent / "main.py").read_text()
        self.assertIn("signal.signal(signal.SIGTERM", src)

    def test_appys_player_is_found_by_its_pid(self):
        from pathlib import Path

        src = (Path(__file__).resolve().parent.parent / "main.py").read_text()
        self.assertIn("SpotifydPlayer(pid=background.pid)", src)
        self.assertIn("own_player=appy_player", src)

    def test_volume_steps_use_the_ducker_level(self):
        from pathlib import Path

        src = (Path(__file__).resolve().parent.parent / "main.py").read_text()
        self.assertIn("dj.set_volume_hook(ducker.on_volume_change, ducker.saved_volume)", src)
        # the fades stay on this computer: on the player's own volume each step is a request to Spotify
        self.assertIn("streams={appy_player: SoundStream(background.pid)}", src)


class DJToolTests(unittest.TestCase):
    def tearDown(self):
        tools.set_dj(None)

    def test_dj_tools_without_dj_return_error(self):
        tools.set_dj(None)
        for name in ("play_music", "music_control"):
            with self.subTest(name=name):
                self.assertEqual(json.loads(tools.run_tool(name, "{}")),
                                 {"error": "Music isn't set up."})

    def test_dj_tools_route_to_the_dj(self):
        calls = []

        class FakeDJ:
            def play_music(self, query="", kind="track", queue=False):
                calls.append(("play", query, kind, queue))
                return "{}"

            def music_control(self, action="", value=None):
                calls.append(("control", action, value))
                return "{}"

        tools.set_dj(FakeDJ())
        tools.run_tool("play_music", json.dumps({"query": "gym", "kind": "playlist"}))
        tools.run_tool("music_control", json.dumps({"action": "set_volume", "value": 40}))
        self.assertEqual(calls, [("play", "gym", "playlist", False), ("control", "set_volume", 40)])

    def test_music_schemas_are_registered(self):
        names = [s["function"]["name"] for s in tools.TOOL_SCHEMAS]
        self.assertIn("play_music", names)
        self.assertIn("music_control", names)
        play = next(s for s in tools.TOOL_SCHEMAS if s["function"]["name"] == "play_music")
        self.assertEqual(play["function"]["parameters"]["properties"]["kind"]["enum"],
                         ["track", "artist", "album", "playlist", "liked", "vibe", "same_album"])
        control = next(s for s in tools.TOOL_SCHEMAS if s["function"]["name"] == "music_control")
        self.assertEqual(control["function"]["parameters"]["properties"]["action"]["enum"],
                         ["pause", "resume", "next", "previous", "volume_up", "volume_down",
                          "set_volume", "shuffle_on", "shuffle_off", "now_playing",
                          "repeat_song", "repeat_all", "repeat_off", "restart"])

    def test_music_control_results_go_stale(self):
        self.assertIn("music_control", tools.STALE_TOOLS)

    def test_music_playlist_routes_to_the_dj(self):
        calls = []

        class FakeDJ:
            def music_playlist(self, action="", name="", vibe="", size=25, confirm=False):
                calls.append((action, name, vibe, size, confirm))
                return "{}"

        tools.set_dj(FakeDJ())
        tools.run_tool("music_playlist", json.dumps({"action": "remove", "name": "gym", "confirm": True}))
        tools.run_tool("music_playlist", json.dumps({"action": "create", "vibe": "heavy", "size": 10}))
        self.assertEqual(calls, [("remove", "gym", "", 25, True), ("create", "", "heavy", 10, False)])
        tools.set_dj(None)
        self.assertEqual(json.loads(tools.run_tool("music_playlist", "{}")), {"error": "Music isn't set up."})

    def test_music_playlist_schema(self):
        schema = next(s for s in tools.TOOL_SCHEMAS if s["function"]["name"] == "music_playlist")
        props = schema["function"]["parameters"]["properties"]
        self.assertEqual(props["action"]["enum"], ["create", "save_session", "add", "remove"])
        self.assertEqual(set(props), {"action", "name", "vibe", "size", "confirm"})
        self.assertEqual(schema["function"]["parameters"]["required"], ["action"])
        text = schema["function"]["description"]
        self.assertIn("confirm: true only after Tudor says yes", text)
        self.assertIn("offer to play it", text)
        # its confirm question has to stay in the history for the yes to make sense
        self.assertNotIn("music_playlist", tools.STALE_TOOLS)


class ModeTests(unittest.TestCase):
    def setUp(self):
        tools.reset_mode()

    def tearDown(self):
        tools.reset_mode()

    def test_starts_in_banter(self):
        self.assertEqual(tools.current_mode(), "banter")

    def test_set_mode_persists(self):
        json.loads(tools.run_tool("set_mode", '{"mode": "focus"}'))
        self.assertEqual(tools.current_mode(), "focus")
        self.assertEqual(tools.turn_stamp("10:32 PM"), "[10:32 PM \u00b7 FOCUS]")

    def test_case_insensitive(self):
        self.assertEqual(json.loads(tools.set_mode("FOCUS"))["mode"], "focus")

    def test_unknown_mode_is_an_error_and_keeps_mode(self):
        tools.set_mode("focus")
        self.assertIn("Unknown mode", json.loads(tools.set_mode("normal"))["error"])
        self.assertEqual(tools.current_mode(), "focus")

    def test_missing_mode_is_an_error(self):
        self.assertIn("error", json.loads(tools.run_tool("set_mode", "{}")))

    def test_already_in_mode(self):
        self.assertIn("Already", json.loads(tools.set_mode("banter"))["note"])

    def test_schema_registered_and_not_stale(self):
        names = [s["function"]["name"] for s in tools.TOOL_SCHEMAS]
        self.assertIn("set_mode", names)
        self.assertNotIn("set_mode", tools.STALE_TOOLS)

    def test_pinned_expression(self):
        self.assertIsNone(tools.pinned_expression())
        tools.set_mode("focus")
        self.assertEqual(tools.pinned_expression(), "focused")

    def test_banter_stamp(self):
        self.assertEqual(tools.turn_stamp("09:00 AM"), "[09:00 AM \u00b7 BANTER]")

    def test_stamp_carries_the_day(self):
        self.assertEqual(tools.turn_stamp("10:32 PM", "Thu 3 Dec 2026"),
                         "[10:32 PM \u00b7 Thu 3 Dec 2026 \u00b7 BANTER]")
        tools.set_mode("focus")
        self.assertEqual(tools.turn_stamp("10:32 PM", "Thu 3 Dec 2026"),
                         "[10:32 PM \u00b7 Thu 3 Dec 2026 \u00b7 FOCUS]")

    def test_turn_text_is_the_message_that_started_the_turn(self):
        tools.new_turn()  # whatever a test before this one said
        self.assertEqual(tools.turn_text(), "")
        tools.new_turn("remind me x")
        self.assertEqual(tools.turn_text(), "remind me x")
        tools.new_turn()
        self.assertEqual(tools.turn_text(), "")


class DislikeForcedCallTests(unittest.TestCase):
    def tearDown(self):
        tools.set_dj(None)

    def forced(self, text):
        call = tools.forced_call(text, frozenset())
        return (call.name, call.fallback_args) if call else None

    def test_dislike_phrases(self):
        tools.set_dj(StateDJ("playing"))
        song, artist = ("music_dislike", {"target": "song"}), ("music_dislike", {"target": "artist"})
        cases = {
            "I don't like this song": song, "I don't like this track.": song,
            "I do not like this song": song, "I hate this song": song,
            "never play this again": song, "Appy, I don't like this song please": song,
            "I don't like this artist": artist, "I don't like this band": artist,
            "I don't like this guy": artist, "I don't like this singer": artist,
            "I hate this band": artist,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.forced(text), expected)
        for text in ("I don't like this weather", "I don't like this", "I hate this song so much, play more"):
            with self.subTest(text=text):
                self.assertNotEqual((self.forced(text) or ("",))[0], "music_dislike")
        for state in ("paused", "closed"):
            tools.set_dj(StateDJ(state))
            for text in cases:
                with self.subTest(state=state, text=text):
                    self.assertIsNone(self.forced(text))

    def test_schema_and_map(self):
        names = {s["function"]["name"] for s in tools.TOOL_SCHEMAS}
        self.assertIn("music_dislike", names)
        self.assertIn("music_dislike", tools.TOOL_MAP)


class RunTurnsTests(unittest.TestCase):
    """main.run_turns: one failing turn isn't the end of him."""

    def run_them(self, *turns, recover=lambda: None):
        import main
        left = list(turns)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            main.run_turns(lambda: left.pop(0)(), recover)
        return left, out.getvalue()

    def test_he_carries_on_after_an_error(self):
        recovered = []
        left, out = self.run_them(lambda: None, lambda: 1 / 0, lambda: None, lambda: "quit", lambda: self.fail(),
                                  recover=lambda: recovered.append(1))
        self.assertEqual((len(left), recovered), (1, [1]))
        self.assertIn("ZeroDivisionError", out)
        self.assertIn("test_misc.py", out)  # the traceback: where it was

    def test_so_does_he_when_putting_it_right_fails(self):
        left, out = self.run_them(lambda: 1 / 0, lambda: "quit", recover=lambda: [][1])
        self.assertIn("IndexError", out)
        self.assertEqual(left, [])

    def test_quitting_and_ctrl_c_end_him(self):
        def ctrl_c():
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_them(ctrl_c, lambda: self.fail())

    def test_every_step_is_tried(self):
        import main
        done = []
        with contextlib.redirect_stderr(io.StringIO()):
            main.each(lambda: done.append(1), lambda: 1 / 0, lambda: done.append(2))
        self.assertEqual(done, [1, 2])

    def test_what_a_failed_turn_leaves_is_put_right(self):
        import inspect

        import main
        src = inspect.getsource(main.main)
        self.assertIn("run_turns(one_turn, recover)", src)
        recover = src[src.index("def recover():"):src.index("def one_turn():")]
        for step in ("speaker.wait", "ear.resume(", "robots.turn_done", "over_him.release_user",
                     "over_him.turn_over", 'status.set_phase("idle")', "not_said("):
            self.assertIn(step, recover)
        turn = src[src.index("def one_turn():"):src.index("run_turns(one_turn, recover)")]
        # told once: an alarm that was said, and then something failed, isn't due again
        self.assertLess(turn.index('in_turn["owes"] = None'), turn.index("alarms.result(said and"))


if __name__ == "__main__":
    unittest.main()
