"""A turn that's cut off: what's still made and run, and what the history, the log and the overlay
keep of it. The agent, the speaker and TalkedOver are the real ones."""
import http.server
import json
import socket
import threading
import time
import unittest

from agent import CUT_REPLY, Agent
from model_stream import CutOff, until_cut
from status import StatusTracker
from talked_over import HIM, HUSH, TalkedOver
from tests.fakes import (FakeClient, FakeKokoro, FakeStream, FakeUi, RecordingLogger, make_speaker, text_chunk,
                         tool_chunk)
from tests.test_talked_over import quietly, until


def roles_alternate(messages) -> bool:
    """What Gemma's template asks: user and assistant in turn (tool results aside), ending on his."""
    talk = [m["role"] for m in messages[1:] if m["role"] != "tool" and not m.get("tool_calls")]
    return talk == (["user", "assistant"] * len(talk))[:len(talk)] and messages[-1]["role"] == "assistant"


class CutTurnTests(unittest.TestCase):
    def setUp(self):
        quietly(self)
        self.ui, self.log = FakeUi(), RecordingLogger()
        self.stream, self.queued = FakeStream(), []
        status = StatusTracker(lambda s: None)
        self.speaker = make_speaker(self.stream, FakeKokoro(), on_audio=status.set_audio)
        self.addCleanup(self.speaker.close)
        self.over = TalkedOver(self.speaker, lambda: False)
        self.client = FakeClient()
        self.ran = []
        self.agent = Agent(self.client, model="m", temperature=0, system_prompt="sys", speaker=self.speaker,
                           ui=self.ui, status=status, run_tool=self.run_tool, log=self.log)
        self.agent.cut = self.over.cut
        self.agent.on_no_call = self.claims = Claims()
        self.on_tool = None

    def run_tool(self, name, args):
        if self.on_tool:
            self.on_tool()
        self.ran.append(name)
        return json.dumps({"ok": name})

    def talk_over(self, verdict=HIM, line="Wait, what about tomorrow?"):
        self.over.over_him(1)
        self.over.heard(1, line, lambda: verdict,
                        lambda verdict: self.queued.append(line) if verdict != HUSH else None)

    def after(self, samples, **kwargs):
        self.stream.when(self.stream.total + samples, lambda: self.talk_over(**kwargs))

    def turn(self, *scripts, text="what's the weather", **kwargs):
        """One turn as main.py runs it; what cut_short said of it, or None."""
        self.client.scripts += scripts
        self.over.turn_started()
        self.agent.run_turn(text, **kwargs)
        self.speaker.wait()
        got = self.agent.cut_short(self.speaker.said(), self.over.hush) if self.over.cut.is_set() else None
        self.over.turn_over()
        self.assertTrue(roles_alternate(self.agent.messages) or len(self.agent.messages) == 1, self.agent.messages)
        return got

    def sent_next(self):
        """The message the next turn sends."""
        self.turn([text_chunk("Okay then.")], text="next line")
        return self.client.calls[-1]["messages"][-1]["content"]

    def bubbles(self):
        """The chat bubbles of his the overlay shows."""
        shown = []
        for event in self.ui.events:
            if event[0] == "response":
                shown.append(event[1])
            elif event[0] == "response_cut":
                del shown[len(shown) - event[2]:]
                shown += [event[1]] if event[1] else []
        return shown

    def logged(self):
        return [f["text"] for f in self.log.named("cut_off")]

    # ---------- what's kept ----------
    def test_only_what_was_heard_is_kept_everywhere(self):
        self.after(5500)  # 1000 samples a word
        heard = self.turn([text_chunk("[happy] It is sunny. It stays dry all day long. Tomorrow it rains.")])
        self.assertEqual(heard, "It is sunny. It stays dry")
        self.assertEqual(self.agent.messages[-1], {"role": "assistant", "content": heard})
        self.assertEqual(self.agent.last_reply(), heard)
        self.assertEqual(self.bubbles(), [heard])
        self.assertEqual(self.logged(), [heard])
        self.assertEqual(self.claims.forgotten, 1)
        note, line = self.sent_next().split("\n\n")
        self.assertEqual(line, "next line")
        self.assertIn('"It is sunny. It stays dry"', note)
        self.assertTrue(note.startswith("[") and note.endswith("]"))
        self.assertNotIn("[", heard)  # nothing in his own words he could learn to say

    def test_a_bubble_while_hes_paused_leaves_him_listening(self):
        self.agent.status._emit = lambda state: self.ui.events.append(("status", state))

        def words():
            yield text_chunk("It is sunny and dry. ")
            until(lambda: self.speaker._waiting)
            yield text_chunk("Yes.")
        self.client.responder = lambda kwargs: words()
        self.over.on_pause = self.agent.status.interrupted
        self.stream.when(1500, lambda: self.over.over_him(1))
        shown = []

        def then():
            until(lambda: self.bubbles())
            time.sleep(0.05)
            shown.extend(e for e in self.ui.events if e[0] in ("response", "status"))
            self.over.heard(1, "x", lambda: HUSH, lambda verdict: None)
        threading.Thread(target=then, daemon=True).start()
        self.turn()
        self.assertEqual([e[0] for e in shown[-2:]], ["response", "status"])
        self.assertEqual(shown[-1][1], "listening")

    def test_the_note_is_said_once(self):
        self.after(2500)
        self.turn([text_chunk("It is sunny and dry.")])
        self.sent_next()
        self.assertNotIn("talked over", self.sent_next().split("\n\n")[-1])
        self.assertEqual(str(self.agent.messages).count("talked over"), 1)

    def test_all_of_it_was_out_already(self):
        self.after(3000)
        self.assertIsNone(self.turn([text_chunk("It is sunny.")]))
        self.assertEqual(self.agent.messages[-1]["content"], "It is sunny.")
        self.assertEqual((self.bubbles(), self.logged(), self.claims.forgotten), (["It is sunny."], [], 0))
        self.assertEqual(self.sent_next(), "next line")

    def test_a_hush_is_told_too(self):
        self.after(2500, verdict=HUSH, line="Shut up.")
        self.turn([text_chunk("It is sunny and dry.")])
        self.assertIn('"Shut up."', self.sent_next())
        self.assertEqual(self.queued, [])

    def test_several_lines_and_line_breaks(self):
        self.after(4500)
        heard = self.turn([text_chunk("Two things.\n\nMilk and bread first. Then the bins.")])
        self.assertEqual(heard, "Two things.\n\nMilk and bread")

    # ---------- the model is still writing ----------
    def test_the_stream_is_dropped_at_once(self):
        going, closed = threading.Event(), []

        def words():
            try:
                yield text_chunk("It is sunny today. ")
                yield text_chunk("And it ")
                going.wait(5)  # the model takes its time
                yield text_chunk("stays dry. ")
            finally:
                closed.append(1)
        self.client.responder = lambda kwargs: words()
        self.after(1200)
        t0 = time.monotonic()
        self.assertEqual(self.turn(), "It is")
        self.assertLess(time.monotonic() - t0, 1)
        self.assertTrue(self.agent.last_turn_ok)
        self.assertEqual(self.claims.asked, [])  # half a reply claims nothing
        self.assertEqual(self.bubbles(), ["It is"])
        going.set()
        until(lambda: closed)

    def test_cut_off_before_he_said_anything(self):
        def words():
            self.talk_over()
            yield text_chunk("It is sunny.")
            time.sleep(0.2)
            yield text_chunk(" And dry.")
        self.agent.note_memory_change("likes tea")
        self.agent.note_for_next_turn("[a note]")
        self.client.responder = lambda kwargs: words()
        self.assertEqual(self.turn(text="turn the lamp on"), "")
        self.assertEqual(len(self.agent.messages), 1)  # as if it had never been asked...
        self.assertEqual(self.bubbles(), [])
        self.client.responder = None
        sent = self.sent_next()
        self.assertIn('"turn the lamp on"', sent)  # ...but it was, and he's to do it too
        self.assertIn("likes tea", sent)
        self.assertIn("[a note]", sent)

    def test_his_own_line_cut_off_before_a_word_leaves_nothing(self):
        def words():
            self.talk_over()
            yield text_chunk("The print is done.")
        self.client.responder = lambda kwargs: words()
        self.assertEqual(self.turn(text="[printer] it's done", act=False), "")
        self.client.responder = None
        self.assertEqual(self.sent_next(), "next line")

    # ---------- tools ----------
    CALLS = [tool_chunk(0, "c1", "get_weather", "{}"), tool_chunk(1, "c2", "set_mode", "{}")]

    def test_a_tool_that_runs_is_finished_and_kept(self):
        self.on_tool = lambda: self.over.cut.is_set() or self.talk_over()
        heard = self.turn([text_chunk("On it, sir. "), *self.CALLS])
        self.assertEqual(self.ran, ["get_weather", "set_mode"])  # all the model had asked for
        self.assertEqual(len(self.client.calls), 1)  # but it isn't asked for more
        results = [m["content"] for m in self.agent.messages if m["role"] == "tool"]
        self.assertEqual([json.loads(r.split("\n\n")[0])["ok"] for r in results], ["get_weather", "set_mode"])
        self.assertIn(heard, ("", "On", "On it,", "On it, sir."))  # wherever the voice was by then

    def test_nothing_heard_of_what_a_tool_did(self):
        self.on_tool = lambda: self.over.cut.is_set() or self.talk_over()
        self.assertEqual(self.turn(self.CALLS), "")
        self.assertEqual(self.agent.messages[-1]["content"], CUT_REPLY)
        self.assertEqual(self.bubbles(), [])
        self.assertIn("\"what's the weather\"", self.sent_next())

    def test_what_a_tool_did_is_done_also_when_its_call_leaves_the_history(self):
        self.agent.stale_tools = frozenset({"music_control"})
        self.on_tool = lambda: self.over.cut.is_set() or self.talk_over()
        self.turn([tool_chunk(0, "c1", "music_control", '{"action":"next"}')], text="skip this song")
        note = self.sent_next()
        self.assertIn("what the tools did about it is done", note)  # else it's skipped twice
        self.assertNotIn("Do that too", note)

    def test_a_call_that_was_only_offered_did_nothing(self):  # act=False: a line of his own
        self.on_tool = self.fail
        self.agent.stale_tools = frozenset()
        def words():
            yield tool_chunk(0, "c1", "music_control", '{"action":"next"}')
        self.client.responder = lambda kwargs: words() if len(self.client.calls) == 1 else self.cut_now()
        before = list(self.agent.messages)
        self.turn(text="[remark] The song's over.", act=False)
        self.assertEqual(self.agent.messages, before)
        self.assertEqual(self.agent._next_notes, [])

    def cut_now(self):
        self.talk_over()
        return iter([text_chunk("Shall I skip it?")])

    def test_an_ask_he_still_owes_isnt_lost_to_a_line_made_in_code(self):
        self.agent.quick_say = lambda name, args, result: "Lamp's on."
        self.client.responder = lambda kwargs: self.cut_now()
        self.turn(text="what's the weather tomorrow")
        self.client.responder = None
        lamp = [tool_chunk(0, "c1", "lamp", "{}")]
        self.turn(lamp, [text_chunk("Lamp's on, and it'll be sunny.")], text="turn the lamp on")
        asked = [m["content"] for m in self.client.calls[-1]["messages"] if m["role"] == "user"][-1]
        self.assertIn("what's the weather tomorrow", asked)
        self.assertEqual(self.bubbles()[-1], "Lamp's on, and it'll be sunny.")
        self.turn(lamp, text="and off again")  # nothing owed: said in code
        self.assertEqual(self.bubbles()[-1], "Lamp's on.")

    def test_the_answer_after_a_tool_is_cut_off(self, history=("Let me check that.", "It is sunny")):
        def answer():
            self.after(2500)
            return [text_chunk("It is sunny and dry.")]
        scripts = [lambda: [text_chunk("Let me check that. "), self.CALLS[0]], answer]
        self.client.responder = lambda kwargs: iter((self.speaker.wait(), scripts.pop(0)())[1])
        self.assertEqual(self.turn(), "Let me check that. It is sunny")
        said = [m["content"] for m in self.agent.messages if m["role"] == "assistant"]
        self.assertEqual(said, list(history))
        self.assertEqual(self.bubbles(), ["Let me check that.", "It is sunny"])

    def test_a_tool_whose_answers_go_stale(self):  # its calls leave the history after the turn
        self.agent.stale_tools = frozenset({"get_weather"})
        self.test_the_answer_after_a_tool_is_cut_off(["Let me check that. It is sunny"])

    def test_cut_off_in_what_he_said_before_the_tool(self):
        self.after(1300)
        self.on_tool = self.speaker.wait
        self.turn([text_chunk("Let me check that. "), self.CALLS[0]])
        call, result, last = self.agent.messages[-3:]
        self.assertEqual((call["content"], last["content"]), ("Let me", CUT_REPLY))
        self.assertNotIn("already told", result["content"])  # he hadn't
        self.assertEqual(self.bubbles(), ["Let me"])

    def test_a_call_still_being_written_isnt_made(self):
        def words():
            yield tool_chunk(0, "c1", "set_mode", '{"mo')
            self.talk_over()
            time.sleep(0.2)
            yield tool_chunk(0, None, None, 'de": "focus"}')
        self.client.responder = lambda kwargs: words()
        self.turn(text="focus mode")
        self.assertEqual(self.ran, [])
        self.assertEqual(len(self.agent.messages), 1)

    def test_what_he_says_while_a_tool_runs(self):
        self.agent.meanwhile = lambda name: (0.0, "Let me have a look.")

        def look():
            self.after(2500)
            self.speaker.wait()
        self.on_tool = look
        self.turn([self.CALLS[0]])
        self.assertEqual(self.agent.messages[-1]["content"], "Let me have")

    # ---------- lines made in code ----------
    def test_a_ready_made_line(self):
        for samples, kept in ((2500, "The tablet is"), (0, CUT_REPLY)):
            self.over.turn_started()
            if samples:
                self.after(samples)
            else:
                self.talk_over()
            self.speaker.speak("The tablet is paired now.")
            self.agent.record_said("pair the tablet", "The tablet is paired now.", "neutral")
            self.speaker.wait()
            self.agent.cut_short(self.speaker.said())
            self.over.turn_over()
            self.assertEqual(self.agent.messages[-1]["content"], kept)
            self.assertEqual(self.agent.messages[-2]["content"], "pair the tablet")  # it was done
            self.over._settled.clear()
        self.assertTrue(roles_alternate(self.agent.messages))

    def test_the_turn_before_is_never_touched(self):
        self.turn([text_chunk("All good here.")], text="how are you")
        before = [dict(m) for m in self.agent.messages]
        self.talk_over_in_thought()
        self.assertEqual(self.agent.messages, before)

    def talk_over_in_thought(self):
        def words():
            self.talk_over()
            yield text_chunk("It is sunny.")
        self.client.responder = lambda kwargs: words()
        self.turn()


class Claims:
    """on_no_call as ClaimCheck is."""
    def __init__(self):
        self.asked, self.forgotten = [], 0

    def __call__(self, user, reply, before):
        self.asked.append(reply)

    def forget(self):
        self.forgotten += 1


class UntilCutTests(unittest.TestCase):
    def test_everything_in_order_and_errors_come_through(self):
        self.assertEqual(list(until_cut(lambda: iter([1, 2, 3]), threading.Event())), [1, 2, 3])
        self.assertEqual(list(until_cut(lambda: iter([1, 2]), None)), [1, 2])

        def broken():
            yield 1
            raise TimeoutError("quiet")
        got = []
        with self.assertRaises(TimeoutError):
            for chunk in until_cut(broken, threading.Event()):
                got.append(chunk)
        self.assertEqual(got, [1])
        with self.assertRaises(ConnectionError):
            list(until_cut(self.refuse, threading.Event()))

    @staticmethod
    def refuse():
        raise ConnectionError("no")

    def test_cut_before_it_began_nothing_is_asked(self):
        cut, asked = threading.Event(), []
        cut.set()
        with self.assertRaises(CutOff):
            list(until_cut(lambda: asked.append(1) or iter([]), cut))
        self.assertEqual(asked, [])

    def test_a_silent_model_is_left_at_once(self):
        cut, never = threading.Event(), threading.Event()
        self.addCleanup(never.set)
        threading.Timer(0.05, cut.set).start()
        t0 = time.monotonic()
        with self.assertRaises(CutOff):
            list(until_cut(lambda: iter(lambda: never.wait(5), True), cut))
        self.assertLess(time.monotonic() - t0, 0.5)

    def test_the_server_sees_us_hang_up(self):
        """The real client against a small server here: the model stops writing."""
        import openai
        gone, begun = threading.Event(), threading.Event()

        class Model(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = {"id": "1", "object": "chat.completion.chunk", "created": 1, "model": "m",
                         "choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.flush()
                begun.set()
                self.connection.settimeout(5)
                try:
                    if self.connection.recv(1) == b"":  # says nothing more, and waits for us to leave
                        gone.set()
                except OSError:
                    pass

            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = openai.OpenAI(base_url=f"http://127.0.0.1:{server.server_port}/v1", api_key="x", max_retries=0)
        cut, got = threading.Event(), []
        with self.assertRaises(CutOff):
            for chunk in until_cut(lambda: client.chat.completions.create(
                    model="m", messages=[{"role": "user", "content": "x"}], stream=True), cut):
                got.append(chunk.choices[0].delta.content)
                cut.set()
        self.assertEqual(got, ["hi"])
        self.assertTrue(gone.wait(2))

    def test_it_sees_that_too_while_it_reads_the_prompt(self):
        """LM Studio sends nothing at all until then, not even the headers. On a new connection and on
        one that was kept, and it's never asked again."""
        from agent import model_client
        listening = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listening.close)
        body = b'{"id":"x","object":"chat.completion","created":1,"model":"m","choices":[]}'
        asked, gone = [], []

        def serve(connection):
            connection.settimeout(5)
            got = b""
            while True:
                try:
                    more = connection.recv(65536)
                except OSError:
                    return
                if not more:
                    gone.append(connection)
                    return
                got += more
                if b"}]" not in got:  # its body comes by itself
                    continue
                asked.append(connection)
                if b'"stream":true' not in got.replace(b" ", b""):  # an ordinary request: the connection is kept
                    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                                       + str(len(body)).encode() + b"\r\n\r\n" + body)
                got = b""

        def accept():
            while True:
                try:
                    connection = listening.accept()[0]
                except OSError:
                    return
                self.addCleanup(connection.close)
                threading.Thread(target=serve, args=(connection,), daemon=True).start()
        threading.Thread(target=accept, daemon=True).start()
        client = model_client(f"http://127.0.0.1:{listening.getsockname()[1]}/v1", "key")
        ask = dict(model="m", messages=[{"role": "user", "content": "x"}])
        for kept in (False, True):
            with self.subTest(kept=kept):
                asked.clear(), gone.clear()
                if kept:
                    client.chat.completions.create(**ask)
                before = len(asked)
                cut = threading.Event()
                threading.Thread(target=lambda: (until(lambda: len(asked) > before), cut.set()), daemon=True).start()
                with self.assertRaises(CutOff):
                    list(until_cut(lambda: client.chat.completions.create(**ask, stream=True), cut))
                until(lambda: gone)
                time.sleep(1.2)  # the client's own retry would have come by now
                self.assertEqual(len(asked), before + 1)
                if kept:
                    self.assertIs(asked[0], asked[1])
        client.chat.completions.create(**ask)  # and the client still works

    def test_cut_while_it_connects_nothing_is_sent(self):
        from agent import model_client
        import model_stream
        listening = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listening.close)
        client = model_client(f"http://127.0.0.1:{listening.getsockname()[1]}/v1", "key")
        line = model_stream.Line()
        line.hang_up()
        with model_stream.on(line), self.assertRaises(Exception):
            client.chat.completions.create(model="m", messages=[{"role": "user", "content": "x"}])
        connection = listening.accept()[0]
        connection.settimeout(2)
        self.assertEqual(connection.recv(100), b"")


if __name__ == "__main__":
    unittest.main()
