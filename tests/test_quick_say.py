"""quick_say.py: short confirmations and tools' questions said in code, and no hidden failures."""
import json
import random
import unittest

import quick_say
from tests.fakes import text_chunk, tool_chunk
from tests.test_agent import make_agent, run_quietly


def said(name, args, result, text, mode="focus"):
    return quick_say.line(name, json.dumps(args), json.dumps(result), text, mode, random.Random(1))


LAMP = {"outlets": {"lamp": True, "usb": False}}


class LineTests(unittest.TestCase):
    def test_short_commands_are_confirmed(self):
        for name, args, result, text, word in (
                ("power_strip_switch", {"outlet": "lamp", "on": True}, LAMP, "LAMP ON", "lamp is on"),
                ("power_strip_switch", {"outlet": "usb", "on": False}, LAMP, "yeah turn em off", "ports are off"),
                ("led_strip_set", {"on": True}, {"on": True}, "leds on", "on"),
                ("music_control", {"action": "pause"}, {"ok": True, "state": "paused"}, "pause", "."),
                ("music_control", {"action": "next"}, {"ok": True, "title": "Hero - Live"}, "skip", "Hero"),
                ("set_mode", {"mode": "focus"}, {"mode": "focus"}, "focus mode", "Understood"),
                ("apps", {"action": "open", "name": "x"}, {"opening": "BambuStudio"}, "open it", "Bambu Studio")):
            self.assertIn(word, said(name, args, result, text) or "", text)

    def test_it_says_the_state_that_came_back_not_the_one_asked_for(self):
        self.assertEqual(said("power_strip_switch", {"outlet": "lamp", "on": False}, LAMP, "lamp off"), "The lamp is on.")

    def test_the_model_keeps_the_rest(self):
        lamp = ("power_strip_switch", {"outlet": "lamp", "on": True})
        self.assertIsNone(said(*lamp, LAMP, "relax and turn the lamp on"))  # two asks
        self.assertIsNone(said(*lamp, LAMP, "it's getting pretty dark in here so lamp on"))  # long
        self.assertIsNone(said(*lamp, {"error": "no answer"}, "lamp on"))
        self.assertIsNone(said(*lamp, LAMP, ""))  # a turn he didn't start
        self.assertIsNone(said("led_strip_set", {"color": "red"}, {"on": True}, "leds red"))
        self.assertIsNone(said("set_mode", {"mode": "banter"}, {"mode": "banter"}, "back to banter"))
        self.assertIsNone(quick_say.line("apps", "{", "nope", "open it", "focus"))

    def test_a_tools_question_is_always_said(self):
        self.assertEqual(said("desk", {}, {"say": "Did you mean X?"}, "a long one, and more, " * 5), "Did you mean X?")


class HidesFailureTests(unittest.TestCase):
    def test_which_replies_hide_it(self):
        for reply in ("It's already on the smartboard, sir.", "Done.", "Sent it over.", "I've added that."):
            self.assertTrue(quick_say.hides_failure(reply), reply)
        for reply in ("Lamp's off.", "LEDs are on.", "The lights are off now, sir.", "I turned it off.", "I added it.",
                      "I just sent it.", "Reminder set for five.", "Your reminder is set.", "Turning it off now."):
            self.assertTrue(quick_say.hides_failure(reply), reply)
        for reply in ("I turned to the strip and got silence, nothing.",
                      "Setting that up needs the printer.", "The printer's asleep.", "Your desk is unreachable."):
            self.assertFalse(quick_say.hides_failure(reply), reply)
        for reply in ("I couldn't send it.", "That didn't work, sir.", "Which board did you mean?",
                      "It's not on the smartboard yet.", "The strip isn't answering."):
            self.assertFalse(quick_say.hides_failure(reply), reply)

    def test_a_song_by_its_name_is_a_claim_too(self):
        # live, 1 Jan: another song was on, and the call had said so
        why = ['{"error": "Spotify hasn\'t confirmed Call My Name by Prince started: my player showed another song instead."}']
        for reply in ("Call My Name is playing. A classic choice to get things moving.", "Call My Name's playing, sir.",
                      "Now playing Call My Name.", "Call My Name is now playing."):
            self.assertTrue(quick_say.hides_failure(reply, why), reply)
        for reply in ("Another song is still playing, sir.", "Call My Name isn't playing.", "Spotify is playing up, sir.",
                      "Spotify is playing tricks on me."):
            self.assertFalse(quick_say.hides_failure(reply, why), reply)

    def test_the_reason_it_failed_is_no_claim(self):
        why = ['{"error": "the printer is off or unreachable"}']
        self.assertFalse(quick_say.hides_failure("The printer's off, sir.", why))
        self.assertTrue(quick_say.hides_failure("Done, sir.", why))


class AgentTests(unittest.TestCase):
    def test_the_line_ends_the_turn_with_one_request(self):
        agent, client, speaker, _ = make_agent([[tool_chunk(0, "c1", "x", "{}")]], quick_say=lambda *a: "Lamp's on.")
        run_quietly(agent, "lamp on")
        self.assertEqual(agent.last_reply(), "Lamp's on.")
        self.assertEqual([m["role"] for m in agent.messages[-4:]], ["user", "assistant", "tool", "assistant"])
        self.assertIn("Lamp's on.", " ".join(speaker.spoken))

    def test_none_or_an_error_leaves_it_to_the_model(self):
        def boom(*_):
            raise RuntimeError("x")
        for quick in (lambda *a: None, boom):
            agent, *_ = make_agent([[tool_chunk(0, "c1", "x", "{}")], [text_chunk("On it is.")]], quick_say=quick)
            run_quietly(agent, "lamp on")
            self.assertEqual(agent.last_reply(), "On it is.")

    def failed(self, reply):
        agent, _, speaker, _ = make_agent([[tool_chunk(0, "c1", "x", "{}")], [text_chunk(reply)]],
                                          run_tool=lambda n, a: '{"error":"nothing was sent"}')
        run_quietly(agent, "send it over")
        return agent.last_reply(), " ".join(speaker.spoken)

    def test_a_failed_call_is_never_said_to_have_worked(self):
        self.assertEqual(self.failed("[happy] It's already on the smartboard, sir."), (quick_say.FAILED,) * 2)

    def test_an_honest_reply_is_said_once(self):
        self.assertEqual(self.failed("I couldn't send it."), ("I couldn't send it.",) * 2)

    def after_a_failure(self, second, *, results, tool="x"):
        schema = [{"type": "function", "function": {"name": tool, "parameters": {
            "type": "object", "properties": {"query": {"type": "string"}}}}}]
        answers, ran = iter(results), []

        def run(name, args):
            ran.append((name, args))
            return next(answers)
        agent, _, speaker, _ = make_agent([[tool_chunk(0, "c1", tool, "{}")], second, [text_chunk("It works now.")]],
                                          run_tool=run, tools=schema)
        run_quietly(agent, "play something")
        return ran, " ".join(speaker.spoken)

    def test_a_call_written_out_after_a_failure_is_made_not_read_aloud(self):
        ran, spoken = self.after_a_failure([text_chunk('play_music(query="chill")')], tool="play_music",
                                           results=('{"error":"x"}', '{"ok":true}'))
        self.assertEqual([n for n, _ in ran], ["play_music", "play_music"])
        self.assertNotIn("play_music", spoken)

    def test_what_he_says_before_trying_again_is_said(self):
        ran, spoken = self.after_a_failure([text_chunk("That didn't work. Trying again."), tool_chunk(0, "c2", "x", "{}")],
                                           results=('{"error":"x"}', '{"ok":true}'))
        self.assertEqual(len(ran), 2)
        self.assertIn("Trying again.", spoken)
        self.assertEqual(spoken.count("Trying again."), 1)

    def test_a_retry_that_works_is_left_alone(self):
        results = iter(('{"error":"x"}', '{"ok":true}'))
        agent, *_ = make_agent([[tool_chunk(0, "c1", "x", "{}")], [tool_chunk(0, "c2", "x", "{}")],
                                [text_chunk("Done.")]], run_tool=lambda n, a: next(results))
        run_quietly(agent, "send it")
        self.assertEqual(agent.last_reply(), "Done.")


class PromiseTests(unittest.TestCase):
    def reply(self, *pieces):
        agent, _, speaker, _ = make_agent([[text_chunk(p) for p in pieces]])
        run_quietly(agent, "hey")
        self.assertEqual(" ".join(speaker.spoken), agent.last_reply())  # said and kept are the same
        return agent.last_reply()

    def test_a_promise_to_watch_is_cut_off_the_end(self):
        self.assertEqual(self.reply("[happy] Task added. I'll keep an ", "eye on those bugs for you, sir."), "Task added.")
        self.assertEqual(self.reply("I'm fine. Just keeping an eye on the lab. What's up?"), "I'm fine. What's up?")

    def test_the_rest_stays(self):
        for line in ("I'll keep an eye on things. See you later.", "Sure. Should I keep an eye on the timer?",
                     "The eye mechanism works. Keep the eye on the left.",
                     "It's printing. Keep an eye on the first layer."):
            self.assertEqual(self.reply(line), line)
