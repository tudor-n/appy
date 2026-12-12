"""His answer to a loose-end question (Appy 4.4 PR 4).

Appy asks about one loose end at a time (a quiet-moment opener, presence/turns.opener_turn
"loose_end"), as a question that can close it: "partner, not secretary" (Tudor, 12 Dec). His
first answer within REPLY_S is read here:
- "drop it": dismissed on the Mac in code, so it's never asked again; a task gets a hint to
  remove it.
- "done", "fixed", "sorted": a hint naming the thing, so the model ticks the task off or adds
  a short journal line with the desk tools it already has.
- "not yet", or anything else: nothing; it comes up again after its cooldown.
See docs/superpowers/specs/2026-12-12-proactivity-design.md, "PR 4".
"""
import re
import threading
import time
from typing import Callable, Optional

REPLY_S = 180.0  # his answer comes within this of the question, or it wasn't an answer

_DROP = re.compile(r"\b(drop it|forget (about )?it|doesn'?t matter|not worth it|scrap it|"
                   r"remove it|never mind (it|that))\b", re.I)
_NOT_YET = re.compile(r"\b(not (yet|really|done|fixed|sorted)|still|haven'?t|hasn'?t|"
                      r"working on it|nope|on the list)\b", re.I)
_DONE = re.compile(r"\b(done|fixed|sorted|solved|works( now)?|finished|handled|took care|"
                   r"resolved|reprinted|built)\b", re.I)
_YES = re.compile(r"^\W*(yes|yeah|yep|yup|it did|mostly)\b", re.I)


class LooseEnds:
    def __init__(self, client, clock: Callable[[], float] = time.monotonic):
        self._client, self._clock = client, clock
        self._asked: Optional[tuple] = None  # (thread, when)
        self._lock = threading.Lock()

    def said(self, thread: dict) -> None:
        """Appy just asked about `thread` (one of the Mac's /desk/threads)."""
        with self._lock:
            self._asked = (thread, self._clock())
        self._mark(thread, "asked")

    def replied(self, text: str) -> str:
        """The hint for his turn, if it answers the loose end just asked about; "" if not."""
        with self._lock:
            asked, self._asked = self._asked, None
        if not asked or self._clock() - asked[1] > REPLY_S:
            return ""
        thread = asked[0]
        task = _task_id(thread)
        where = f"task {task} '{thread['line']}' in {thread['project']}" if task else \
            f"'{thread['line']}' from his {thread['project']} {thread['source']}"
        if _DROP.search(text):
            self._mark(thread, "dismiss")
            if task:
                return (f"[He wants that loose end dropped: {where}. Remove it with the desk "
                        "tool, and don't bring it up again.]")
            return "[He dropped it: don't bring it up again.]"
        if _NOT_YET.search(text):
            return ""
        if _DONE.search(text) or (thread.get("status") == "maybe_done" and _YES.search(text)):
            if task:
                return (f"[His answer is about the loose end you just asked: {where}. If he "
                        "says it's done, tick it off with the desk tool.]")
            return (f"[His answer is about the loose end you just asked: {where}. If he says "
                    "it's sorted, add a short journal line saying so with desk_add.]")
        return ""

    def _mark(self, thread: dict, action: str) -> None:
        try:
            self._client.thread(thread["id"], action)
        except Exception as exc:  # the Mac being down never breaks his turn
            print(f"[loose ends] couldn't mark {thread.get('id')} {action}: {exc}")


def _task_id(thread: dict) -> Optional[str]:
    source = thread.get("source") or ""
    return source[5:] if source.startswith("task:") else None
