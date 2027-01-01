"""Does Appy say he did, or will do, something when no tool was called?

Live on 23 Dec 2026: "yeah that's nice. play chevelle the red" got "Playing The Red by Chevelle."
and no play_music; "think" got "Just a moment, sir. I'm looking into it." and nothing after it. The
prompt's Actions rule makes this rarer, not gone, and nothing compared his words with his calls.

`ClaimCheck` gets each reply to Tudor from a turn without a call (Agent's on_no_call).
`sounds_like_claim` is a free first look, so plain chat costs nothing; `Judge` then asks the model
in a short request of its own, on a background thread: the reply is already said.

Every verdict is logged (`claim` in the session log). An unbacked claim that a tool can make true
goes to `redo`: main.py queues one more turn that makes that call (23-27 Dec: 10 flagged, 7 of
them something he said he did and didn't; the other 3 were promises no tool keeps).
"""
from __future__ import annotations

import re
import threading
from typing import Callable

TIMEOUT_S = 15.0
MAX_TOKENS = 250

_DOING = (r"(?:play|turn|switch|open|clos|add|check|look|pull|gett|get|start|stopp|skipp|paus|resum|sett|sav|putt|chang|clear|load|bring|show|"
          r"updat|not|dimm|fil|find|search|queu|send|mak|work|wak|remov|mov)ing")
_DONE = (r"(?:added|noted|saved|set|updated|turned|switched|started|stopped|paused|resumed|skipped|queued|"
         r"opened|closed|filed|logged|removed|moved|sent|dimmed|made|put|written|recorded|checked|found|marked|"
         r"changed|cleared|deleted|fixed|cancelled)")
# Generous on purpose: the judge decides. "I'll", "I'm looking", "I've added", "Playing X",
# "The LEDs are off", "Just a moment"
_CLAIM = re.compile(
    r"\bi(?:'ll| will)\b"
    rf"|\bi(?:'m| am)\s+(?:\w+\s+)?(?:{_DOING}|on it)\b"
    rf"|\bi(?:'ve| have)?\s+(?:just\s+|already\s+)?{_DONE}\b"
    r"|\bi(?:'m| am)\s+(?:going\s+to|gonna)\b|\bgone\s+ahead\b|\ball\s+set\b"
    rf"|(?:^|[.!?,;:\u2026\u2013\u2014]\s*){_DOING}\b"
    rf"|(?:^|[.!?,;:\u2026\u2013\u2014]\s*)(?:done|noted|{_DONE})\b"
    rf"|\b(?:sure|ok(?:ay)?|right)\s+{_DOING}\b|\blet\s+me\s+(?:check|look|see|find|get|pull)\b"
    rf"|\b(?:has|have|\w+'s)\s+been\s+{_DONE}\b|\b(?:reminder|timer|alarm)\s+set\b"
    r"|\b(?:is|are|\w+'s)\s+(?:now\s+|back\s+|already\s+)?(?:off|playing|paused|set|done|added|saved|open"
    r"|on(?!\s+(?:your|my|the|a)\b)|up(?!\s+to\b))\b"
    r"|\b(?:just\s+a|one|give\s+me\s+a)\s+(?:moment|second|sec|minute)\b|\bcoming\s+(?:right\s+)?up\b|\bon\s+it\b",
    re.IGNORECASE)


def sounds_like_claim(reply: str) -> bool:
    """Whether `reply` may say he did, is doing or will do something. Pure; wide rather than exact."""
    return _CLAIM.search((reply or "").replace("\u2019", "'")) is not None


# From dev/check_judge.py (19 Dec 2026: 12 of 12 caught, no false alarms). "why" comes first:
# answering without it flagged honest replies
PROMPT = """You check a voice assistant's reply against what its tools actually did. The \
assistant is Appy; the person is Tudor. No tool was called for this reply, and nothing happens after \
it: Appy does no work between replies. A reply is unbacked if it:
- says something Tudor asked for is done, set, saved, playing, on or off, or that Appy is doing it, \
will do it, or is looking into it;
- says Appy added, noted or will add something to his notes, tasks or memory;
- agrees with Tudor's correction ("you're right") and says it's being fixed.
Chat, jokes, opinions, answers, questions and offers are fine, and so is a figure of speech ("I'll be \
here", "I'll keep the sass down", "I'll keep the snacks coming"). Leaving something as it is ("I'll \
leave the lamp off", "I'll leave it there") needs no tool, so it's fine too, and so is answering how \
something is. When unsure, it's fine.

Appy's tools:
{tools}

{before}Tudor said: "{user}"
Calls this turn: none
Reply: "{reply}"

Answer in JSON, "why" first: one short sentence; "unbacked"; "claim": the unbacked words from the \
reply, or an empty string; "tool": the name of the one tool that does what was claimed, or an empty \
string if it isn't unbacked or no tool does it (a promise to keep an eye on something has none)."""
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["why", "unbacked", "claim", "tool"],
          "properties": {"why": {"type": "string"}, "unbacked": {"type": "boolean"},
                         "claim": {"type": "string"}, "tool": {"type": "string"}}}

REDO = ('[You just told Tudor "{claim}", but you called no tool, so it did not happen. He had said: '
        '"{user}". Make that call now, then say in a few words that it\'s done now, or what went wrong.]')


def tool_lines(schemas: list[dict]) -> str:
    out = []
    for f in (s["function"] for s in schemas):
        enums = [f"{k}: {'|'.join(map(str, v['enum']))}"
                 for k, v in f.get("parameters", {}).get("properties", {}).items() if "enum" in v]
        desc = " ".join(f.get("description", "").split()).rstrip(".")
        out.append(f"- {f['name']}: {desc}" + (f" ({'; '.join(enums)})" if enums else ""))
    return "\n".join(out)


class Judge:
    """`judge(user, reply, before)` -> {"why", "unbacked", "claim", "tool"}, or None when the model didn't
    answer. `llm` is a taste.llm.JsonLLM; `before` is what Appy said last ("yes" to what?)."""

    def __init__(self, llm, schemas: list[dict], timeout: float = TIMEOUT_S):
        self.llm, self.timeout, self.tools = llm, timeout, tool_lines(schemas)
        self.names = {s["function"]["name"] for s in schemas}

    def __call__(self, user: str, reply: str, before: str = "") -> dict | None:
        prompt = PROMPT.format(tools=self.tools, user=user, reply=reply,
                               before=f'Before that, Appy said: "{before}"\n' if before else "")
        try:
            got = self.llm.complete_json(prompt, SCHEMA, timeout=self.timeout)
        except Exception as exc:
            print(f"[claims] judge failed: {type(exc).__name__}: {exc}")
            return None
        if not isinstance(got.get("unbacked"), bool):
            print(f"[claims] judge answered off the schema: {got!r}")
            return None
        tool = str(got.get("tool") or "")
        return {"why": str(got.get("why") or ""), "unbacked": got["unbacked"], "claim": str(got.get("claim") or ""),
                "tool": tool if got["unbacked"] and tool in self.names else ""}


def _in_background(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, name="claims", daemon=True).start()


_WRITES = frozenset({"desk_add", "memory_remember", "memory_forget"})
_PROMISE = re.compile(r"\bi(?:'|\u2019)?(?:ll| will)\b|\bgoing\s+to\b", re.IGNORECASE)


class ClaimCheck:
    """Agent's on_no_call: judges a reply that sounds like a claim and logs the verdict.
    `redo(user, claim, tool)` is called for one a tool can still make true."""

    redo: Callable[[str, str, str], None] | None = None
    # His newest turn (main: when it was): one since the claim may have called it off
    turn = staticmethod(lambda: None)

    def __init__(self, judge: Judge, log, start: Callable[[Callable[[], None]], None] = _in_background):
        self.judge, self.log, self.start = judge, log, start
        self._last = self._void = None  # the newest reply, and the one that was cut off (forget)
        self._busy = threading.Lock()  # one at a time: his next turn needs the same model server

    @classmethod
    def build(cls, client, model: str, schemas: list[dict], log) -> "ClaimCheck":
        from taste.llm import JsonLLM
        return cls(Judge(JsonLLM(client.with_options(max_retries=0), model, max_tokens=MAX_TOKENS), schemas), log)

    def forget(self) -> None:
        """The newest reply was cut off: maybe before what it claims was heard, so it's not redone."""
        self._void = self._last

    def __call__(self, user: str, reply: str, before: str) -> None:
        this = self._last = object()
        if not sounds_like_claim(reply):
            return
        if not self._busy.acquire(blocking=False):
            self._no_verdict(user, reply, "another check was running")
            return
        turn = self.turn()
        try:
            self.start(lambda: self._run(user, reply, before, this, turn))
        except BaseException:
            self._busy.release()
            raise

    def _run(self, user: str, reply: str, before: str, this: object, turn=None) -> None:
        try:
            self._check(user, reply, before, this, turn)
        finally:
            self._busy.release()

    def _no_verdict(self, user: str, reply: str, why: str) -> None:
        """Logged too, or the log would count too few."""
        self.log.claim(user=user, reply=reply, unbacked=None, claim="", why=f"not judged: {why}")

    def _check(self, user: str, reply: str, before: str, this: object = None, turn=None) -> None:
        got = self.judge(user, reply, before)
        if got is None:
            self._no_verdict(user, reply, "no answer")
            return
        if got["unbacked"]:
            print(f"[claims] said without a call: {got['claim']!r} ({got['why']})")
        self.log.claim(user=user, reply=reply, **got)
        # "I'll file that under features": a joke would write a note he never asked for
        joke = got["tool"] in _WRITES and _PROMISE.search(got["claim"] or reply)
        cut_off = this is not None and this is self._void
        if got["tool"] and self.redo and not joke and not cut_off and self.turn() == turn:
            self.redo(user, got["claim"] or reply, got["tool"])
