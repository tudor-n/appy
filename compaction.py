"""Keep a long session inside the model's context by folding older turns into a summary.

After compaction the history is:
    [system, user: SUMMARY_PREFIX + summary, assistant: SUMMARY_ACK, ...recent turns]
The system prompt is never touched (its KV cache stays valid), the recent tail always
starts at a user message (so a tool call is never split from its results), and the next
compaction edits the previous summary instead of summarising a summary.
"""
import json
import math
import re
from pathlib import Path

from appy_memory.hangup import Cancelled

COMPACT_AT = 16000
# Must match the context length the model is loaded with (the Mac's ~/start-mind.sh)
CONTEXT_TOKENS = 24576
# Room a single turn needs: ~2k of user message and tool results, plus a reply with its
# thinking (agent.REPLY_MAX_TOKENS + agent.REASONING_HEADROOM). If a failed summary leaves
# the session closer than this to the context limit, the older turns are dropped without
# a summary instead of retried.
TURN_RESERVE = 6500
TAIL_BUDGET = 3500
SUMMARY_MAX = 700
TOOL_RESULT_CHARS = 200
# What prune_old_tool_outputs leaves in place of an old tool result
PRUNED_TOOL_OUTPUT = "[pruned]"
# Start of agent.ALREADY_SAID_NOTE, an instruction appended to tool results; the
# summariser doesn't need it (tests keep the two in sync)
ALREADY_SAID_START = "\n\n(You already told the user"

# The tag main.py puts at the start of each user message (tools.turn_stamp), e.g.
# "[10:32 PM · FOCUS] ". Appy's mode lives in tools and every message carries the
# current one, so the summariser never sees it: a summary saying "Appy is in focus mode"
# would go stale after a switch (tests keep this in sync with turn_stamp).
TURN_STAMP = re.compile(r"^\[\d{1,2}:\d{2} [AP]M(?: \u00b7 [^\]\u00b7]+)*\] ")
# Tools whose calls and results stay out of the summary for the same reason
MODE_TOOLS = frozenset({"set_mode"})

# Turns Appy starts on its own (presence hellos, byes, remarks, breaks, printer news: see
# presence/turns.py) put Appy's own prompt where the user message goes, tagged like this
# after the stamp and any memory notes. It isn't something Tudor said: summarised, it
# became his GOAL ("Tudor is settling in at the desk", 9/10 compactions, QA 2026-12-09).
# So it's left out and only marked, as the consolidator does (appy_memory/transcript.py);
# what Appy said back is kept, so he still knows he said it (tests keep this in sync with
# presence/turns.py).
PRESENCE_TAG = "[presence] "
# every self-started prompt's tag: the tablet's measurement-request turn (tablet/voice.py
# request_turn) is one too. (The memory log leaves these turns out by their log source.)
SELF_STARTED_TAGS = (PRESENCE_TAG, "[tablet] ")
PRESENCE_LINE = "(Appy spoke up on its own; Tudor said nothing)"
# Start of the greeting seed (PR #47), a hint for Appy's hello appended to Tudor's first
# message as its own last paragraph. He didn't say it, so it stays out of GOAL and FACTS.
GREETING_SEED_START = "\n\n[For your greeting"

SUMMARY_PREFIX = "[Earlier in this session — summary]\n"
SUMMARY_ACK = "Got it."
SUMMARY_TEMPLATE = """\
Update the session summary. Keep it under 250 words. Use exactly these sections; omit empty ones.
GOAL: what the user is trying to do right now, from what he said (not from what Appy said on its own)
DECISIONS: choices already made
FACTS: things the user stated that matter later (names, numbers, preferences). Leave out live data that goes stale, like weather or the time.
OPEN: unresolved questions / pending tasks
PROMISES: anything Appy said it would do
STATE: where we left off
Leave out Appy's mode (focus or banter): every message already says which one is current.
Previous summary:
{previous}
New conversation to fold in:
{conversation}"""


def estimate_tokens(obj) -> int:
    """Rough, conservative token count for any JSON-serialisable value."""
    return math.ceil(len(json.dumps(obj, ensure_ascii=False)) / 3.2)


def _summary_pair(summary: str) -> list[dict]:
    return [
        {"role": "user", "content": SUMMARY_PREFIX + summary},
        {"role": "assistant", "content": SUMMARY_ACK},
    ]


def split(
    messages: list[dict], tail_budget: int
) -> tuple[str | None, list[dict], list[dict]] | None:
    """Split the history into (previous summary, middle to fold, tail to keep).

    Returns None when there is nothing to fold.
    """
    body = 1
    previous = None
    if (
        len(messages) >= 3
        and messages[1].get("role") == "user"
        and str(messages[1].get("content") or "").startswith(SUMMARY_PREFIX)
        and messages[2].get("role") == "assistant"
        and messages[2].get("content") == SUMMARY_ACK
    ):
        previous = messages[1]["content"][len(SUMMARY_PREFIX):]
        body = 3

    # Earliest message that still fits the budget, counting back from the end
    start, used = len(messages), 0
    for i in range(len(messages) - 1, body - 1, -1):
        used += estimate_tokens(messages[i])
        if used > tail_budget:
            break
        start = i

    # The tail starts at a user message, and always holds at least the whole last turn
    start = min(start, len(messages) - 1)
    while start >= body and messages[start].get("role") != "user":
        start -= 1
    if start <= body:
        return None
    return previous, messages[body:start], messages[start:]


def _without_greeting_seed(text: str) -> str:
    """The user message without a trailing greeting seed paragraph."""
    at = text.rfind(GREETING_SEED_START)
    if at >= 0 and text.endswith("]"):
        return text[:at]
    return text


def _is_presence_prompt(text: str) -> bool:
    """Is this user message (stamp already removed) a self-started turn's prompt? The
    turn's own text is the last paragraph (agent.run_turn: notes, attached notes, then the
    text), so only that one counts: a memory note quoting a prompt, or Tudor pasting one
    above his question, is still something he said."""
    return text.rsplit("\n\n", 1)[-1].startswith(SELF_STARTED_TAGS)


def render(messages: list[dict]) -> str:
    """Plain-text transcript for the summariser, with tool output cut short,
    placeholders for pruned tool output left out, and Appy's own prompts for turns he
    started himself (presence, the tablet's requests) replaced by a marker."""
    lines = []
    hidden_calls = set()  # ids of MODE_TOOLS calls, so their results are skipped too
    for msg in messages:
        role, content = msg.get("role"), msg.get("content")
        if role == "user" and content:
            text = _without_greeting_seed(TURN_STAMP.sub("", str(content), count=1))
            if _is_presence_prompt(text):
                # only the prompt (the last paragraph) goes: notes in front of it (a note
                # typed on the tablet, memory changes) are kept
                front = text.rpartition("\n\n")[0]
                if front.strip():
                    lines.append(f"User: {front}")
                lines.append(PRESENCE_LINE)
            else:
                lines.append(f"User: {text}")
        elif role == "assistant":
            if content:
                lines.append(f"Appy: {content}")
            for call in msg.get("tool_calls") or ():
                fn = call["function"]
                if fn["name"] in MODE_TOOLS:
                    hidden_calls.add(call.get("id"))
                    continue
                lines.append(f"Appy called {fn['name']}({fn['arguments']})")
        elif role == "tool" and msg.get("tool_call_id") in hidden_calls:
            continue
        elif role == "tool" and content and content != PRUNED_TOOL_OUTPUT:
            result = content.split(ALREADY_SAID_START, 1)[0]
            lines.append("Tool: " + " ".join(result.split())[:TOOL_RESULT_CHARS])
    return "\n".join(lines)


def _dump(path: Path, prompt: str, outcome: str, folded: int, kept: int) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"# {folded} messages folded, {kept} kept verbatim\n\n"
            f"=== PROMPT SENT TO THE MODEL ===\n{prompt}\n\n"
            f"=== SUMMARY RETURNED ===\n{outcome}\n",
            encoding="utf-8",
        )
    except Exception as exc:
        print(f"[compaction dump failed] {type(exc).__name__}: {exc}")


def compact(
    client,
    model: str,
    messages: list[dict],
    tail_budget: int = TAIL_BUDGET,
    summary_max: int = SUMMARY_MAX,
    drop_on_failure: bool = False,
    dump_path: Path | None = None,
    ask=None,
) -> str | None:
    """Fold older turns into the session summary, rebuilding `messages` in place.

    Returns the new summary, or None if nothing was folded or summarising failed. On
    failure the history is left as it was so the next turn can retry, unless
    `drop_on_failure`: then the older turns are dropped anyway (keeping any previous
    summary), so the conversation still shrinks and stays valid.

    `dump_path`, if given, gets the exact prompt sent and what came back, for checking
    what the summariser actually sees. `ask(body)`, if given, makes the request instead of
    `client` (quiet_model.py); what it raises to give up (Cancelled) passes through.
    """
    parts = split(messages, tail_budget)
    if parts is None:
        return None
    previous, middle, tail = parts

    prompt = SUMMARY_TEMPLATE.format(previous=previous or "none", conversation=render(middle))
    body = {"messages": [{"role": "user", "content": prompt}], "temperature": 0.2,
            "reasoning_effort": "none", "max_tokens": summary_max + 100}
    try:
        if ask:
            summary = ask(body)
        else:
            response = client.chat.completions.create(model=model, **body)
            summary = (response.choices[0].message.content or "").strip()
    except Cancelled:
        raise
    except Exception as exc:
        print(f"[compaction failed] {type(exc).__name__}: {exc}")
        summary = ""
        outcome = f"(failed: {type(exc).__name__}: {exc})"
    else:
        outcome = summary or "(blank summary)"
    if dump_path:
        _dump(dump_path, prompt, outcome, len(middle), len(tail))

    if summary:
        messages[1:] = _summary_pair(summary) + tail
        return summary
    if drop_on_failure:
        messages[1:] = (_summary_pair(previous) if previous else []) + tail
    return None
