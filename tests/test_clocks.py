"""The laptop sleeps: time.monotonic stops meanwhile, so what counts the hours reads clocks.py."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import tools
from claude_news import ClaudeNews
from claude_sessions import Sessions
from presence.places import Places
from presence.remarks import MUSIC_NEWS_S, Remarks, Timings
from presence.turns import TimeLimit, hello_with_news

DOOR, DESK, IN_DOOR = (0.8, 0.0, 1.0, 1.0), (0.3, 0.2, 0.6, 1.0), (0.82, 0.1, 0.98, 1.0)
NIGHT = 9 * 3600.0


class Asleep(unittest.TestCase):
    def setUp(self):
        self.awake, self.slept = 1000.0, 0.0  # since the laptop started
        for name, now in (("monotonic", lambda: self.awake),
                          ("clock_gettime", lambda which: self.awake + self.slept)):
            patch = mock.patch.object(time, name, now)
            patch.start()
            self.addCleanup(patch.stop)


class AsleepTests(Asleep):
    def test_the_hello_knows_how_long_he_was_gone(self):
        arrived = []
        with tempfile.TemporaryDirectory() as tmp:
            p = Places(DOOR, on_arrive=lambda away, first, place: arrived.append(away), on_leave=lambda: None,
                       state_file=Path(tmp) / "s.json", log=lambda line: None)
            p.observe("laptop", DESK)
            for box in [IN_DOOR] * 3 + [None] * 40:
                self.awake += 0.5
                p.observe("laptop", box)
                p.tick()
            self.assertEqual(p.place(), "out")
            self.slept += NIGHT
            self.awake += 30
            p.observe("laptop", DESK)
        self.assertGreater(arrived[-1], NIGHT)

    def test_last_nights_hello_does_not_use_up_this_mornings(self):
        limit = TimeLimit({})
        self.assertIsNotNone(hello_with_news(60, "desk", "banter", 22, None, limit))
        self.slept += NIGHT
        self.awake += 60
        self.assertIsNotNone(hello_with_news(60, "desk", "banter", 8, None, limit))

    def test_a_session_that_waited_all_night_did_not_start_ten_minutes_ago(self):
        queued = []
        sessions = Sessions(pid_alive=lambda pid: True)
        news = ClaudeNews(lambda source, text: queued.append(text), lambda: "banter", lambda: True, sessions)
        sessions.on_change = news.changed
        sessions.event({"hook_event_name": "Notification", "session_id": "s1", "cwd": "/tmp/appy",
                        "notification_type": "permission_prompt"})

        def run(seconds):
            for _ in range(int(seconds * 2)):
                self.awake += 0.5
                news.tick()
        run(10)
        news.result(True)
        self.slept += NIGHT
        run(20)
        self.assertEqual(len(queued), 2)
        self.assertIn("still waiting", queued[1])
        self.assertIn("9 h ago", queued[1])

    def test_last_nights_weather_is_not_this_mornings(self):
        with mock.patch.dict(tools._weather_cache), \
                mock.patch.object(tools._http, "get") as get:
            get.return_value.json.side_effect = [{"n": 1}, {"n": 2}]
            tools._fetch_weather()
            self.awake += 60
            self.assertEqual(tools._weather_data(), {"n": 1})
            self.slept += NIGHT
            self.assertEqual(tools._weather_data(), {"n": 2})


class RemarksAsleepTests(Asleep):
    def setUp(self):
        super().setUp()
        self.due = []
        self.r = Remarks(self.on_due, lambda: "banter", Timings(), log=lambda line: None,
                         clock=lambda: self.awake)

    def on_due(self, kind, place, minutes, *more):
        self.due.append((kind, minutes))
        self.r.result(True)

    def stay(self, seconds):
        for _ in range(int(seconds)):
            self.awake += 1
            self.r.tick("desk")

    def test_a_night_is_a_break(self):
        self.stay(3000)
        self.slept += NIGHT
        self.stay(1200)  # 70 minutes in the room, by the clock that stops
        self.assertNotIn("break", [kind for kind, _ in self.due])
        self.stay(2500)
        self.assertIn(("break", 60), self.due)

    def test_a_nap_is_not(self):
        self.stay(3000)
        self.slept += 20
        self.stay(700)
        self.assertIn("break", [kind for kind, _ in self.due])

    def test_music_that_stopped_last_night_is_no_news(self):
        self.stay(5)
        self.r.music(True)
        self.r.music(False)
        self.slept += max(NIGHT, MUSIC_NEWS_S)
        self.stay(1)
        self.assertIsNone(self.r._music_stopped_at)


if __name__ == "__main__":
    unittest.main()
