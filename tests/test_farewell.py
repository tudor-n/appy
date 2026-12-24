"""farewell.py: which of Tudor's lines are a goodbye to Appy, and the board being told."""
import inspect
import unittest

import farewell
from farewell import is_farewell, tell_board
from tests.fakes import capture_stdout

YES = """
bye
Bye.
Bye!
bye bye
Bye-bye!
Byebye, Appy
bye now
ok bye
Okay, bye.
Alright, bye Appy!
Goodbye, Appy.
Goodbye.
Good bye, Appy
Good-bye!
Appy, goodbye.
Hey Appy, bye!
Bye, Happy.
Bye, boss
Good night
Good night, Appy.
Goodnight!
GOOD NIGHT APPY
Night, Appy.
Night night
Nighty night, Appy
Alright, good night, sir... Appy
Well, good night then.
Good night, sleep well.
Good night, Appy, see you tomorrow.
Good night to you too
Have a good night, Appy
Have a good one
Thanks, Appy. Good night!
Thank you, bye.
No, that's all, bye
see ya
See ya later!
See you
See you, Appy.
See you later
See you soon.
See you tomorrow
See you tomorrow morning, Appy
See you on Monday
I'll see you tomorrow.
I’ll see you tomorrow.
Catch you later
Talk to you tomorrow
Until tomorrow, Appy
cya
ttyl
Laters!
Bye, later
Take care, Appy
Farewell, Appy
Ciao!
I'm heading out
I'm heading out.
Okay Appy, I'm heading out for the night
im heading out
I am heading home
Heading out, bye!
I'm off
I'm off to bed
I'm off to bed, good night.
I’m off to bed.
Alright, I'm off to work
Off to bed!
I'm off now, Appy
I'm going to bed
I'm gonna go to bed
I think I'm going to bed
I'm going to sleep now
I'll go to bed
I'm going home
I'm leaving
I'm leaving now, bye
Gotta go!
I've got to go
I have to go, see you later
I gotta run, bye
I'm calling it a night
Let's call it a night
Bye, I'll be back later
""".strip().splitlines()

NO = """
I'm off tomorrow
I'm off on Friday
I'm off to a good start
I'm off to the printer
good night's sleep
I had a good night's sleep
Have a good night's sleep
I had a good night
It was a good night
bye bye old spool
Bye bye, soldering iron
Say goodbye to Dan
say goodbye
Say good night to Dummy
Good night, Dummy
Bye, Dan
Bye mom
Bye guys
Good night everyone
how do you say goodbye in French
How do you say good night?
Good night?
See you tomorrow?
What does goodbye mean?
remind me to say goodnight
Remind me to say goodbye to grandma tomorrow
play bye bye bye
Play Goodnight Moon
play Goodbye Yellow Brick Road
good night, and set an alarm for seven
Good night, turn off the lights
Good night. Is the print done?
Bye, and pause the music
Turn off the lamp, good night
I'm going to bed in an hour
I'm not going to bed
I'm going to bed late tonight
I'm going to sleep on it
I'm heading out at six
I'm heading out tomorrow
I'm leaving the printer on
I'm leaving it there
I'm leaving at five
I'm out of filament
I'm out
I'm going
I have to go to the dentist tomorrow
I have to go through the list
I'll be back
I'll be right back
See you later alligator is a song
See
You
later
Later, Appy
maybe later
night
Is it night
tomorrow
Take care of the lights
Take care of it
so long
good
Good evening
Good morning, Appy
Hello Appy
Hey
Thanks, Appy
That's all
Okay
Appy
go to sleep
by
buy a new spool
Don't say goodbye
He said bye
Can you catch you later
call it
...
""".strip("\n").splitlines() + ["", "   ", None, "bye " * 200]


class IsFarewellTests(unittest.TestCase):
    def test_yes(self):
        for text in YES:
            with self.subTest(text):
                self.assertTrue(is_farewell(text))

    def test_no(self):
        for text in NO:
            with self.subTest(text):
                self.assertFalse(is_farewell(text))


class Feed:
    def __init__(self, broken=False):
        self.sent, self.broken = [], broken

    def push(self, payload):
        if self.broken:
            raise RuntimeError("no feed")
        self.sent.append(payload)


class Hub:
    def __init__(self, feed):
        self.feed = feed


class TellBoardTests(unittest.TestCase):
    def test_the_message(self):
        feed = Feed()
        tell_board(Hub(feed), "left", clock=lambda: 1766400000.5)
        self.assertEqual(feed.sent, [{"type": "goodbye", "why": "left", "at": 1766400000.5}])

    def test_no_hub_no_message(self):
        tell_board(None, "said")          # APPY_LAB_HUB=0
        tell_board(Hub(None), "said")     # no feed

    def test_a_failure_is_only_printed(self):
        out = capture_stdout(self)
        tell_board(Hub(Feed(broken=True)), "said")
        self.assertIn("goodbye", out.getvalue())


class MainWiringTests(unittest.TestCase):
    """main() is one long loop: its order is checked in the source, as the other wiring tests do."""

    def setUp(self):
        import main
        self.src = inspect.getsource(main.main)

    def test_presences_bye_is_told_after_it_was_said(self):
        body = self.src[self.src.index('if source == "bye":'):self.src.index("            if source in SELF_STARTED:\n                queued_at")]
        self.assertEqual(body.count('farewell.tell_board(lab_hub, "left")'), 1)
        self.assertLess(body.index("self_started_is_stale("), body.index("tell_board"))
        self.assertLess(body.index("speaker.wait()"), body.index("tell_board"))
        self.assertLess(body.index("finally:"), body.index("tell_board"))

    def test_his_own_is_told_after_the_reply_and_before_the_compaction(self):
        body = self.src[self.src.index("agent.run_turn(\n                    user_input,"):]
        self.assertEqual(self.src.count('farewell.tell_board(lab_hub, "said")'), 1)
        said = body.index('farewell.tell_board(lab_hub, "said")')
        self.assertLess(body.index("speaker.wait()"), said)
        self.assertLess(body.index("finally:"), said)
        self.assertLess(said, body.index("agent.maybe_compact()"))
        check = body[body.index("over_him.turn_over()"):said]
        for needed in ("not dummys_ear", 'verdict == "ok"', "agent.last_turn_ok", "agent.last_reply()",
                       "farewell.is_farewell(user_input)", "his_next_waits("):
            self.assertIn(needed, check)

    def test_dummys_ear_is_known_before_it_becomes_voice(self):
        self.assertLess(self.src.index('dummys_ear = source == "dummy_ear"'),
                        self.src.index('source = "voice"  # from here on'))


if __name__ == "__main__":
    unittest.main()
