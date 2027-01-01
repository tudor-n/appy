"""A remark about the song playing gives the model the song (tools.song_note). Fakes only:
no real player, Spotify or model."""
import json
import unittest
from pathlib import Path

import tools
from agent import Agent
from compaction import SUMMARY_PREFIX
from dj import DJ
from riff import ActivePlayer
from tests.fakes import FakeClient, FakeSpeaker, FakeUi, capture_stdout, completion, text_chunk
from tests.test_dj import FakeRiff, NowSpotify
from tools import ForcedCall

OLD = {"title": "Old Harbour", "artist": "The Lanterns", "album": "Quay"}
NOW = {"title": "Paper Comets", "artist": "Mira Vale", "album": "Orbit"}
WEB = {**NOW, "device": "Appy", "is_playing": True}

ABOUT_IT = (
    "that's my jam", "Thats my jam!", "ohh this is my jam", "Appy, that\u2019s my jam.",
    "this is a banger", "that's such a banger", "it's an absolute tune", "this slaps", "man this one slaps",
    "this goes so hard", "I love this song", "this song is so good", "what a tune", "what a great track",
    "love this track", "great song", "nice tune, appy", "who sings this?", "who's this by",
    "turn it up, that's my jam", "I haven't heard that song in years", "this band is great",
    "that solo though", "remember that i love this song", "have you heard this song before?",
)
NOT_ABOUT_IT = (
    "good morning", "what's the weather tomorrow", "that's my cup", "that's great", "I love this", "this is hard",
    "this is a banger of an idea", "there's a filament jam", "that's a jam in the extruder",
    "this track on the pcb is too thin", "that track is 2 mm wide", "love this track width", "keep track of this",
    "play that song by Adele", "what was that song called from the film", "that song you played yesterday",
    "I wrote a song", "do you like music?", "this goes on the shelf", "who made this", "a rubber band broke",
    "print this one", "he slaps the table", "what a day", "good tracking on the camera",
)

# Which song is on, asked in his whole message: the look-up is forced (live 31 Dec: the first got
# neither a call nor the hint, and he named the song from minutes before)
ASKED = (
    "what's this song called?", "whats this song called", "What is this song called?", "appy, what's this song called?",
    "wait, what's this song called?", "what was this song called again?", "what's that song called?",
    "what's the song called", "what's the name of this song?", "name of this song?", "song name?", "what's the song name?",
    "what's the title of this track?", "what song is this, appy?", "which song is this?", "what song is it?",
    "what song is that?", "what song is on right now?", "which song is playing?", "what track is this?",
    "what music is this?", "what's the current song?", "current song?", "what's the song that's playing?",
    "do you know what song this is?", "can you tell me what this song is called?", "tell me what's playing",
    "any idea what song this is?", "what's currently playing?", "what's playing on spotify?", "what are you playing?",
    "what am I listening to?", "no, the one playing right now", "I mean the song that's playing",
    "what was the previous song called?", "what was the song before this one?",
)
# Asked in words that could be about something else, or answered in short: the hint
POINTED = (
    "the current one", "no, the current one", "I mean the current one", "this one", "the one that's on",
    "what about now?", "and this one?", "what's it called?", "what's this one called?", "cool song, what's it called?",
    "who's this song by?", "who's the artist?", "who is singing this?", "what band is this?",
    "what album is this from?", "what song did you put on?", "is this the same song?", "is this still Old Harbour?",
    "I like it a lot, by the way, what song is this?",
)
NOT_ASKED = (
    "what's playing at the cinema?", "what are you playing at?", "name of the song from Frozen?", "what's on today?",
    "what's that song called from the film?", "what's the name of this project?", "what's the title of the book?",
    "what's the current draw?", "the current project", "the one that's on the bench", "now", "now turn on the lamp",
    "what's it called when a bearing seizes?", "who's playing tonight?", "what's this one for?", "what now?",
)


class SongNoteCase(unittest.TestCase):
    def setUp(self):
        capture_stdout(self)
        self.addCleanup(tools.set_dj, None)
        self.own = FakeRiff(now=NOW)
        self.riff = FakeRiff(now=OLD, status="Paused")
        self.spotify = NowSpotify(now=WEB)
        tools.set_dj(DJ(ActivePlayer([self.own, self.riff]), self.spotify, sleep=lambda s: None,
                        own_player=self.own))


class SongNoteTests(SongNoteCase):
    def test_a_remark_gets_the_song_playing(self):
        for text in ABOUT_IT:
            with self.subTest(text):
                note = tools.song_note(text)
                self.assertIn("Paper Comets by Mira Vale", note)
                self.assertNotIn("Lanterns", note)

    def test_other_turns_get_nothing_and_the_player_isnt_asked(self):
        for text in NOT_ABOUT_IT:
            with self.subTest(text):
                self.assertEqual(tools.song_note(text), "")
        self.assertEqual(self.spotify.calls, [])

    def test_it_only_looks(self):
        before = (list(self.own.calls), list(self.riff.calls))
        for text in ABOUT_IT:
            tools.song_note(text)
        self.assertEqual((self.own.calls, self.riff.calls), before)
        self.assertEqual({name for name, *_ in self.spotify.calls}, {"currently_playing"})

    def test_a_remark_forces_no_music_tool(self):
        for text in ABOUT_IT:
            with self.subTest(text):
                call = tools.forced_call(text, frozenset())
                self.assertNotIn(call and call.name, tools.MUSIC_CALLS)

    def test_a_forced_music_tool_names_the_song_itself(self):
        self.assertEqual(tools.song_note("I don't like this song", ForcedCall("music_dislike", {})), "")
        self.assertIn("Paper Comets", tools.song_note("remember that i love this song",
                                                      ForcedCall("memory_remember", None)))

    def test_spotify_down_uses_the_players_own(self):
        self.spotify.now = OSError("down")
        self.assertIn("Paper Comets by Mira Vale", tools.song_note("that's my jam"))

    def test_nothing_playing_is_nothing(self):
        self.own.now, self.spotify.now = None, None
        self.assertEqual(tools.song_note("that's my jam"), "")
        tools.set_dj(None)
        self.assertEqual(tools.song_note("that's my jam"), "")

    def test_asking_which_song_is_on_looks_it_up(self):
        for text in ASKED:
            with self.subTest(text):
                self.assertEqual(tools.forced_call(text, frozenset({"play_music"}), last_reply="Playing Old Harbour."),
                                 ForcedCall("music_control", {"action": "now_playing"}))

    def test_a_short_answer_or_a_looser_question_gets_the_song(self):
        for text in POINTED:
            with self.subTest(text):
                force = tools.forced_call(text, frozenset({"play_music"}), last_reply="It's Old Harbour by The Lanterns.")
                self.assertIsNone(force)
                self.assertIn("Paper Comets by Mira Vale", tools.song_note(text, force))

    def test_a_question_about_something_else_isnt_about_the_song(self):
        for text in NOT_ASKED:
            with self.subTest(text):
                force = tools.forced_call(text, frozenset({"play_music"}))
                self.assertNotIn(force and force.name, tools.MUSIC_CALLS)
                self.assertEqual(tools.song_note(text, force), "")

    def test_asked_with_nothing_on_it_says_so(self):
        self.own.now, self.spotify.now = None, None
        self.assertIn("nothing is", tools.song_note("the current one"))
        tools.set_dj(DJ(FakeRiff(now=NOW, status="Paused"), None, sleep=lambda s: None))
        self.assertIn("paused, looked up for you (Tudor didn't say it): Paper Comets", tools.song_note("the current one"))

    def test_paused_is_nothing(self):
        tools.set_dj(DJ(FakeRiff(now=NOW, status="Paused"), None, sleep=lambda s: None))
        self.assertEqual(tools.song_note("that's my jam"), "")


class AfterCompactionTests(SongNoteCase):
    """The fault: the last song in the conversation is an old one, the auto-DJ moved on by
    itself, and the turn that started the old one is folded into the summary."""

    def talk(self):
        self.client = FakeClient([completion("STATE: chatting while music plays"),
                                  [text_chunk("[happy] Good pick.")], [text_chunk("[neutral] Sure.")]])
        agent = Agent(self.client, "m", 0.7, "You are Appy.", FakeSpeaker(), FakeUi(), _Status())
        call = {"id": "c1", "type": "function", "function": {
            "name": "play_music", "arguments": json.dumps({"query": "Old Harbour"})}}
        agent.messages += [
            {"role": "user", "content": "play Old Harbour"},
            {"role": "assistant", "content": "", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"playing": "Old Harbour by The Lanterns"})},
            {"role": "assistant", "content": "Playing it."},
            {"role": "user", "content": "how tall is a giraffe"},
            {"role": "assistant", "content": "About five metres."},
        ]
        agent.maybe_compact(force=True)
        return agent

    def test_the_model_gets_the_song_playing(self):
        agent = self.talk()
        self.assertTrue(agent.messages[1]["content"].startswith(SUMMARY_PREFIX))
        self.assertNotIn("Paper Comets", json.dumps(agent.messages))  # nothing told it
        text = "that's my jam"
        agent.run_turn(text, hint=tools.song_note(text))
        sent = self.client.calls[-1]["messages"][-1]["content"]
        self.assertIn("Paper Comets by Mira Vale", sent)
        # for this reply only: it's no fact later on, and never something Tudor said
        self.assertNotIn("Paper Comets", json.dumps(agent.messages))

    def test_another_turn_is_sent_as_it_was(self):
        agent = self.talk()
        text = "how tall is a horse"
        agent.run_turn(text, hint=tools.song_note(text))
        self.assertEqual(self.client.calls[-1]["messages"][-1]["content"], text)


class MainWiringTests(unittest.TestCase):
    def test_his_turns_carry_it_and_the_routing_stays(self):
        src = (Path(__file__).parent.parent / "main.py").read_text(encoding="utf-8")
        turn = src[src.index("force = tools.forced_call("):]
        turn = turn[:turn.index("speaker.wait()")]
        self.assertIn("tools.song_note(user_input, force)", turn)
        self.assertIn("force=force", turn)


class _Status:
    def __getattr__(self, name):
        return lambda *a, **k: None


if __name__ == "__main__":
    unittest.main()
