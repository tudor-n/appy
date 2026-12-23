"""His answer to a loose-end question (Appy 4.4 PR 4).

Appy asks about one loose end at a time (a quiet-moment opener, presence/turns.opener_turn
"loose_end"), as a question that can close it: "partner, not secretary" (Tudor, 12 Dec). His
first answer within REPLY_S is read here:
- "drop it": dismissed on the Mac in code, so it's never asked again; a task gets a hint to
  remove it.
- "done", "fixed", "sorted": a hint naming the thing, so the model ticks the task off or adds
  a short journal line with the desk tools it already has.
- "not yet", or anything else: nothing here; still open, it can come up again once its
  rest is over (presence.topics.Answered).
See docs/superpowers/specs/2026-12-12-proactivity-design.md, "PR 4".
"""
import re
import threading
import time
from typing import Callable, Optional

REPLY_S = 180.0  # his answer comes within this of the question, or it wasn't an answer

# 4.4 PR 4 review: "don't forget it" deleted the task, "it's done for today" got a "close it"
# hint. So "not now" is read first, a drop has to be (nearly) the whole reply, and the hints
# only point: the model acts only if his words say so.
_NOT_YET = re.compile(r"\b(not (yet|really|done|fixed|sorted|now)|still|haven'?t|hasn'?t|"
                      r"working on it|nope|on the list|keep it|leave it|later|right now|"
                      r"don'?t (forget|drop|remove|delete|scrap)|do not|for (today|now|the day|"
                      r"tonight)|with (this|it|that) for|no way|yeah,? no)\b", re.I)
_DROP = re.compile(r"\b(drop it|scrap it|remove it|delete it|get rid of it|forget (about )?it|"
                   r"(it )?doesn'?t matter( anymore)?|not worth it)\b", re.I)
# what may stand around a drop phrase; any other word is another request ("forget it, play
# music"): not a drop
_DROP_FILLER = {"eh", "nah", "yeah", "just", "please", "sir", "boss", "appy", "honestly",
                "anymore", "for", "good", "that", "one", "the", "thing", "oh", "ok", "okay",
                "so", "well", "really", "man", "already", "it's", "its", "and", "you", "can",
                "go", "ahead", "whole", "idea"}
_DONE = re.compile(r"\b(done|fixed|sorted|solved|works( now)?|finished|handled|took care|"
                   r"resolved|reprinted|built)\b", re.I)
_YES = re.compile(r"^\W*(yes|yeah|yep|yup|it did)\b", re.I)
_OTHER_ASK = re.compile(r"\b(what|when|where|how|play|turn|set|put|open|show)\b", re.I)


def _is_drop(text: str) -> bool:
    found = _DROP.search(text)
    if not found:
        return False
    rest = re.sub(r"[^\w' ]", " ", _DROP.sub(" ", text)).lower().split()
    return all(word in _DROP_FILLER for word in rest)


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
        if _NOT_YET.search(text):
            return ""
        if _is_drop(text):
            self._mark(thread, "dismiss")
            if task:
                return (f"[He wants the loose end you just asked about dropped: {where}. If he "
                        f"clearly wants the task gone, call desk now (action delete, id {task}) "
                        "and say you removed it; if not, leave the desk alone. Don't bring it "
                        "up again.]")
            return "[He dropped it: don't bring it up again.]"
        short = len(text.split()) <= 4
        said_done = _DONE.search(text) and not _OTHER_ASK.search(text)
        said_yes = thread.get("status") == "maybe_done" and short and _YES.search(text)
        if said_done or said_yes:
            if task:
                # live 12 Dec: "Only if...; otherwise just reply" got "I'll mark it done" with
                # no call, 3 of 3: the call comes first, the condition stays
                return (f"[His reply may answer the loose end you just asked about: {where}. If "
                        f"it says the task is finished, call desk now (action done, id {task}) "
                        "before you reply. If it doesn't, leave the desk alone.]")
            return (f"[His reply may answer the loose end you just asked about: {where}. If it "
                    f"says it's sorted, call desk_add now (kind journal, project "
                    f"{thread['project']}, a short line saying so) before you reply. If it "
                    "doesn't, leave the desk alone.]")
        return ""

    def _mark(self, thread: dict, action: str) -> None:
        try:
            self._client.thread(thread["id"], action)
        except Exception as exc:  # the Mac being down never breaks his turn
            print(f"[loose ends] couldn't mark {thread.get('id')} {action}: {exc}")


def _task_id(thread: dict) -> Optional[str]:
    source = thread.get("source") or ""
    return source[5:] if source.startswith("task:") else None
