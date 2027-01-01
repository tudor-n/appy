"""The conversation loop: stream a reply from the LLM, speak it, run tools, repeat."""
import json
import re
import threading
import time
from pathlib import Path
from collections import deque
from datetime import datetime

import openai

import quick_say
from appy_memory.hangup import Cancelled
from compaction import (
    COMPACT_AT, CONTEXT_TOKENS, PRUNED_TOOL_OUTPUT, SUMMARY_MAX, TAIL_BUDGET, TURN_RESERVE,
    compact, estimate_tokens, split,
)
from model_stream import CutOff, hung_up, note_sockets, until_cut
from session_log import NullLogger
from speech_text import Spoken, up_to
from streaming import (SENTENCE_END, ExpressionTagParser, HiddenChannelFilter, SpeechChunker, drop_promises,
                       drop_repeats, is_empty_promise)
from tools import (TOOL_SCHEMAS, ForcedCall, parse_written_call, run_tool as default_run_tool,
                   written_call_start)

KEEP_RECENT_TOOL_OUTPUTS = 6
# Around the facts (Agent.set_facts): a user message, as the template wants, and its answer
FACTS_HEAD = "[Background for you, not something Tudor said]\n"
FACTS_ACK = "Noted."
# Shortening the talk in the background: after this much quiet, and from this many tokens before
# compact_at, so there's time for a pause before it has to be done while he waits
QUIET_S = 20.0
QUIET_EARLY = 2000
# A model that keeps calling tools would otherwise loop forever. After this many tool
# rounds the next request disables tools so the model has to answer.
MAX_TOOL_ROUNDS = 4
TOOL_LOOP_FALLBACK = "I got stuck going back and forth with my tools. Could you rephrase that?"
# Said when a forced call with nothing to fall back on (tools.ForcedCall) was skipped anyway,
# instead of the model's answer, which claims it was done (seen live: "I've saved the UI bug
# to my memory." with no call)
# Said when a round ends with nothing to say and no tool call (e.g. all of it was Gemma's
# hidden channel): a turn must end on an assistant message, or the next one puts two user
# messages in a row, which Gemma's chat template rejects
# The model wrote out, as text, a call already made this turn (Gemma can stay in that mode
# round after round): it isn't made again
WRITTEN_AGAIN_REPLY = "Done."
# The result of every call on a turn Appy started himself (run_turn's act=False): not made
NOT_ASKED_RESULT = json.dumps({"error": "Not done: this is a line you started yourself, and "
                               "Tudor hasn't asked. Offer it and wait for his yes."})
# Said when a turn of Tudor's failed: only shown, it looked as if he hadn't heard. Once, until a turn
# works again or this long has passed: he may hear himself say it, and that would go round and round
NO_MODEL_LINE = "Sorry, I can't reach my model right now, so I can't answer."
NO_ANSWER_LINE = "Sorry, something went wrong on my end, so I can't answer that."
NO_ANSWER_AGAIN_S = 600.0
EMPTY_REPLY_FALLBACK = "Sorry, I lost my train of thought there. Say that again?"
# A skipped guess's answer that says it was filed anyway (desk_spec_call forces because Gemma said
# "noted" with no call, 3 Dec): retried, then SKIPPED_FORCED_REPLY, as for an ask
_CLAIMS_FILED = re.compile(
    r"\b(?:noted|filed|added|adding|logged|saved|updated|recorded|jotted|written|stored)\b"
    r"|\b(?:i'll|i\s+will|let\s+me|i've|i\s+have)\s+(?:\w+\s+){0,3}?(?:add|note|file|log|save|put|update"
    r"|write|jot|record)"
    r"|\bmake\s+a\s+note\b|\bnote\s+of\s+(?:it|that|this)\b"
    r"|\b(?:got|put)\s+(?:it|that|this)\s+(?:down|in|on)\b|\bon\s+the\s+(?:desk|spec)\b|\bin\s+the\s+specs?\b",
    re.IGNORECASE)
# Chat the other Appy had, in this one's history (Agent.take_over)
RECORD_NOTE = ("a record of what you and Tudor said there, not a message from him. The tools you used aren't "
               "shown. All of it is over: whatever he asks from now on needs its own tool call, and what you "
               "couldn't do there you may be able to do here")
NEVER_ANSWERED = "(You were cut off here: he got no answer, and you don't know whether it was done.)"
RECORD_REPLY = "[neutral] Got it."
# He was cut off (Agent.cut_short). What was heard of a reply stays in the history as it is, with no
# mark in it: Gemma repeats what it finds in its own lines. That it was cut off is said in Tudor's
# next message instead, in brackets, as every other aside.
CUT_NOTE = "[Tudor talked over you{hush} and heard your reply only up to \"{end}\", nothing after that.{leave}]"
CUT_UNTOLD = ("[Tudor talked over you{hush} before you had said anything about \"{user}\": what the tools did "
              "about it is done, but Tudor hasn't been told.{leave}]")
CUT_UNANSWERED = ("[Just before this Tudor said \"{user}\", and you were cut off{hush} before you answered or did "
                  "anything about it. {then}]")
CUT_THEN = "Do that too, unless this replaces it."
CUT_LEAVE = " Leave it there unless Tudor asks."
CUT_REPLY = "Go ahead."  # ends a turn whose tools ran but of which nothing was heard: something must
CUT_END_WORDS = 8  # how many of the last words heard the note repeats
RECORD_MAX = 4000  # characters: then a new one, so old chat can still be dropped piece by piece
SKIPPED_FORCED_REPLY = {
    "memory_remember": "That didn't get saved. Tell me again what to remember.",
    "desk_add": "That didn't get filed. Tell me again?",
}
# Reply caps (max_tokens). Without them nothing stopped a runaway generation: seen live
# 2026-12-02, a forced play_music round generated for 10 minutes and, since LM Studio holds
# tool-call text back until the call is done, not a byte reached Appy. A forced call is
# ~25 tokens; 99% of replies were under 190 tokens over two days.
FORCED_MAX_TOKENS = 256
REPLY_MAX_TOKENS = 1500
# Bounds on token_ratio (the server's count / estimate_tokens), so one odd reading can't
# throw the context ring far off. Measured on Gemma: ~0.82.
RATIO_MIN, RATIO_MAX = 0.5, 1.5
# With reasoning on, Gemma thinks first, out of the same budget (as appy_memory/llm.py)
REASONING_HEADROOM = 3000
# Give up on the model after this long without a byte from it (the read timeout counts
# from the last data received, so a long reply that keeps coming never trips it). Covers
# the slowest prompt processing seen (~5.5k uncached tokens, ~15 s; a full 16k context
# would be ~45 s). The OpenAI client's default was 600 s.
MODEL_IDLE_TIMEOUT_S = 90
# ...and in a turn, whose reply is streamed, after this long: his ear is shut meanwhile. A cold
# prompt takes up to ~25 s after an update, that full context ~45 s
FIRST_WORD_S = 60
# A server that's there answers a connection at once; one that's away (the Mac off) never does
MODEL_CONNECT_S = 3.0
# A turn waits this long for a running preheat (preheat_async): sent beside it, both read
# the whole prompt at once on a cold cache (live 11 Dec: the hello took 30 s, ~17 s after it)
PREHEAT_WAIT_S = 30.0
# How many turns back a tool call still makes a time-only message ("and at 5 pm?") a
# follow-up to it.
RECENT_TURNS = 3
# Added to the last tool result when the model said something before calling tools.
# Gemma's chat template drops the text of an assistant message that has tool calls, so
# without this the model can't see it already spoke and repeats itself ("hi there.
# what's the weather" -> a greeting, then the greeting again with the weather).
ALREADY_SAID = "\n\n(You already told the user: "
ALREADY_SAID_NOTE = (
    ALREADY_SAID + '"{said}". Continue from there with just the answer. '
    "Don't greet them or repeat that again.)"
)


def prune_old_tool_outputs(messages: list[dict], keep_recent: int = KEEP_RECENT_TOOL_OUTPUTS,
                           keep_latest: frozenset[str] = frozenset()):
    """Blank out tool results older than the last `keep_recent` messages to save context. The
    newest result of each tool in `keep_latest` stays (a look's description, so "what was the
    error again?" works a few turns on; the screenshot itself never enters the history)."""
    if len(messages) <= keep_recent:
        return
    names = {call["id"]: call["function"]["name"]
             for msg in messages for call in msg.get("tool_calls") or ()}
    kept: set[int] = set()
    for name in keep_latest:
        for i in range(len(messages) - 1, -1, -1):
            msg = messages[i]
            if msg.get("role") == "tool" and names.get(msg.get("tool_call_id")) == name:
                kept.add(i)
                break
    for i, msg in enumerate(messages[:-keep_recent]):
        if i in kept:
            continue
        if msg.get("role") == "tool" and msg.get("content") != PRUNED_TOOL_OUTPUT:
            msg["content"] = PRUNED_TOOL_OUTPUT


def drop_stale_tool_exchanges(messages: list[dict], start: int, stale_tools: frozenset[str]):
    """After a turn, remove the calls to and results of tools whose data goes stale
    (e.g. weather) from messages[start:], keeping the user's question and the final
    answer. Any text said alongside a removed call is folded into the next answer.

    Measured against Gemma via LM Studio: with an old weather exchange in the history,
    follow-ups were answered from it instead of calling the tool (0-1/4), and a
    required call was skipped every time (0/3). Removing it helps but isn't enough on
    its own, hence tools.forced_call and the agent's fallback of making the call itself.
    """
    if not stale_tools:
        return
    turn = messages[start:]
    names = {
        call["id"]: call["function"]["name"] for msg in turn for call in msg.get("tool_calls") or ()
    }
    kept: list[dict] = []
    carry = ""  # text from removed assistant messages, waiting for the next answer
    for msg in turn:
        if msg.get("role") == "tool" and names.get(msg.get("tool_call_id")) in stale_tools:
            continue
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            calls = [c for c in msg["tool_calls"] if c["function"]["name"] not in stale_tools]
            if not calls:
                carry = f"{carry} {msg.get('content') or ''}".strip()
                continue
            msg = {**msg, "tool_calls": calls}
        if msg.get("role") == "assistant" and carry:
            msg = {**msg, "content": f"{carry} {msg.get('content') or ''}".strip()}
            carry = ""
        kept.append(msg)
    if carry:  # the turn ended without a final answer: keep what was said
        kept.append({"role": "assistant", "content": carry})
    messages[start:] = kept


class _AskOnce(openai.DefaultHttpxClient):
    """The client's one retry is for a connection that failed or had gone stale. A server that took
    the request and stayed silent isn't asked again: that would double the wait. Nor is one that Appy
    hung up on (model_stream.py)."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        note_sockets(self)

    def send(self, request, **kwargs):
        try:
            return super().send(request, **kwargs)
        except Exception as exc:
            if hung_up():
                raise openai.APIConnectionError(request=request) from exc
            if type(exc).__name__ != "ReadTimeout":  # by name: httpx's or httpx2's, as openai has it
                raise
            raise openai.APITimeoutError(request=request) from exc  # its own errors it doesn't retry


def model_client(base_url: str, api_key: str) -> openai.OpenAI:
    """The OpenAI client for Appy's model: gives up after MODEL_IDLE_TIMEOUT_S of silence, and within
    seconds on a server that's away."""
    return openai.OpenAI(
        base_url=base_url,
        api_key=api_key,
        timeout=openai.Timeout(MODEL_IDLE_TIMEOUT_S, connect=MODEL_CONNECT_S),  # its own: newer ones refuse httpx's
        max_retries=1,
        http_client=_AskOnce(),
    )


def describe_error(exc: Exception) -> str:
    """A short, user-facing explanation for a failed turn."""
    name = type(exc).__name__
    if isinstance(exc, (openai.APIConnectionError, ConnectionError, TimeoutError)):
        return f"Sorry, I couldn't reach my model ({name}). Try again in a moment."
    if isinstance(exc, openai.APIStatusError):
        return f"Sorry, my model returned an error ({exc.status_code}). Try again in a moment."
    return f"Sorry, something went wrong on my end ({name})."


def _accumulate_tool_calls(acc: dict[int, dict], deltas) -> None:
    """Merge streamed tool-call fragments into complete calls, keyed by index."""
    for tc in deltas:
        entry = acc.setdefault(
            tc.index,
            {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
        )
        if tc.id:
            entry["id"] = tc.id
        if tc.function and tc.function.name:
            entry["function"]["name"] += tc.function.name
        if tc.function and tc.function.arguments:
            entry["function"]["arguments"] += tc.function.arguments


def _same(text: str) -> str:
    return " ".join(text.split())


def heard_of(content: str, heard: deque[str]) -> str:
    """How far into `content` he got: `heard` holds the sentences that were heard (the last maybe
    only in part), oldest first; the ones found are taken off it."""
    start = kept = 0
    for end in [m.start() for m in SENTENCE_END.finditer(content)] + [len(content)]:
        sentence = content[start:end].strip()
        if sentence:
            if not heard or not _same(sentence).startswith(_same(heard[0])):
                break
            whole = _same(sentence) == _same(heard[0])
            said = heard.popleft()
            if not whole:
                return content[:start] + content[start:end][:-len(content[start:end].lstrip())] + said
            kept = end
        start = end
    return content[:kept]


def _is_error(result: str) -> bool:
    try:
        got = json.loads(result)
    except ValueError:
        return False
    return isinstance(got, dict) and bool(got.get("error")) and "state" not in got  # (a printer's report has an error field)


class Agent:
    def __init__(
        self,
        client,
        model: str,
        temperature: float,
        system_prompt: str,
        speaker,
        ui,
        status,
        tools: list[dict] = TOOL_SCHEMAS,
        run_tool=default_run_tool,
        on_tool_result=None,
        stale_tools: frozenset[str] = frozenset(),
        log=None,
        compact_at: int = COMPACT_AT,
        tail_budget: int = TAIL_BUDGET,
        summary_max: int = SUMMARY_MAX,
        context_limit: int = CONTEXT_TOKENS,
        compaction_dump: Path | None = None,
        note_attacher=None,
        pinned_expression=lambda: None,
        keep_latest_tools: frozenset[str] = frozenset(),
        on_no_call=None,
        quick_say=None,
        facts: str = "",
    ):
        """`on_tool_result(name, result)` is called after each tool runs, e.g. so the
        UI can show a card for it. Its errors are logged, never fatal to the turn.

        `pinned_expression()`, if it returns a face, replaces the one the model tagged
        (focus mode always shows "focused"; see tools.pinned_expression). It's read after
        each round, so a set_mode call earlier in the turn already counts.

        Calls to `stale_tools` are removed from the history once the turn is over, so
        the model calls them again next time instead of reusing old data (which also
        means their UI card shows up again).

        `on_no_call(user_text, reply, before)` is called after a turn of Tudor's that made no
        call, with what Appy said and his last line before it (claims.py).

        `quick_say(name, arguments, result)` is asked after a turn's only call: the line to say
        at once, in code, or None (the model says it; quick_say.py)."""
        self.on_no_call = on_no_call
        self.quick_say = quick_say
        self.client = client
        self.model = model
        self.temperature = temperature
        self.speaker = speaker
        self.ui = ui
        # whether the last run_turn got a reply (it never raises: an LLM error rolls the turn
        # back and shows an apology). main.py counts a self-started line said only if so (4.4)
        self.last_turn_ok = True
        self.status = status
        self.tools = tools
        self.run_tool = run_tool
        self.on_tool_result = on_tool_result
        self.pinned_expression = pinned_expression
        self.log = log or NullLogger()
        # Set while the running turn is cut off (talked_over.TalkedOver.cut; main.py): the model is
        # asked for no more of it, and cut_short puts right what was kept of it
        self.cut: threading.Event | None = None
        self._begin_turn(1, "")
        self.stale_tools = stale_tools
        # The newest result of each of these is never pruned (prune_old_tool_outputs)
        self.keep_latest_tools = keep_latest_tools
        self.compact_at = compact_at
        self.tail_budget = tail_budget
        self.summary_max = summary_max
        self.context_limit = context_limit
        # If set, compaction N writes its prompt and summary to "<this>.compaction-N.txt"
        self.compaction_dump = compaction_dump
        self._compactions = 0
        # Tools called in each of the last few turns, so follow-ups ("and at 5 pm?") can
        # be recognised a couple of messages later
        self._recent_turn_tools: deque[frozenset[str]] = deque(maxlen=RECENT_TURNS)
        self._synthetic_calls = 0
        # The history. What changes between launches (memory, projects) isn't in it: it's added to
        # each request after the tools (request_messages), so no summary or trim ever sees it
        self.messages: list[dict] = [{"role": "system", "content": system_prompt}]
        self.set_facts(facts)
        # Told once each, for the launch line and the Mac's warm-up (main.py)
        # `meanwhile(tool)` -> (seconds, line) or None: said aloud if the tool isn't done by then and
        # he has said nothing yet (quick_say.meanwhile)
        self.meanwhile = None
        self.on_preheated = None   # (): the model has read the fixed part
        self.on_first_word = None  # (seconds since that turn began)
        self._no_answer_said: float | None = None  # when he last said he can't answer (monotonic)
        self._turn_began = 0.0
        # The server's prompt_tokens for the last request that reported one, and our own
        # estimate of what that request sent (completion_tokens is not used: it includes
        # reasoning tokens that never enter the history). context_tokens() adds the
        # estimated change since, scaled by token_ratio (real / estimated, learned from
        # every request), so pruning, dropped tool calls and compaction all count.
        self.last_usage: int | None = None
        self._sent_estimate = 0
        self.token_ratio = 1.0
        # The server's count for the system prompt + tool schemas (from preheat), the part
        # of the context compaction can't shrink; the ring leaves it out
        self.base_tokens: int | None = None
        # preheat runs on its own thread: the count's fields change, and the count is
        # reported, under this lock, so a late report can't overwrite a newer one
        self._count_lock = threading.RLock()
        # Shortening the talk while he's quiet (shorten_when_quiet). `quiet_model`
        # (quiet_model.QuietModel) makes its requests; None: it's only ever done between turns
        self.quiet_model = None
        self._quiet_lock = threading.Lock()  # the history is only changed under it
        self._quiet_cancel: threading.Event | None = None
        self._preheated = threading.Event()  # cleared while preheat_async's preheat runs
        self._preheated.set()
        # Memory changes since the last turn (approved, edited, undone, auto-saved). The
        # system prompt's memory is built once at startup, so these ride along with the
        # next user message instead.
        self._memory_notes: list[str] = []
        self._memory_lock = threading.Lock()
        # Other things that happened since the last turn (a note typed on the tablet), each a
        # bracketed line: they ride on the next message and stay in the history
        self._next_notes: list[str] = []
        # note_attach.NoteAttacher: puts the memory notes a message names in front of it
        self.note_attacher = note_attacher

    def _begin_turn(self, at: int, user_text: str, in_code: bool = False) -> None:
        """What cut_short needs to know of the turn: where it begins in the history, what it answers,
        and whether what it tells of was done in code (record_said)."""
        self._turn_at, self._turn_text, self._in_code = at, user_text, in_code
        self._owes = False  # its message asks for something of an earlier one too (CUT_UNANSWERED)
        self._acts = True  # its tools really run (run_turn's act)
        self._stopped = False  # the model was stopped before its reply was whole
        self._shown: list[str] = []  # the bubbles of it
        self._face = "neutral"  # and what face that reply had
        self._fillers: list[str] = []  # said while a tool ran (meanwhile): in no message
        self._give_back = lambda: None  # what it carried goes on the next message instead

    @property
    def _silenced(self) -> bool:
        return self.cut is not None and self.cut.is_set()

    def _show(self, text: str, expression: str) -> None:
        """A reply, for the overlay and the log. Cut off already: cut_short shows what was heard."""
        if self._silenced:
            self._stopped = True
            return
        self._shown.append(text)
        self.ui.response(text, expression)
        self.status.reply_shown()
        self.log.assistant(text=text, expression=expression)

    def cut_short(self, spoken: list[Spoken], hush: str = "") -> str | None:
        """The turn that has just ended was cut off, by `hush` if that was all Tudor said. `spoken`:
        its lines and how much of each was heard (Speaker.said). The history, the overlay and the log
        keep only that, and the next message says so. Returns what was heard, or None when he had
        said it all by then: then nothing changes."""
        heard = deque(part for s in spoken if (part := up_to(s.text, s.share)))
        fillers = [h for h in heard if any(f.startswith(h) for f in self._fillers)]
        for filler in fillers:
            heard.remove(filler)
        out_loud = deque(heard)  # the same again, for the bubbles: the history may have merged some
        turn, parts, trimmed = self.messages[self._turn_at:], [], self._stopped or any(s.share < 1 for s in spoken)
        # did a tool do anything: its call may be out of the history already (stale_tools)
        ran = bool(self.last_turn_tools) and self._acts and not self._in_code
        for i, msg in enumerate(turn):
            if msg.get("role") != "assistant" or not isinstance(msg.get("content"), str):
                continue
            part = heard_of(msg["content"], heard).strip()
            if i == len(turn) - 1 and heard:  # said, but not in the message (it was cut off in between)
                part = " ".join([part, *heard]).strip()
            changed = part != msg["content"].strip()
            trimmed = trimmed or changed
            turn[i] = {**msg, "content": part or None}
            if part:
                parts.append(part)
            if changed:  # the note after its tool result says he said it
                for j in range(i + 1, len(turn)):
                    if turn[j].get("role") == "tool":
                        turn[j] = {**turn[j], "content": turn[j]["content"].split(ALREADY_SAID)[0]}
        if not trimmed:
            return None
        his = bool(self._turn_text) and not self._turn_text.startswith("[")  # not one Appy started
        by, leave = (f' ("{hush}")', CUT_LEAVE) if hush else ("", "")
        user, note = _same(self._turn_text), ""
        text = " ".join([*fillers, *parts])
        if text:
            note = CUT_NOTE.format(hush=by, end=" ".join(text.split()[-CUT_END_WORDS:]), leave=leave)
        elif ran or (self._in_code and his):
            note = CUT_UNTOLD.format(hush=by, user=user, leave=leave)
        elif his:
            note = CUT_UNANSWERED.format(hush=by, user=user, then=leave.strip() or CUT_THEN)
        if text or ran or (self._in_code and his):
            if not turn[-1].get("content"):
                turn[-1] = {"role": "assistant", "content": " ".join(fillers) or CUT_REPLY}
            self.messages[self._turn_at:] = turn
        else:  # nothing came of it: as if it hadn't been, but for the note
            del self.messages[self._turn_at:]
            self._give_back()
        if note:
            with self._memory_lock:
                self._next_notes.insert(0, note)
        kept = [heard_of(bubble, out_loud).strip() for bubble in self._shown]
        right = next((i for i, (was, now) in enumerate(zip(self._shown, kept)) if was != now), len(kept))
        if right < len(kept):
            self.ui.response_cut(kept[right], len(kept) - right)
        if out_loud:  # of the reply he was in the middle of: it has no bubble yet
            self.ui.response(" ".join(out_loud), self.pinned_expression() or self._face)
            self.status.reply_shown()
        self.log.cut_off(text=text, hush=hush)
        if forget := getattr(self.on_no_call, "forget", None):
            forget()  # what he didn't get to say isn't a claim
        self.report_context()
        return text

    def last_reply(self) -> str:
        """What Appy said in the last turn (its last text reply), "" if nothing."""
        for m in reversed(self.messages):
            if m.get("role") == "user":
                return ""
            if m.get("role") == "assistant" and isinstance(m.get("content"), str) and m["content"].strip():
                return m["content"]
        return ""

    def record_said(self, user_text: str, reply: str, expression: str, stamp: str = "") -> None:
        """A line Appy said without asking the model (presence's ready-made bye): into the
        history, the overlay and the log, so Appy knows it said it. The caller plays it."""
        self._not_quiet()
        self._begin_turn(len(self.messages), user_text, in_code=True)
        content = f"{stamp} {user_text}" if stamp else user_text
        self.messages.append({"role": "user", "content": content})
        self.messages.append({"role": "assistant", "content": reply})
        self._show(reply, expression)

    def take_over(self, entries: list[dict], where: str = "on the lab board or here") -> None:
        """Chat the other Appy had (handover.py: {"who", "at", "text"}, oldest first; it ends with
        an Appy line, unless he never answered: handover.take_unanswered), added to the history so he knows about it. Between turns only. At the end
        rather than sorted in by time: the history before it stays as the model's cache has it.

        As a record in one message, never as turns: the tool calls behind the other's answers aren't
        in it, and a history of "turn off the LEDs" answered "The LEDs are off, sir." with no call
        teaches the model to do the same (live 22 Dec 2026; measured: 5 of 30 asks called their tool
        with turns, all of them with a record)."""
        # with the day: it can be days old, and it stays in the history for more
        lines = [f"{datetime.fromtimestamp(e['at']).strftime('%a %-d %b %H:%M')} {'Tudor' if e['who'] == 'you' else 'You'}: "
                 + " ".join(e["text"].split()) for e in entries]
        if not lines:
            return
        if entries[-1]["who"] == "you":
            lines.append(NEVER_ANSWERED)
        self._not_quiet()
        head = f"[Earlier, {where}: {RECORD_NOTE}]"
        last = self.messages[-2]["content"] if len(self.messages) > 2 else None
        if (isinstance(last, str) and last.startswith(head) and self.messages[-1].get("content") == RECORD_REPLY
                and len(last) < RECORD_MAX):  # the lite one gets each exchange as it happens
            self.messages[-2] = {"role": "user", "content": "\n".join([last, *lines])}
        else:
            self.messages.append({"role": "user", "content": "\n".join([head, *lines])})
            self.messages.append({"role": "assistant", "content": RECORD_REPLY})
        self.report_context()

    def note_memory_change(self, line: str) -> None:
        """Tell Appy about a memory change on his next turn (any thread)."""
        with self._memory_lock:
            self._memory_notes.append(line)

    def note_for_next_turn(self, line: str) -> None:
        """A line for Appy's next turn (any thread), e.g. a note typed on the tablet. It goes in
        front of that message and, unlike `hint`, stays in the history ("what did I just
        write?" works later on)."""
        with self._memory_lock:
            self._next_notes.append(line)

    @property
    def recent_tools(self) -> frozenset[str]:
        """Tools called in any of the last RECENT_TURNS turns."""
        return frozenset().union(*self._recent_turn_tools)

    @property
    def last_turn_tools(self) -> frozenset[str]:
        """Tools called in the last turn (none if it failed: it was rolled back)."""
        return self._recent_turn_tools[-1] if self._recent_turn_tools else frozenset()

    def set_facts(self, facts: str) -> None:
        """The background sent right after the tools on every request ("": none)."""
        self._facts = [{"role": "user", "content": FACTS_HEAD + facts},
                       {"role": "assistant", "content": FACTS_ACK}] if facts else []

    def _say(self, text: str) -> None:
        if self._silenced:
            self._stopped = True
            return
        if self.on_first_word:
            told, self.on_first_word = self.on_first_word, None
            try:
                told(time.monotonic() - self._turn_began)
            except Exception as exc:  # a log line must never cost him his voice
                print(f"[start] {type(exc).__name__}: {exc}")
        self.speaker.speak(text)

    def request_messages(self) -> list[dict]:
        """What the model is sent: the system message, the facts, then the talk."""
        return self.messages[:1] + self._facts + self.messages[1:]

    def preheat_async(self) -> None:
        """preheat on its own thread; turns wait for it (up to PREHEAT_WAIT_S)."""
        self._preheated.clear()

        def run():
            try:
                self.preheat()
            finally:
                self._preheated.set()
        threading.Thread(target=run, daemon=True).start()

    def preheat(self):
        """Send a 1-token request so the server caches the system prompt + tool schemas.
        Its count measures that fixed part (and the ratio, if no turn has yet)."""
        messages = [self.messages[0], *self._facts, {"role": "user", "content": "."}]
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                tools=self.tools,
                max_tokens=1,
                reasoning_effort="none",
            )
        except Exception:
            return
        if self.on_preheated:
            try:
                self.on_preheated()
            except Exception as exc:
                print(f"[start] {type(exc).__name__}: {exc}")
        usage = getattr(response, "usage", None)
        if not usage:
            return
        sent = estimate_tokens(messages) + estimate_tokens(self.tools)
        with self._count_lock:
            self.base_tokens = usage.prompt_tokens
            if self.last_usage is None:  # a turn's own count is the better guide
                self._learn_ratio(usage.prompt_tokens, sent)
        self.report_context()

    def _estimate_now(self) -> int:
        """Estimate of what the next normal request would send: the history and every tool."""
        return estimate_tokens(self.request_messages()) + estimate_tokens(self.tools)

    def _learn_ratio(self, real: int, estimated: int) -> None:
        if estimated > 0:
            self.token_ratio = min(RATIO_MAX, max(RATIO_MIN, real / estimated))

    def context_tokens(self) -> int:
        """Size of the conversation as the model sees it: the server's count for the last
        request plus the scaled, estimated change since (messages added, removed or
        pruned; the schemas a tool_choice="none" request left out), or a scaled estimate
        before any count."""
        if self.last_usage is not None:
            change = self._estimate_now() - self._sent_estimate
            return self.last_usage + round(self.token_ratio * change)
        return round(self.token_ratio * self._estimate_now())

    def fixed_tokens(self) -> int:
        """The system prompt + tool schemas: measured by preheat, else estimated."""
        if self.base_tokens is not None:
            return self.base_tokens
        return round(self.token_ratio * (estimate_tokens(self.messages[:1] + self._facts)
                                         + estimate_tokens(self.tools)))

    def conversation_tokens(self) -> int:
        """The part of the context the conversation uses (what compaction can shrink)."""
        return max(0, self.context_tokens() - self.fixed_tokens())

    def report_context(self):
        """Tell the UI how full the conversation is: the ring on the input pill fills up
        towards `compact_at`, leaving out the fixed system prompt + tools."""
        try:
            with self._count_lock:
                room = self.compact_at - self.fixed_tokens()
                if room <= 0:  # the fixed part alone is past the compaction point: full
                    self.ui.context(1, 1)
                else:
                    self.ui.context(self.conversation_tokens(), room)
        except Exception as exc:  # a progress ring must never break a turn
            print(f"[ui] couldn't report context: {type(exc).__name__}: {exc}")

    def run_turn(
        self,
        user_text: str,
        effort: str = "none",
        speak_aloud: bool = True,
        force=None,
        stamp: str = "",
        tools: bool = True,
        hint: str = "",
        act: bool = True,
    ):
        """Run one user turn to completion. Never raises on LLM/network errors.

        `stamp` (e.g. "[10:32 PM · FOCUS]", see tools.turn_stamp) goes at the very start
        of the message the model sees. Memory notes are matched on `user_text` alone, so
        the mode word in the stamp can't pull in a note about focus.

        `hint` (a greeting seed, greeting_seeds.note) goes after the message as its own
        paragraph; like the stamp, it isn't matched for notes. It is taken out of the history
        once the turn is done: it was for this reply only.

        `tools=False` sends tool_choice="none". LM Studio then leaves the schemas out of the
        prompt: a new prefix, a cache miss, ~5 s more (QA 2026-12-09).

        `act=False`: a turn Appy starts himself (presence) only talks. Every tool is still
        offered, as on any turn, so the cache holds, but no call is made: each gets
        NOT_ASKED_RESULT and the model offers instead (a workbench remark offers to switch
        on the soldering iron's supply). Said in the text instead ("No tool calls."), the
        model carried it over to Tudor's "sure" on the next turn and skipped the tool (live
        test 2026-12-04).

        `force` (a tools.ForcedCall) makes the first round call that tool: the model
        picks the arguments, and if it skips the call anyway the agent makes it itself
        with `force.fallback_args` (see tools.forced_call for why)."""
        self._not_quiet()
        self._turn_began = time.monotonic()  # waiting for the preheat is part of his wait
        self._preheated.wait(PREHEAT_WAIT_S)
        checkpoint = len(self.messages)
        self._begin_turn(checkpoint, user_text)
        self._acts = act
        before = self.last_reply() if self.on_no_call else ""
        with self._memory_lock:
            notes, self._memory_notes = self._memory_notes, []
            asides, self._next_notes = self._next_notes, []
        attached_block, attached = "", []
        if self.note_attacher is not None:
            try:
                attached_block, attached = self.note_attacher.attach(user_text)
            except Exception as exc:  # never let memory break a turn
                print(f"[memory] couldn't attach notes: {type(exc).__name__}: {exc}")
        parts = []
        if notes:
            parts.append(f"[Memory changed since your last reply: {' | '.join(notes)}]")
        parts.extend(asides)
        self._owes = any(CUT_THEN in aside for aside in asides)
        if attached_block:
            parts.append(attached_block)
        content = "\n\n".join(parts + [user_text] + ([hint] if hint else []))
        if stamp:
            content = f"{stamp} {content}"

        def give_back():  # Appy never saw them: keep them for the next turn
            with self._memory_lock:
                self._memory_notes[:0] = notes
                self._next_notes[:0] = asides
            if attached:
                self.note_attacher.release(attached)
        self._give_back = give_back
        self.messages.append({"role": "user", "content": content})
        self.status.set_phase("thinking")
        self.last_turn_ok = False
        try:
            try:
                self._run_rounds(effort, speak_aloud, force, use_tools=tools, act=act)
            except CutOff as cut:
                print("[cut off]\n")
                self._stopped = True
                self.messages.append({"role": "assistant", "content": cut.text or CUT_REPLY})
            self.last_turn_ok = True
            if act and tools and self.on_no_call and not user_text.startswith("[") and not self._stopped:
                self._tell_no_call(user_text, before, checkpoint)
        except Exception as exc:
            # Roll the whole turn back. Keeping the unanswered user message would put two
            # user messages in a row on the next turn, which strict chat templates
            # (e.g. Gemma's) reject, breaking every later request.
            del self.messages[checkpoint:]
            give_back()
            print(f"\n[llm error] {type(exc).__name__}: {exc}\n")
            apology = describe_error(exc)
            self.ui.response(apology, "skeptical")
            self.log.turn_error(error=f"{type(exc).__name__}: {exc}", reply=apology)
            if speak_aloud and not user_text.startswith("["):  # not one Appy started
                self._say_no_answer(exc)
        finally:
            if self.last_turn_ok:
                self._no_answer_said = None
            self.status.set_phase("idle")
            # The seed was for this reply only. Left in the history, a journal seed made Gemma
            # answer a later "journal for fifi: ..." with "I've added that" and no call (mock-
            # main QA: filed 3/8 with it, 8/8 without). One cache miss, on the next turn only
            if hint and len(self.messages) > checkpoint and self.messages[checkpoint]["role"] == "user":
                msg = self.messages[checkpoint]
                if isinstance(msg.get("content"), str) and msg["content"].endswith("\n\n" + hint):
                    msg["content"] = msg["content"][:-len("\n\n" + hint)]
            self._recent_turn_tools.append(frozenset(
                call["function"]["name"]
                for msg in self.messages[checkpoint:]
                for call in msg.get("tool_calls") or ()
            ))
            drop_stale_tool_exchanges(self.messages, checkpoint, self.stale_tools)
            prune_old_tool_outputs(self.messages, keep_latest=self.keep_latest_tools)
            self.report_context()

    def _say_no_answer(self, exc: Exception) -> None:
        now = time.monotonic()
        if self._no_answer_said is None or now - self._no_answer_said >= NO_ANSWER_AGAIN_S:
            self._no_answer_said = now
            self._say(NO_MODEL_LINE if isinstance(exc, openai.APIConnectionError) else NO_ANSWER_LINE)

    def _tell_no_call(self, user_text: str, before: str, checkpoint: int) -> None:
        """on_no_call, if this turn made none. Its errors never reach the turn."""
        if any(m.get("tool_calls") for m in self.messages[checkpoint:]):
            return
        try:
            self.on_no_call(user_text, self.last_reply(), before)
        except Exception as exc:
            print(f"[claims] {type(exc).__name__}: {exc}")

    def maybe_compact(self, force: bool = False) -> bool:
        """Between turns: if the conversation has grown past `compact_at` tokens, fold the
        older turns into the session summary. Returns True if it compacted.

        `force` (the UI's compact button) compacts regardless of size and folds
        everything except the latest exchange.

        Old tool results are already pruned at the end of every turn, so this goes
        straight to summarising."""
        self._not_quiet()
        tokens = self.context_tokens()
        if self.quiet_model and not force and tokens < self.context_limit - TURN_RESERVE:
            if tokens >= self.compact_at - QUIET_EARLY:
                self.shorten_when_quiet()
            return False
        if tokens < self.compact_at and not force:
            return False
        tail_budget = 0 if force else self.tail_budget  # 0: keep just the last turn
        if split(self.messages, tail_budget) is None:
            return False  # nothing older than the kept turns to fold
        self.status.set_phase("compacting")
        self._compactions += 1
        dump = None
        if self.compaction_dump:
            dump = Path(f"{self.compaction_dump}.compaction-{self._compactions}.txt")
        print(f"[compacting]{f' -> {dump}' if dump else ''}")
        try:
            summary = compact(
                self.client, self.model, self.messages, tail_budget, self.summary_max,
                drop_on_failure=tokens >= self.context_limit - TURN_RESERVE,
                dump_path=dump,
            )
            if summary:
                self.log.compaction(summary=summary)
        finally:
            self.report_context()
            self.status.set_phase("idle")
        return True

    def _not_quiet(self) -> None:
        """Something is about to change the history or needs the model: drop the quiet work. Once
        this returns, it changes nothing any more."""
        with self._quiet_lock:
            if self._quiet_cancel:
                self._quiet_cancel.set()
                self._quiet_cancel = None

    def shorten_when_quiet(self) -> threading.Thread:
        """maybe_compact's work in the background, once he's been quiet for QUIET_S: he used to wait
        20 to 30 s for it (Dec 2026). If he speaks first it's dropped, and tried again after that turn;
        only a talk close to the model's limit is still shortened while he waits."""
        cancelled = threading.Event()
        with self._quiet_lock:
            self._quiet_cancel = cancelled

        def run():
            if cancelled.wait(QUIET_S):
                return
            try:
                self._shorten(cancelled)
            except Cancelled:
                print("[compacting] dropped: a turn came first")
            except Exception as exc:  # never costs a turn: tried again after the next one
                print(f"[compacting] failed: {type(exc).__name__}: {exc}")
        thread = threading.Thread(target=run, name="shorten", daemon=True)
        thread.start()
        return thread

    def _shorten(self, cancelled: threading.Event) -> None:
        shorter = list(self.messages)
        self._compactions += 1
        dump = Path(f"{self.compaction_dump}.compaction-{self._compactions}.txt") if self.compaction_dump else None
        print("[compacting] while it's quiet")
        summary = compact(None, self.model, shorter, self.tail_budget, self.summary_max, dump_path=dump,
                          ask=lambda body: self.quiet_model(body, cancelled))
        if not summary:
            return
        with self._quiet_lock:
            if cancelled.is_set():
                raise Cancelled()
            self.messages[:] = shorter
        self.log.compaction(summary=summary)
        self.report_context()
        # the model reads the shorter talk now, not when he next speaks
        self.quiet_model({"messages": self.request_messages() + [{"role": "user", "content": "."}],
                          "tools": self.tools, "max_tokens": 1, "reasoning_effort": "none"}, cancelled)

    def _run_rounds(self, effort: str, speak_aloud: bool, force=None, use_tools: bool = True,
                    act: bool = True):
        retried = False  # a call written out as text is retried once, forced
        said = ""  # what Appy already said this turn, before tool calls: never said again
        made: set[tuple[str, str]] = set()  # calls written as text and made this turn
        failed = False  # every call so far this turn failed: the reply mustn't say it worked
        failures: list[str] = []  # what those calls answered
        for round_no in range(MAX_TOOL_ROUNDS + 1):
            allow_tools = use_tools and round_no < MAX_TOOL_ROUNDS
            forced = force if round_no == 0 else None
            # A forced round is held back (not spoken or shown) until we know the model
            # actually called the tool: LM Studio's tool_choice="required" is only a
            # hint, and a skipped call means an answer made up from stale context.
            reply, expression, tool_calls, finish = self._stream_round(
                effort, speak_aloud, allow_tools, forced and forced.name, hold=bool(forced) or failed,
                said=said,
            )
            if failed and not forced and (tool_calls or self.last_written_call):
                # held back, and another call comes: what he says before it is said now
                before_it = self.last_written_prose if self.last_written_call else reply
                if quick_say.hides_failure(before_it, failures):
                    before_it = self.last_written_prose = ""
                    reply = "" if tool_calls else reply
                if before_it:
                    self._deliver(before_it, expression, speak_aloud)
            elif failed and not forced:
                if quick_say.hides_failure(reply, failures):
                    print(f"[said it worked, but it failed: {reply!r}] ", end="", flush=True)
                    reply, expression = quick_say.FAILED, "skeptical"
                if reply:
                    self._deliver(reply, expression, speak_aloud)
            again = False  # a written call it already made this turn
            written = self.last_written_call and not tool_calls and not forced
            # What it said before a written call: spoken already, so whatever replaces the call
            # below (a retry's answer, the skip line) is shown and kept after it (review)
            lead = self.last_written_prose if written else ""
            args = self._written_args(self.last_written_call, reply) if written else None
            if args is not None and _written_key(self.last_written_call, args) in made:
                again = True
            elif args is not None and allow_tools:
                # Its arguments are readable: make the call it meant to make. What it said
                # before the call (already spoken) stays, as with a real call
                tool_calls = self._run_written(self.last_written_call, args, reply, made)
                reply, lead = lead, ""
            elif written:
                name = self.last_written_call
                gave_up = retried or not allow_tools
                print(f"[model wrote {name}(...) as text; "
                      f"{'giving up' if gave_up else 'retrying it as a call'}] ", end="", flush=True)
                self.log.written_call(name=name, retried=not gave_up, ran=False, output=reply)
                if gave_up and any(n == name for n, _ in made):
                    again = True  # it did make that call this turn
                elif gave_up:
                    reply, expression = SKIPPED_FORCED_REPLY.get(name, TOOL_LOOP_FALLBACK), "skeptical"
                    self._deliver(reply, expression, speak_aloud)
                else:
                    retried = True
                    forced = ForcedCall(name, None)
                    said = f"{said} {lead}".strip()  # not said again
                    reply, expression, tool_calls, finish = self._stream_round(
                        effort, speak_aloud, allow_tools, name, hold=True, said=said)
            cut_off = bool(forced) and finish in ("length", "timeout")
            if cut_off:
                # Stopped before it finished: whatever it wrote is no call to run. Treated
                # as a skipped call, and what it wrote is logged to find out why it ran away
                output = "".join(c["function"]["arguments"] for c in tool_calls) or reply
                print(f"[{forced.name} round cut off: {finish}] ", end="", flush=True)
                self.log.forced_cut_off(name=forced.name, reason=finish, output=output)
                reply, tool_calls = "", []
            if (forced and not tool_calls and reply
                    and (args := self._written_args(forced.name, reply)) is not None):
                # Even forced, Gemma sometimes writes the call out as text (seen live 3/3 on
                # "Dummy's wrist servo is an MG996R now"): make it with what it wrote
                if _written_key(forced.name, args) in made:
                    again = True
                else:
                    tool_calls, reply = self._run_written(forced.name, args, reply, made), ""
            if again:
                print("[model wrote a call it already made as text; not made again] ",
                      end="", flush=True)
                reply, expression, tool_calls, forced = WRITTEN_AGAIN_REPLY, "neutral", [], None
                self._deliver(reply, expression, speak_aloud)
            # Every tool is offered (see _stream_round), so a call to another tool alone is a
            # skip too, and its calls aren't made: they'd double the action (music_dislike
            # already skips the song; the model's music_control next would skip another) or
            # contradict the skip line. The next round, or turn, can do anything else
            skipped = forced and not any(c["function"]["name"] == forced.name for c in tool_calls)
            if skipped and tool_calls:
                other = " ".join(f"{c['function']['name']}({c['function']['arguments']})"
                                 for c in tool_calls)
                print(f"[model called {other} instead of {forced.name}; not made] ", end="", flush=True)
                self.log.forced_cut_off(name=forced.name, reason="other_tool", output=other)
                tool_calls = []
            # code only read the line as a spec (live 16 Dec: a remark about fifi's v1): a model
            # that answers it as talk, twice, is likely right, and its first answer stands
            standing = (reply, expression) if skipped and forced.guess and not cut_off \
                and reply.strip() and not _CLAIMS_FILED.search(reply) else None
            if skipped and forced.fallback_args is None and allow_tools and not retried \
                    and not cut_off:  # a runaway isn't run twice, nor a retry retried
                # Offered every tool, LM Studio doesn't hold Gemma to "required": on "remember
                # i like this one" it wrote "I've added it" with no call, 19/50 in the mock-main
                # run (11% when only the forced tool was offered). Nothing to fall back on, so
                # the round is retried once offering only that tool: a cache miss, but only on
                # this rare retry, and the save isn't lost
                print(f"[model skipped {forced.name}; retrying with only that tool] ", end="", flush=True)
                retried = True
                reply, expression, tool_calls, finish = self._stream_round(
                    effort, speak_aloud, allow_tools, forced.name, hold=True, said=said, only=True)
                if finish in ("length", "timeout"):
                    tool_calls = []
                tool_calls = [c for c in tool_calls if c["function"]["name"] == forced.name]
                skipped = not tool_calls
            if skipped and standing:
                print(f"[model skipped {forced.name} again, a guess; its answer stands] ", end="", flush=True)
                (reply, expression), tool_calls = standing, []
            elif skipped and forced.fallback_args is None:
                print(f"[model skipped {forced.name}; nothing to fall back on] ", end="", flush=True)
                reply = SKIPPED_FORCED_REPLY.get(forced.name, TOOL_LOOP_FALLBACK)
                expression = "skeptical"
            elif skipped:
                print(f"[model skipped {forced.name}; calling it directly] ", end="", flush=True)
                reply, tool_calls = "", [self._synthetic_call(forced.name, forced.fallback_args)]
            pinned_from: dict[str, dict] = {}  # call id -> what the model had sent instead
            if forced and tool_calls and forced.pinned:
                tool_calls, pinned_from = self._pin(tool_calls, forced)
            if forced and reply:
                self._deliver(reply, expression, speak_aloud)

            shown = f"{lead} {reply}".strip()
            if tool_calls and allow_tools:
                if shown:
                    self._show(shown, expression)
                filler = ""  # what he heard while a slow tool ran
                self.status.set_phase("thinking")
                self.messages.append(
                    {"role": "assistant", "content": shown or None, "tool_calls": tool_calls}
                )
                for call in tool_calls:
                    name = call["function"]["name"]
                    print(f"[tool: {name}] ", end="", flush=True)
                    args = call["function"]["arguments"]
                    extra = {"pinned_from": pinned_from[call["id"]]} if call["id"] in pinned_from else {}
                    self.log.tool_call(call_id=call["id"], name=name, args=args, **extra)
                    if act:
                        quiet = speak_aloud and not (shown or said or filler)
                        result, line = self._run_aloud(name, args) if quiet else (self.run_tool(name, args), "")
                        filler = filler or line
                    else:
                        print("[not run: Appy started this turn] ", end="", flush=True)
                        result = NOT_ASKED_RESULT
                    self.log.tool_result(call_id=call["id"], name=name, result=result)
                    self.messages.append(
                        {"role": "tool", "tool_call_id": call["id"], "content": result}
                    )
                    if act:
                        self._notify_tool_result(name, result)
                results = [m["content"] for m in self.messages[-len(tool_calls):]]
                failed = act and all(_is_error(r) for r in results) and (round_no == 0 or failed)
                failures += results
                if act and len(tool_calls) == 1 and round_no == 0 and not shown and (
                        line := self._quick_line(tool_calls[0]["function"], results[0])):
                    expression = self.pinned_expression() or "neutral"
                    self._deliver(line, expression, speak_aloud)
                    print("\n")
                    self._show(line, expression)
                    self.messages.append({"role": "assistant", "content": line})
                    return
                if shown or filler:
                    self.messages[-1]["content"] += ALREADY_SAID_NOTE.format(said=shown or filler)
                    said = f"{said} {reply}".strip()
                continue  # Loop back so Appy speaks the tool result

            if tool_calls:
                print("[tool limit reached, ignoring further calls] ", end="")
                if not reply:
                    reply, expression = TOOL_LOOP_FALLBACK, "skeptical"
            if not reply and not said:
                reply, expression = EMPTY_REPLY_FALLBACK, "skeptical"
                self._deliver(reply, expression, speak_aloud)
            print("\n")
            shown = f"{lead} {reply}".strip()
            if shown:
                self._show(shown, expression)
                self.messages.append({"role": "assistant", "content": shown})
            elif said:  # all of it was a repeat: end the exchange on what he did say
                self.messages.append({"role": "assistant", "content": said})
            return

    def _run_aloud(self, name: str, args: str) -> tuple[str, str]:
        """The tool's result, and the line he heard while it ran ("": it was quick, or has none)."""
        try:
            after, line = (self.meanwhile and self.meanwhile(name)) or (0.0, "")
        except Exception as exc:
            print(f"[meanwhile] {type(exc).__name__}: {exc}")
            line = ""
        if not line:
            return self.run_tool(name, args), ""
        said, lock, done = [], threading.Lock(), threading.Event()

        def speak():
            with lock:  # never after the result, which has its own line
                if not done.is_set():
                    said.append(line)
                    self._fillers.append(line)
                    self._say(line)
        timer = threading.Timer(after, speak)
        timer.daemon = True
        if after:
            timer.start()
        else:
            speak()
        try:
            result = self.run_tool(name, args)
        finally:
            with lock:
                done.set()
            timer.cancel()
        return result, "".join(said)

    def _quick_line(self, call: dict, result: str) -> str | None:
        if self.quick_say is None or self._owes:  # the model has more to answer than this call
            return None
        try:
            return self.quick_say(call["name"], call["arguments"], result)
        except Exception as exc:  # the model says it, as before
            print(f"[quick] {type(exc).__name__}: {exc}")
            return None

    def _synthetic_call(self, name: str, args: dict) -> dict:
        self._synthetic_calls += 1
        return {
            "id": f"appy-{self._synthetic_calls}",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }

    def _written_args(self, name: str, text: str) -> dict | None:
        """The arguments of a call to `name` written out as text in `text`, if they're
        readable and fit the tool's schema (else the old fallback, retry or skip applies)."""
        params = next((t["function"].get("parameters") for t in self.tools
                       if t["function"]["name"] == name), None)
        return parse_written_call(text, name, params)

    def _run_written(self, name: str, args: dict, written: str,
                     made: set[tuple[str, str]]) -> list[dict]:
        """The call the model wrote out as text (`written`), as a call to make."""
        print(f"[model wrote {name}(...) as text; making the call] ", end="", flush=True)
        self.log.written_call(name=name, retried=False, ran=True, output=written)
        made.add(_written_key(name, args))
        return [self._synthetic_call(name, args)]

    @staticmethod
    def _pin(tool_calls: list, forced) -> tuple[list, dict]:
        """The round's calls with `forced.pinned` args put back (e.g. an add the model made a
        create) and its missing ones filled in, and {call id: the model's pinned args}. Only
        when the model made exactly one call to the forced tool and `forced.pins` it (about
        the same playlist); else, and for every other call, as the model made them."""
        mine = [c for c in tool_calls if c["function"]["name"] == forced.name]
        if len(mine) != 1:
            return tool_calls, {}
        call = mine[0]
        try:
            args = json.loads(call["function"]["arguments"] or "{}")
        except (TypeError, ValueError):
            args = None
        if not isinstance(args, dict):
            args = {}
        wrong = {k: args.get(k) for k in forced.pinned if args.get(k) != forced.fallback_args.get(k)}
        if not wrong or not forced.pins(args):
            return tool_calls, {}
        pinned = {k: forced.fallback_args[k] for k in forced.pinned if k in forced.fallback_args}
        print(f"[model called {forced.name} with {wrong}; using {pinned}] ", end="", flush=True)
        fixed = {**args, **pinned}
        for k, v in forced.fallback_args.items():
            if fixed.get(k) in (None, ""):
                fixed[k] = v
        new = {**call, "function": {**call["function"], "arguments": json.dumps(fixed)}}
        return [new if c is call else c for c in tool_calls], {call["id"]: wrong}

    def _deliver(self, reply: str, expression: str, speak_aloud: bool):
        """Print and speak text that was held back during streaming."""
        print(f"Appy [{expression}]: {reply}", end="", flush=True)
        self.status.set_phase("replying")
        if speak_aloud:
            chunker = SpeechChunker()
            for chunk in chunker.feed(reply):
                self._say(chunk)
            if tail := chunker.flush():
                self._say(tail)

    def _notify_tool_result(self, name: str, result: str):
        if not self.on_tool_result:
            return
        try:
            self.on_tool_result(name, result)
        except Exception as exc:
            print(f"[tool hook error] {type(exc).__name__}: {exc}")

    def _stream_round(
        self,
        effort: str,
        speak_aloud: bool,
        allow_tools: bool = True,
        force_tool: str | None = None,
        hold: bool = False,
        said: str = "",
        only: bool = False,
    ) -> tuple[str, str, list[dict], str | None]:
        """Stream one completion. Returns (stripped reply, expression, tool calls, finish
        reason). The finish reason is "length" when max_tokens cut it off, and "timeout"
        when a forced round's model went quiet (other rounds raise the timeout).

        Normally text is printed and spoken as it streams; with `hold` it's only
        collected, for the caller to `_deliver` (or drop). Sentences already in `said`
        (spoken earlier this turn) are neither spoken nor returned. `only`: offer just
        `force_tool` (the retry of a skipped forced call, see _run_rounds)."""
        # Every round offers every tool, forced or not: a different list is a different
        # prompt prefix, so LM Studio's cache misses and the whole ~6k-token prompt is read
        # again (QA 2026-12-09, 40 forced turns per arm: first token 5.5 -> 1.5 s, the forced
        # tool still called 40/40). LM Studio rejects tool_choice naming a function (HTTP
        # 400), so a forced round only requires a call; _run_rounds treats a call to another
        # tool as a skip of the forced one.
        tools = self.tools
        if only and force_tool:
            tools = [t for t in tools if t["function"]["name"] == force_tool]
        request = dict(
            model=self.model,
            messages=self.request_messages(),
            tools=tools,
            temperature=self.temperature,
            presence_penalty=0.3,
            reasoning_effort=effort,
            stream=True,
            timeout=openai.Timeout(FIRST_WORD_S, connect=MODEL_CONNECT_S),
            stream_options={"include_usage": True},
            max_tokens=(FORCED_MAX_TOKENS if force_tool else REPLY_MAX_TOKENS)
            + (0 if effort == "none" else REASONING_HEADROOM),
        )
        if not allow_tools:
            request["tool_choice"] = "none"
        elif force_tool:
            request["tool_choice"] = "required"
        # With tool_choice "none" the server leaves the schemas out of the prompt (LM Studio:
        # 26 tokens instead of 1175), so they aren't counted as sent; context_tokens() adds
        # them back, and such a prompt doesn't teach the ratio (it's mostly schemas' JSON)
        sending = estimate_tokens(self.request_messages()) + (estimate_tokens(tools) if allow_tools else 0)

        hidden = HiddenChannelFilter()  # before the tag parser: the tag can follow it
        tags = ExpressionTagParser()
        chunker = SpeechChunker()
        tool_calls: dict[int, dict] = {}
        reply = ""
        misfiled, content_seen = "", False  # reasoning_content with reasoning off (below)
        self.last_written_call = None
        self.last_written_prose = ""  # what was said before a written call, after a line of talk
        # the start of a line of an unheld reply, until it's clear it isn't a call
        # (a forced round's is the caller's to judge; one held after a failed call is looked at too)
        unread = hold and bool(force_tool)
        probe, started = "", unread
        talked = False  # a sentence of this reply was said

        def gate(text: str):
            """A line that starts like a call (`desk_add(`, Gemma's own `desk_add{`, or
            loosely: `desk agenda`, see tools.written_call_start) is a call written out as
            text (the model sometimes does that): it and all after it are collected, never
            printed or spoken. Any line can be one: live 20 Dec, "I'll get something going
            for you, sir.⏎⏎play_music kind:vibe query:chill" was shown as is."""
            nonlocal reply, probe, started
            while text:
                if self.last_written_call:
                    reply += text
                    return
                if started:
                    end = -1 if unread else text.find("\n")
                    if end < 0:
                        return on_text(text)
                    on_text(text[:end + 1])
                    text, started = text[end + 1:], False  # the next line may be a call
                    continue
                probe, text = probe + text, ""
                head = call_head(probe)
                if not head:
                    return
                hit = written_call_start(head, tools)
                if hit:
                    written(hit, head)
                elif hit is False:
                    started, text, probe = True, probe, ""

        def call_head(line: str) -> str:
            """The start of a line as a call would start: an expression tag before it aside
            ("[neutral] play_music …"); "" while that tag is still coming."""
            head = line.lstrip()
            if _PARTIAL_TAG.fullmatch(head):
                return ""
            return _LINE_TAG.sub("", head, count=1)

        def written(name: str, head: str):
            """A written call starts at `head`: it and all after it are the call, and what
            was said before it (already spoken, unless said earlier this turn) is kept."""
            nonlocal reply
            self.last_written_call = name
            self.last_written_prose = drop_repeats(reply.strip(), said)
            reply = head

        def spoken(chunk: str) -> str:
            """What of a finished sentence is said aloud: the same as the reply below keeps."""
            nonlocal talked
            chunk = drop_repeats(chunk, said)
            if talked and is_empty_promise(chunk):
                return ""
            talked = talked or bool(chunk)
            return chunk

        def on_text(text: str):
            nonlocal reply
            if not reply:
                text = text.lstrip()
                if not text:
                    return
                if hold:
                    reply += text
                    return
                print(f"Appy [{tags.expression}]: ", end="", flush=True)
                self.status.set_phase("replying")
            if hold:
                reply += text
                return
            print(text, end="", flush=True)
            reply += text
            if speak_aloud:
                for chunk in chunker.feed(text):
                    if chunk := spoken(chunk):
                        self._say(chunk)

        finish = None
        try:
            for chunk in until_cut(lambda: self.client.chat.completions.create(**request), self.cut):
                usage = getattr(chunk, "usage", None)
                if usage:
                    with self._count_lock:
                        self.last_usage, self._sent_estimate = usage.prompt_tokens, sending
                        if allow_tools:
                            self._learn_ratio(usage.prompt_tokens, sending)
                if not chunk.choices:
                    continue  # the usage chunk has no choices
                finish = getattr(chunk.choices[0], "finish_reason", None) or finish
                delta = chunk.choices[0].delta
                if delta.tool_calls:
                    _accumulate_tool_calls(tool_calls, delta.tool_calls)
                if delta.content:
                    content_seen = True
                    text = tags.feed(hidden.feed(delta.content))
                    if text:
                        gate(text)
                elif effort == "none" and (thought := getattr(delta, "reasoning_content", None)):
                    misfiled += thought
        except openai.APITimeoutError:
            if not force_tool:
                raise
            finish = "timeout"  # the caller falls back as for a skipped call
        except CutOff as cut:
            self._face = tags.expression
            cut.text = "" if hold else (self.last_written_prose if self.last_written_call else reply).strip()
            raise

        if misfiled.strip() and not content_seen and not tool_calls:
            # With reasoning off there's no thinking to file: live (12 Dec, after a tool result)
            # Gemma opened with a broken channel marker ("ekthought", "ekle") and LM Studio filed
            # the whole answer as reasoning_content, leaving content empty ("lost my train of
            # thought" instead of the answer, 4 of 6). That text is the answer
            print("[the answer came as reasoning; said as the answer] ", end="", flush=True)
            text = tags.feed(hidden.feed(_BROKEN_MARKER.sub("", misfiled, count=1)))
            if text:
                gate(text)

        # A very short reply may still be held back waiting for a closing "]"
        leftover = tags.feed(hidden.flush()) + tags.flush()
        if leftover:
            gate(leftover)
        if not started and not self.last_written_call and probe.strip():
            # a short reply that was only waiting to see if it was a call: the end of the
            # reply ends its last word ("desk agenda" is a whole call)
            head = call_head(probe)
            if head and (hit := written_call_start(head + "\n", tools)):
                written(hit, head)  # review: the talk before it was lost here
            else:
                started = True
                on_text(probe)

        tail = spoken(chunker.flush())
        if speak_aloud and tail:
            self._say(tail)

        expression = self.pinned_expression() or tags.expression
        calls = [tool_calls[i] for i in sorted(tool_calls)]
        if self.last_written_call and calls:
            reply = self.last_written_prose  # a real call came too: the written one is never shown
        return drop_promises(drop_repeats(reply.strip(), said)), expression, calls, finish


# An expression tag that starts a later line of a reply (the tag parser takes only the first),
# whole or still coming
_LINE_TAG = re.compile(r"\[[a-z]+\]\s*")
_PARTIAL_TAG = re.compile(r"\[[a-z]*")


# The broken start of Gemma's thinking channel that sends an answer to reasoning_content
# ("ekthought", "ekle", "ek<tool_call|>", "ekosystem:" seen live): up to the answer's expression
# tag when it has one, else that first word
_BROKEN_MARKER = re.compile(r"^\s*(?:ek[^\[]{0,40}?(?=\[[a-z]+\])|(?:ek\S*|thought)(?=\s|\[))\s*")


def _written_key(name: str, args: dict) -> tuple[str, str]:
    """A written call, for telling whether it was already made this turn."""
    return name, json.dumps(args, sort_keys=True)
