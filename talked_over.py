"""Tudor talks over Appy: he pauses at once, and the words decide what comes of it.

The ear's detector signals that it's Tudor's voice (Ear.on_over_him, `over_him` here) and Appy's voice
stops mid-word. When that utterance has been transcribed and sorted, it's one of:

- HIM, a line for him: the rest of his reply is dropped (`cut`, which the agent looks at too, for what
  the model is still writing) and the line is the next turn;
- HUSH, only a "stop" or "shh": he's quiet, and doesn't answer it (`is_hush`);
  One after a line that cut him off, before that line's turn begins ("never mind"), takes the line back;
- OTHERS, or nothing at all (noise, his own voice, a lyric, a line for a robot): he goes on from where
  he was.

No word from the ear within GIVE_UP_S of the talking, or a pause of MAX_PAUSE_S: he goes on too. That
is looked at by the thread that's being held (Speaker.on_held), so no other one dying can leave him
silent. Without the signal none of this happens.

Unless APPY_TALK_OVER=all, all that is off and only stop words count (`only_stop`): no signal pauses him, what
else is heard over him is thrown away (main.sort_heard), and a HUSH ends his turn once it's been
transcribed. His own voice passed for Tudor's too often, and then he answered himself, over and over.

A bare "stop" while he talks is for his voice: the robots have had it already (main.sort_heard), and
the music plays on. Said again, with him quiet, it's a turn like any other, and the music's.
"""
from __future__ import annotations

import collections
import queue
import re
import threading
import time
from typing import Callable

from speech_text import Spoken

HIM, HUSH, OTHERS = "him", "hush", "others"
GIVE_UP_S = 4.0  # Whisper takes well under a second; the ear counts as talking until a line's end
MAX_PAUSE_S = 30.0  # however long the talking goes on

HUSH_MAX_WORDS = 8
_HUSH = "|".join((
    r"stop(?: (?:it|that|there|talking))?", r"sh+", r"hush", r"(?:be )?quiet", r"silence",
    r"shut (?:up|it)", r"zip it", r"freeze", r"halt",
    r"(?:that's |that is )?enough", r"that'll do", r"(?:ok|okay)(?: (?:ok|okay))+", r"never ?mind",
    r"hold (?:it|up)", r"(?:wait|hold on|hang on)(?: a (?:second|sec|minute|moment))?", r"one (?:second|sec|moment)",
))
# What may stand around it: Appy's name (as the ear hears it too) and small words. Not "yes": that
# may answer something he was asking
_SMALL = "|".join((
    r"appy|appie|apy|happy|abby|everyone|everybody|sir|man|dude|buddy|mate",
    r"hey|oh|whoa|woah|all of you|ok|okay|alright|all right|right|no|please|now|just|already|thanks|thank you",
))
_ONLY_HUSH = re.compile(rf"(?:(?:{_SMALL}) )*(?:{_HUSH}) (?:(?:{_HUSH}|{_SMALL}) )*")

# Of those, the ones that take back a line just said to him, too ("wait" or a robot's "freeze" doesn't)
_TAKES_BACK = re.compile(r"\b(?:stop|never ?mind|shut (?:up|it)|quiet|sh+|hush|silence|zip it|enough|that'll do)\b")

REAL_WORDS = 4  # a sentence of fewer ("Heads up, sir.") only leads up to the point
MOST = 0.7


def is_hush(text: str) -> bool:
    """Is the whole line only Tudor telling him to be quiet? When unsure no: then it's answered."""
    text = text.lower().replace("\u2019", "'")
    words = re.findall(r"[a-z0-9']+", text)
    if "?" in text or not 0 < len(words) <= HUSH_MAX_WORDS:
        return False
    return _ONLY_HUSH.fullmatch(" ".join(words) + " ") is not None


def hush_in(text: str, is_his: Callable[[str], bool]) -> str | None:
    """`text` if it's a hush, else the first part of it that is one ("Actually, never mind. Can you..."), and
    that Appy didn't say himself (`is_his`); or None."""
    if is_hush(text):
        return text
    parts = re.split(r"(?<=[.!?\u2026])\s+", text) + re.split(r"(?<=[.!?,;:\u2014\u2026])\s+", text)  # sentences first
    return next((part for part in parts if is_hush(part) and not is_his(part)), None)


def takes_back(hush: str) -> bool:
    return _TAKES_BACK.search(hush.lower().replace("\u2019", "'")) is not None


def told(lines: list[Spoken], lead: int = 0) -> bool:
    """Did a line that was cut off get across: was most of its first real sentence heard? `lead`:
    how many real sentences come before its point (a hello, before the news). When unsure no: an
    alarm that comes twice is better than one that was never heard."""
    real = [line for line in lines if len(line.text.split()) >= REAL_WORDS]
    return len(real) > lead and real[lead].share >= MOST


def put_next(turns: queue.Queue, item: tuple, self_started) -> None:
    """Queue a line of Tudor's behind what else Tudor said, and before what Appy would say by
    himself (sources in `self_started`)."""
    with turns.mutex:
        waiting = turns.queue
        at = max((i + 1 for i, other in enumerate(waiting) if other[0] not in self_started), default=0)
        waiting.insert(at, item)
        turns.unfinished_tasks += 1
        turns.not_empty.notify()


def cut_bubbles(chat: collections.deque, is_his: Callable[[dict], bool], text: str, bubbles: int) -> None:
    """The overlay's `response_cut` for whoever keeps the chat: his last `bubbles` entries become one
    with `text`, or none."""
    for i in sorted((i for i, entry in enumerate(chat) if is_his(entry)), reverse=True)[:bubbles]:
        bubbles -= 1
        if text and bubbles == 0:
            chat[i] = {**chat[i], "text": text}
        else:
            del chat[i]


class TalkedOver:
    def __init__(self, speaker, talking: Callable[[], bool], on_pause=lambda: None,
                 on_carry_on=lambda: None, on_cut=lambda: None, on_hushed=lambda line: None,
                 on_lost=lambda utterance: None, on_taken_back=lambda utterances: None, clock: Callable[[], float] = time.monotonic,
                 only_stop: bool = False):
        """`speaker` is a voice.Speaker, whose on_held must be `tick`. `talking()`: is Tudor
        mid-utterance? `on_hushed(line)` comes once a hushed turn is over; `on_lost(utterance)` when the
        ear never said what became of it, nor of those before it; `on_taken_back(utterances)` when lines
        for him that are queued aren't to be answered after all. `only_stop`: only a hush ends his turn,
        whether or not he was paused for it."""
        self.speaker, self.talking, self.clock = speaker, talking, clock
        self.on_pause, self.on_carry_on, self.on_cut = on_pause, on_carry_on, on_cut
        self.on_hushed, self.on_lost, self.on_taken_back = on_hushed, on_lost, on_taken_back
        self.only_stop = only_stop
        self._in_turn: collections.deque[int] = collections.deque(maxlen=32)  # utterances begun in a turn of his
        self.cut = threading.Event()  # the running turn is cut off
        self.hush = ""  # by this hush, if it was one
        self._lock = threading.RLock()  # the ear's threads, the speaker's and the main loop
        self._running = False  # a turn of his is
        self._paused_at: float | None = None
        self._talked_at: float | None = None  # Tudor, last seen talking in this pause; None: not looked yet
        self._waiting: dict[int, float] = {}  # utterances over him that aren't settled -> since when
        self._his: list[int] = []  # the lines for him since this turn began
        self._settled: collections.deque[int] = collections.deque(maxlen=32)

    # ---------- the main loop ----------
    def turn_started(self) -> None:
        """Before anything of the turn is said."""
        with self._lock:
            self.cut.clear()
            self.hush, self._his = "", []
            self.speaker.begin()
            self._running = True
            now = self.clock()
            self._waiting = {u: since for u, since in self._waiting.items() if now - since <= MAX_PAUSE_S}
            if self._waiting:  # still talking since the last turn: this one waits for the end of it
                self._pause()

    def turn_over(self) -> None:
        """After Speaker.wait()."""
        with self._lock:
            self._running = False
            if self._paused_at is not None:  # nothing was left to hold back
                self._paused_at = None
                self.speaker.carry_on()
                self.on_cut()
            if self.hush:
                self.on_hushed(self.hush)

    # ---------- the ear's threads ----------
    def over_him(self, utterance: int) -> None:
        """It's Tudor's voice, over Appy's (Ear.on_over_him)."""
        with self._lock:
            if not self._running or utterance in self._settled:
                return
            self._waiting.setdefault(utterance, self.clock())
            if self._paused_at is None and not self.cut.is_set():
                self._pause()

    def speech(self, utterance: int) -> None:
        """Speech began. While he's paused or cut off he isn't talking, so nobody signals it: it's
        waited for as well."""
        with self._lock:
            if self._running:
                self._in_turn.append(utterance)
            if self._running and (self._paused_at is not None or self.cut.is_set()):
                self._waiting.setdefault(utterance, self.clock())

    def nothing(self, utterance: int) -> None:
        """That utterance held no words, or only Appy's own."""
        with self._lock:
            self._settle(utterance)
            self._go_on_if_free()

    def heard(self, utterance: int, line: str, judge: Callable[[], str],
              take: Callable[[str | None], None]) -> None:
        """A line from the ear. `judge()` says who it's for (HIM, HUSH or OTHERS), asked only if it was
        said over him, and `take(verdict)` puts it on the queue (or not, a hush); None: it wasn't."""
        with self._lock:
            over = utterance in self._waiting or (
                self.only_stop and utterance in self._in_turn and is_hush(line))
        verdict = None
        if over:
            try:
                verdict = judge()
            except Exception as e:  # the line isn't lost, and he goes on
                verdict = OTHERS
                print(f"[talked over] judging {line!r} failed: {type(e).__name__}: {e}", flush=True)
        with self._lock:  # queued under it: the main loop can't start that turn before this is done
            self._settle(utterance)
            take(verdict)
            if verdict == HIM:
                self._his.append(utterance)
            if verdict in (None, OTHERS):
                self._go_on_if_free()
                return
            before = [u for u in self._his if u < utterance]
            if verdict == HUSH and before and takes_back(line):
                self.on_taken_back(before)
                self._his = [u for u in self._his if u not in before]
                if self.cut.is_set():
                    self.hush = line
            if self._running and not self.cut.is_set():
                self._cut_off(line if verdict == HUSH else "")
            elif verdict == HUSH and not self._running:
                self.on_hushed(line)

    # ---------- the speaker's thread, while it's held ----------
    def tick(self) -> None:
        with self._lock:
            now = self.clock()
            if self._paused_at is None:
                self.speaker.carry_on()
                return
            # the first look may come long after the pause, once he has something to say: Tudor may have
            # talked until just now
            if self._talked_at is None or self.talking():
                self._talked_at = now
            if now - self._paused_at > MAX_PAUSE_S or now - self._talked_at > GIVE_UP_S:
                print("[talked over] no word from the ear: going on", flush=True)
                lost, self._waiting = max(self._waiting, default=None), {}
                if lost is not None:
                    self.on_lost(lost)
                self._go_on_if_free()

    # ---------- with the lock held ----------
    def _settle(self, utterance: int) -> None:
        self._waiting.pop(utterance, None)
        self._settled.append(utterance)

    def _pause(self) -> None:
        self._paused_at, self._talked_at = self.clock(), None
        self.speaker.hold()
        self.on_pause()

    def _go_on_if_free(self) -> None:
        if self._paused_at is None or self._waiting:
            return
        self._paused_at = None
        self.on_carry_on()
        self.speaker.carry_on()

    def _cut_off(self, hush: str) -> None:
        print(f"[talked over] cut off{f' by {hush!r}' if hush else ''}", flush=True)
        self.hush, self._paused_at = hush, None
        self.cut.set()
        self.on_cut()
        self.speaker.cut()
