"""The robots in the lab, through Appy: Dummy (the arm, RobotArmControl) and fifi (the desk robot).

- `link.py`: the HTTP link to a robot's /appy API, and the event pump.
- `dummy.py`: waking Dummy up (power, app, Live) and putting him to bed.
- `fifi.py`: fifi, offline until FIFI_URL is set; `fifi_lines.py`: what he put in her, said in focus;
  `fifi_watch.py`: how she is, for the board and the model; `fifi_battery.py`: her battery's rules.
- `router.py`: what happens to a heard line before the model (stop, focus names, two ears).
- `intents.py`: clear requests about Dummy, for tools.forced_call.
- `refusals.py`: what Appy says when a robot can't do a line that named him (focus).

`Robots` ties them together for main.py: routing, stopping, the tools the model calls, and the
lines Appy says when a robot's job finishes (a self-started "robot" turn; in banter only, except
a wake-up or bedtime, which he always reports since he did it himself).
Design: docs/superpowers/specs/2026-12-12-robots-design.md.
"""
import json
import os
import queue
import random
import re
import threading
import time
from collections import Counter, deque
from pathlib import Path
from typing import Callable

from names import ROBOT
from robots.dummy import BUSY as DUMMY_BUSY, Dummy
from robots.fifi import NO_ANSWER, OFFLINE, UNSURE, Fifi, carried
from robots.fifi_battery import Battery
from robots.fifi_lines import load_line, load_problem, maybe_load
from robots.fifi_watch import FifiWatch
from robots.intents import is_cheer, robot_request, said_to_dummy, says_parked
from robots.link import TIMEOUT_S, EventPump
from robots.refusals import sentence as refusal
from robots.banter import CHATTY_OWN_GAP_S, CHATTY_TEASE_GAP_S, HINT, Banter
from robots.tone import ABOUT, PRAISE, TEASE
from robots.router import Route, Router, names_robot, stop_target

FIFI_BATTERY = Path.home() / ".local/share/appy/fifi_battery.json"  # her last reading, and what was said of it
QUICK_ANSWER_S = 2.5  # a wake-up or bedtime that fails at once is answered in the tool result
UNCLAIMED_S = 30.0  # a "done" that beat its job's registration waits this long to be claimed
# focus: a robot's line that waited longer than this in the turn queue (behind a turn of Appy's) is old,
# and dropped. Only the wait counts, never his talking or Whisper's time. A normal one waits longest behind
# a line to a robot that doesn't answer (TIMEOUT_S), so it's a second more than that
LATE_S = TIMEOUT_S + 1.0
REFUSAL_GAP_S = 30.0  # focus: Appy doesn't say the same reason again within this long
SAID_STOP = "Not sent: Tudor said stop after he asked for this. Don't try it again; he'll ask if he still wants it."
JOB_KEEP_S = 600.0  # a job not reported in this long is forgotten (a pick takes ~1 min)
PLACE_BEAT_S = 60.0  # where Tudor is goes to Dummy at least this often
REPORT_GAP_S = 60.0  # Dummy's own remarks ("report" events) get at most one line a minute
CHATTY_REPORT_GAP_S = 10.0  # APPY_ROBOTS_CHATTY=1 (testing): one every 10 s at most
# Live going off because his app lost the link to the arm (it never turns Live back on): told at
# most this often, since a flaky link drops it again and again (14 Dec: 6 drops in 8 minutes)
LIVE_LOST_GAP_S = 300.0
LIVE_LOST_TEXT = ("[robot] Dummy's app just lost the link to his arm, so Live went off: he takes no "
                  "orders and does nothing on his own until Live is on again (Tudor can switch it on "
                  "on his page, or say \"wake Dummy up\"). Tell Tudor in one short line, in plain "
                  "words. No greeting.")
MAX_REPORT_GAP_S = 0.0  # chatty "max": every report of his is answered
REPORT_GAPS = {"off": REPORT_GAP_S, "test": CHATTY_REPORT_GAP_S, "max": MAX_REPORT_GAP_S}
CHATTY_LEVELS = tuple(REPORT_GAPS)
# Rallies (Tudor, 14 Dec: "they can keep going at it ... so it doesn't feel scripted"): Dummy's
# reports to Appy carry "round" and "ended" (his docs/APPY.md). Appy answers round n back, with
# reply_to, by RALLY_CHANCE[level][n-1] (none past the last), and has the last word on an ended one
# by LAST_WORD_CHANCE. The kind of answer varies (never the same twice running).
RALLY_CHANCE = {"off": (0.3, 0.1), "test": (0.7, 0.5, 0.3), "max": (0.95, 0.85, 0.7, 0.55, 0.4)}
LAST_WORD_CHANCE = {"off": 0.15, "test": 0.4, "max": 0.7}
RALLY_KINDS = ("appy_tease", "appy_praise", "appy_tease", "appy_about")
RALLY_ASK = {"appy_tease": "a light dig at him", "appy_praise": "a real compliment, grudging in tone, no jab",
             "appy_about": "a dry remark about him, no dig"}
# Chatty test mode starts things (live 19 Dec: with both chatty switches on, nothing happened for
# five minutes until Tudor said "talk with dummy": Appy only answered Tudor's turns about Dummy, and
# Dummy only reports his reactions to Appy). After a quiet spell drawn from SPAR_QUIET_S[level]
# (since the last line either way, the last turn, or chatty switched on), Appy opens one himself.
# Dummy keeps his own brake (a reaction a minute, his life.py). SPAR_STALE_S: a spar main never said
# (it drops a robot turn waiting over 120 s) is forgotten.
SPAR_QUIET_S = {"test": (60.0, 90.0), "max": (20.0, 30.0)}
SPAR_TICK_S = 5.0
SPAR_STALE_S = 150.0
SAID_KEEP = 10  # Appy's last lines to Dummy, listed on turns about him (6 let the stock lines back in)
SAID_CHARS = 160  # each cut to this
CHATTY_ENV = "APPY_ROBOTS_CHATTY"
CHATTY_PROMPT = ("Testing: chatty test mode is on (APPY_ROBOTS_CHATTY=1): you and Dummy spar every "
                 "minute or so instead of every quarter to full hour. If Tudor asks about it, or why "
                 "you two are so talkative, say chatty test mode is on.")


def chatty_on(env) -> bool:
    return chatty_level(env) != "off"


def chatty_level(env) -> str:
    """APPY_ROBOTS_CHATTY: 1 is "test", max is "max", anything else "off"."""
    value = env.get(CHATTY_ENV, "").strip().lower()
    return "test" if value == "1" else "max" if value == "max" else "off"
_TWO_ORDERS = re.compile(r"\bthen\b|(?:\band\s+|,\s*)(?:put|bring|let|drop|open|close|move|turn|go|wave|pick)\b", re.I)
FOCUS_ERROR = "Focus mode: Tudor talks to Dummy himself (\"Dummy, ...\"); don't drive him now."
TUDOR_SOURCES = ("voice", "text")  # a turn of Tudor's own words (main maps Dummy's mic to "voice")


def _json(d: dict) -> str:
    return json.dumps(d, separators=(",", ":"))


def _schema(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required}}}


STATUS_SCHEMA = _schema("robot_status", (
    "Is Dummy or Fifi on and busy, and what is he holding or is she carrying? Fifi's battery too. "
    "Call it every time you're asked: earlier answers are out of date."),
    {"robot": {"type": "string", "enum": ["dummy", "fifi"]}}, ["robot"])
FIFI_TALK_S = 180.0  # this long after she was talked about, "is she charging?" is about her
ABOUT_HER = re.compile(r"\b(?:she|she's|her|again|still|now|check|look|charg\w*|batter\w*|percent|carr\w*|"
                       r"(?:put|took|taken)\b.*\b(?:in|out))\b", re.IGNORECASE)
LOAD_SCHEMA = _schema("fifi_load", (
    "The list of what Fifi carries (the small desk robot). Tudor telling you he put something in her "
    "or took something out IS the request to note it: call this straight away, every time, before you "
    "answer. 'I put my water in Fifi' -> put_in ['water']; 'took the cola out of Fifi' -> took_out "
    "['cola']. Without the call her list is wrong. Not for what he only plans, and never for parts he "
    "builds into her (a battery, a motor, wheels). It doesn't move her. One short name per thing, in "
    "his words, without 'my' or 'the'. Then confirm in one short line, and say so if something wasn't "
    "in her or she's full. Asked what's in her: robot_status, not this."),
    {"put_in": {"type": "array", "items": {"type": "string"}, "description": "What he put in her."},
     "took_out": {"type": "array", "items": {"type": "string"}, "description": (
         "What he took out of her. ['everything'] only when he says he emptied her.")}}, [])


def _names(things) -> list[str]:
    """A tool's list of names, tidied: a lone string is one name."""
    things = [things] if isinstance(things, str) else things if isinstance(things, list) else []
    return [t.strip() for t in things if isinstance(t, str) and t.strip()]


def _num(v, default: float = 0.0) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def report_text(kind: str, what: str, ev: dict) -> str:
    """The self-started turn's text for a finished robot job (main queues it as "robot")."""
    result = ev.get("result") or ""
    if kind == "wake":
        if ev.get("ok"):
            how = result or "Live is on, at his start pose"  # his own words: a stretch only if he did one
            return f"[robot] Dummy is awake: {how}. Tell Tudor in one short line. No greeting."
        return (f"[robot] Waking Dummy up didn't work: {result}. Tell Tudor in one short line what "
                f"stalled, in plain words. No greeting.")
    if kind == "bed":
        if ev.get("ok"):
            return f"[robot] Dummy is in bed: {result}. Tell Tudor in one short line. No greeting."
        return (f"[robot] Putting Dummy to bed didn't finish: {result}. Tell Tudor in one short line "
                f"what happened, in plain words. No greeting.")
    if kind == "report":
        # Dummy's own reaction (his personality, life.py): answer it, never with a new dig or order
        return (f"[robot] {_report_head(ev)}. You may answer it in one short line; don't give him "
                f"another order or tease him again. No greeting.")
    held = f" He's holding the {ev['held']}." if ev.get("held") else ""
    if ev.get("ok"):
        return (f"[robot] Dummy finished what Tudor asked ({what}): {result}.{held} Tell Tudor in one "
                f"short line that it's done. No greeting.")
    return (f"[robot] Dummy couldn't finish what Tudor asked ({what}): {result}.{held} Tell Tudor in "
            f"one short line what went wrong, in plain words. No greeting.")


# A rally's answer goes to Dummy: said to him, or to Tudor about him (an aside like "Careful, or he'll
# start thinking he's actually useful" is fine: Tudor, review of #92). What kept "sir"/"boss" off
# Dummy live was leaving out the title note on these turns (answers_dummy): 0/58, vs 32-56% with it
TO_WHOM = "said to him, or to Tudor about him"


def rally_text(ev: dict, kind: str) -> str:
    """A rally's turn: answer his report back (sent to him with reply_to)."""
    if ev.get("ended"):
        return (f"[robot] {_report_head(ev)}, and that's him done with it. Have the last word in one "
                f"short line: {RALLY_ASK[kind]}, {TO_WHOM}. No greeting.")
    return (f"[robot] {_report_head(ev)}. You two are going at it: answer him back in one short "
            f"line, {RALLY_ASK[kind]}, {TO_WHOM}. No greeting.")


def spar_text(kind: str) -> str:
    """Chatty test mode, a quiet spell: Appy starts something with him (sent to him, no reply_to)."""
    return (f"[robot] It's gone quiet between you and Dummy (chatty test mode is on). Start something "
            f"with him in one short line: {RALLY_ASK[kind]}, {TO_WHOM}. No greeting.")


def _report_head(ev: dict) -> str:
    """ "Dummy just shook his head at you (you teased him) (he's sleepy)" """
    if True:  # (kept indented as it was in report_text)
        why = f" ({ev['why']})" if ev.get("why") else ""
        at = "at you" if ev.get("at") == "appy" else "at Tudor" if ev.get("at") == "tudor" else ""
        if at == "at you" and re.search(r"\byour?\b", str(ev.get("did") or "")):
            at = ""  # his words already say it ("turned his back on you"): not "on you at you"
        mood = ev.get("mood") if isinstance(ev.get("mood"), dict) else {}
        notes = []
        if _num(mood.get("grudge")) > 0.5:
            notes.append("he's still sulking at you")
        if _num(mood.get("score")) < -0.3:
            notes.append("Tudor seems to have upset him")
        if mood.get("energy") is not None and _num(mood.get("energy"), 1.0) < 0.3:
            notes.append("he's sleepy")
        if ev.get("ok") is False or ev.get("interrupted"):
            notes.append("it didn't come off, so say nothing about it working")
        tone = f" ({'; '.join(notes)})" if notes else ""
        return f"Dummy just {ev.get('did', 'reacted')}{' ' + at if at else ''}{why}{tone}"


class Robots:
    def __init__(self, dummy: Dummy | None, fifi: Fifi, mode: Callable[[], str],
                 queue_turn: Callable[[str], None], put_heard: Callable[[str], None] | None = None,
                 clock: Callable[[], float] = time.monotonic, run=None, chatty: bool | str = False,
                 classify: Callable[[str, str], str | None] | None = None, fifi_battery: Path | None = None):
        self.dummy, self.fifi = dummy, fifi
        self.fifi_watch = FifiWatch(fifi, Battery(fifi_battery)) if fifi.online else None
        # APPY_ROBOTS_CHATTY, or Tudor asking (robot_chatty): shorter gaps for testing, the same rules
        self.chatty_level = "test" if chatty is True else chatty or "off"
        self.report_gap = REPORT_GAPS[self.chatty_level]
        self.on_chatty: list[Callable[[str], None]] = []  # told the new level (presence, main)
        self.mode = mode
        self.queue_turn = queue_turn  # a "robot" self-started turn with this text
        self.put_heard = put_heard  # a line Dummy's mic heard, for the turn queue
        self.clock = clock
        self.run = run or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self.router = Router(mode, clock)
        self.refusals: dict[str, float] = {}  # the reason Appy said (to_robot) -> when
        self._talk_q = None  # Appy talking on/off, for Dummy's ear (_talking)
        self.jobs: dict = {}  # Dummy's job id -> (kind, what was asked, when, pump.breaks then)
        self.unclaimed: dict = {}  # job id -> (its "done" event, when it came)
        self.last_report = -REPORT_GAP_S
        self.last_live_lost = -LIVE_LOST_GAP_S
        self.lock = threading.Lock()
        # whether Appy's ReSpeaker is working (main sets it): Dummy's own ear rests then
        self.one_ear: Callable[[], bool] = lambda: False
        self.pump = (EventPump(dummy.link, mode, self.on_dummy_event, on_restart=self.dummy_restarted,
                               ear=lambda: self.one_ear())
                     if dummy else None)
        if dummy is not None:
            dummy.on_bedtime = self._bedtime
            dummy.breaks = lambda: self.pump.breaks
        # Appy's own lines to Dummy (robots/banter.py), judged by the model (robots/tone.py)
        self.banter = Banter(clock, self.chatty_level, classify)
        self._fifi_talk = float("-inf")  # when Fifi was last talked about (fifi_note)
        self._turn = ("", "")  # the running turn's (text, source)
        self._turn_said = float("inf")  # when Tudor began saying it (Appy's own: when it began)
        self._stops: dict[str, float] = {}  # robot -> when the last stop for him was said
        self._stops_lock = threading.Lock()  # only ever held for a moment: a stop goes through it
        self._tudor_asked = False  # the running turn passed a request of Tudor's on to Dummy
        # queued turns answering a Dummy "report", by text: two reports can read the same (QA 13 Dec)
        self.report_turns: Counter = Counter()
        # queued rally turns, by text: [(reply_to or None for a last word, the kind asked)]
        self.rally_turns: dict[str, list[tuple[int | None, str]]] = {}
        self.rally_last: str | None = None  # the kind of the last rally answer (never twice running)
        self.rally_kinds = RALLY_KINDS
        self.rng = random.Random()
        self.place: Callable[[], str] | None = None  # where Tudor is (presence), for the heartbeat
        self._stop_beat = threading.Event()
        # chatty test mode's spars (spar_tick): queued ones by text, the one not said yet (text, when)
        self.spar_turns: Counter = Counter()
        self._spar_pending: tuple[str, float] | None = None
        self._turn_running = False
        self.quiet_since = clock()  # the last line either way, turn, or chatty switch
        self._spar_wait: float | None = None  # this quiet spell's length, drawn when first needed
        # what Appy last said to or about Dummy, listed on turns about him (_not_these)
        self.said: deque[str] = deque(maxlen=SAID_KEEP)

    @classmethod
    def build(cls, power_strip, mode, queue_turn, put_heard=None, env=os.environ,
              classify=None, fifi_battery: Path | None = FIFI_BATTERY) -> "Robots":
        dummy = Dummy.from_env(power_strip, env)
        fifi = Fifi.from_env(env)
        print(f"[robots] Dummy {'at ' + dummy.link.url if dummy else 'off'}; "
              f"fifi {'at ' + fifi.link.url if fifi.online else 'not online yet'}")
        level = chatty_level(env)
        if level == "test":
            quiet = SPAR_QUIET_S["test"]
            print(f"[robots] chatty test mode on ({CHATTY_ENV}=1): Appy is invited to tease every "
                  f"{CHATTY_TEASE_GAP_S:.0f} s, his own orders every {CHATTY_OWN_GAP_S:.0f} s, "
                  f"Dummy's reports every {CHATTY_REPORT_GAP_S:.0f} s, and starts a spar after "
                  f"{quiet[0]:.0f}-{quiet[1]:.0f} s of quiet; the safety rules are unchanged")
        elif level == "max":
            print(f"[robots] chatty test mode on at max ({CHATTY_ENV}=max): no gaps; the safety rules "
                  f"are unchanged")
        return cls(dummy, fifi, mode, queue_turn, put_heard, chatty=level, classify=classify,
                   fifi_battery=fifi_battery)

    @property
    def chatty(self) -> bool:
        return self.chatty_level != "off"

    def set_chatty(self, level: str) -> None:
        """Chatty test mode at runtime ("off", "test" or "max"): only the gaps change."""
        self.chatty_level = level
        self.report_gap = REPORT_GAPS[level]
        self.banter.set_level(level)
        self._quiet()  # a spar waits a quiet spell from now, at the new level's pace
        print(f"[robots] chatty: {level}")
        for listener in self.on_chatty:
            try:
                listener(level)
            except Exception as e:  # a listener never stops the switch
                print(f"[robots] chatty listener failed: {type(e).__name__}: {e}")

    def start(self) -> None:
        if self.pump:
            self.pump.start()
            threading.Thread(target=self._heartbeat, daemon=True, name="dummy-presence").start()
            threading.Thread(target=self._spar_loop, daemon=True, name="dummy-spar").start()
        if self.fifi_watch:
            self.fifi_watch.start()

    def close(self) -> None:
        self._stop_beat.set()
        if self.fifi_watch:
            self.fifi_watch.stop()
        if self.pump:
            self.pump.stop()

    # ---------- where Tudor is, for Dummy ----------
    def place_changed(self, place: str, first_today: bool = False, away_s: float | None = None) -> None:
        """From presence (Places.on_place): every move and arrival goes to Dummy at once. Called
        from the camera thread: never waits on Dummy."""
        self._send_place(place, first_today, away_s)

    def _send_place(self, place: str, first_today: bool = False, away_s: float | None = None) -> None:
        if self.dummy is None or self.pump is None or not self.pump.up:
            return
        # presence.place() is None while the laptop camera is blind or there are no cameras: Dummy's
        # API calls that "unknown" (QA mock: 4.5's Hub.place and robots' merged into one)
        body = {"place": place or "unknown", "first_today": bool(first_today),
                "away_s": None if away_s is None else round(float(away_s), 1), "t": time.time()}
        threading.Thread(target=self.dummy.link.presence, args=(body,), daemon=True).start()

    def _heartbeat(self) -> None:
        """Where he is, every PLACE_BEAT_S (Dummy counts older than 120 s as unknown)."""
        while not self._stop_beat.wait(PLACE_BEAT_S):
            if self.place is not None:
                try:
                    self._send_place(self.place())
                except Exception as e:  # a presence hiccup never ends the beat
                    print(f"[robots] presence heartbeat: {type(e).__name__}: {e}")

    # ---------- chatty test mode: Appy starts a spar ----------
    def _quiet(self) -> None:
        """Something happened between them (or a turn, or the chatty switch): the quiet spell restarts."""
        self.quiet_since, self._spar_wait = self.clock(), None

    def _spar_loop(self) -> None:
        while not self._stop_beat.wait(SPAR_TICK_S):
            try:
                self.spar_tick()
            except Exception as e:  # a hiccup never ends the loop
                print(f"[robots] spar: {type(e).__name__}: {e}")

    def spar_tick(self) -> None:
        """Chatty test mode: after a quiet spell (SPAR_QUIET_S), Appy opens a spar with Dummy. Only in
        banter, with Dummy's app up and Live on, no job of Tudor's running, no turn running, Tudor
        not out, and one at a time."""
        if not self.chatty:
            return
        now = self.clock()
        with self.lock:
            if self._spar_pending is not None:
                if now - self._spar_pending[1] < SPAR_STALE_S:
                    return
                self._forget_spar(self._spar_pending[0])
            if self._spar_wait is None:
                self._spar_wait = self.rng.uniform(*SPAR_QUIET_S[self.chatty_level])
            if self._turn_running or self.jobs or now - self.quiet_since < self._spar_wait:
                return
        if (self.mode() != "banter" or self.dummy is None or self.pump is None or not self.pump.up
                or self._live_off()):
            return
        try:
            place = self.place() if self.place is not None else None
        except Exception:
            place = None  # not known: in the room, as presence's blind camera is
        if place == "out":
            return
        kind = self._pick_kind()
        text = spar_text(kind)
        with self.lock:
            self.rally_turns.setdefault(text, []).append((None, kind))
            self.spar_turns[text] += 1
            self._spar_pending = (text, now)
        self._quiet()
        print(f"[robots] spar: Appy starts something with Dummy ({kind})")
        self.queue_turn(text)

    def _forget_spar(self, text: str) -> None:
        """A spar main never said (stale): its queued entries go. Under self.lock."""
        self._spar_pending = None
        if self.spar_turns[text] > 0:
            self.spar_turns[text] -= 1
            self.spar_turns += Counter()  # drops the ones at 0
            entries = self.rally_turns.get(text, [])
            if (spar := next((e for e in entries if e[0] is None), None)) is not None:
                entries.remove(spar)
            if not entries:
                self.rally_turns.pop(text, None)

    def _pick_kind(self) -> str:
        """The kind of line asked for (RALLY_KINDS): plain talk only to a Dummy who takes it as talk,
        never the same kind twice running."""
        takes = getattr(self.dummy.link, "talk_intents", ())
        kinds = [k for k in self.rally_kinds if k != "appy_about" or k in takes] or ["appy_tease"]
        kind = self.rng.choice([k for k in kinds if k != self.rally_last] or kinds)
        self.rally_last = kind
        return kind

    # ---------- Appy's own lines, for Dummy ----------
    def hint(self, text: str, source: str) -> str:
        """The framing for a turn about Dummy (banter, while he's there), else ""."""
        if source == "robot" and self.spar_turns.get(text) and self.mode() == "banter":
            return (HINT + " It's gone quiet between you two: start something with him, in character."
                    + self._not_these())
        # only his turns and Dummy's reports: an opener or a news line of Appy's own that names
        # Dummy ("Dummy and the USB ports are still on") isn't banter (QA 12 Dec)
        if source == "robot" and self.rally_turns.get(text) and self.mode() == "banter":
            return HINT + " You two are going at it: answer him back, in character." + self._not_these()
        if (self.mode() != "banter" or self.dummy is None or self.pump is None or not self.pump.up
                or self._live_off() or not self._dummy_turn(text, source)):
            return ""
        return self.banter.hint() + self._not_these()

    def fifi_note(self, text: str, source: str) -> str:
        """How Fifi is, for a turn of Tudor's about her, else "". Given along, as the model answers a
        second question from its first look (live 2 Jan: "75 percent", "I checked again", while she
        was charging). From the watch's last round, so it asks her nothing and takes no time."""
        if not self.fifi_watch or source not in TUDOR_SOURCES:
            return ""
        if ROBOT["fifi"].search(text or ""):
            self._fifi_talk = self.clock()
        elif self.clock() - self._fifi_talk > FIFI_TALK_S or not ABOUT_HER.search(text or ""):
            return ""
        now = self.fifi_watch.glance()
        return "" if now is None else (
            f"[Fifi right now, just read from her (Tudor didn't say this): {_json(now)}. Is she charging: "
            f"{self.fifi_watch.charging_words() if now['on'] else 'not known'}. If he asks how she is, "
            "answer from this: what was said of her earlier is out of date. Something he put in or took out "
            "still needs fifi_load.]")

    def _remember(self, reply: str) -> None:
        """A line Appy said to or about Dummy: the newest of SAID_KEEP, each once."""
        line = " ".join((reply or "").split())
        if not line:
            return
        if line in self.said:
            self.said.remove(line)
        self.said.append(line)

    def _not_these(self) -> str:
        """Appy's last lines to Dummy, for the hint: live 19 Dec, near-identical rally prompts got the
        same answer copied from the history, word for word."""
        if not self.said:
            return ""
        lines = "; ".join(f'"{s if len(s) <= SAID_CHARS else s[:SAID_CHARS].rstrip() + "..."}"'
                          for s in self.said)
        return (f" You've said these to him lately, so not these again, and don't open the same way: "
                f"{lines}.")

    @staticmethod
    def _dummy_turn(text: str, source: str) -> bool:
        """A robot's turn, or Tudor's naming Dummy: the turns that get the banter framing, and the only
        ones whose lines of Appy's go to him (review of #92, live: on other turns 8 of 20 lines named
        him without being about him, "the notes for Fifi or Dummy")."""
        return source == "robot" or (source in ("voice", "text") and names_robot(text or "") == "dummy")

    def answers_dummy(self, text: str, source: str) -> bool:
        """A self-started turn that answers one of Dummy's reports (a rally's or not): Appy is
        talking back to Dummy, so main.py gives it no "sir"/"boss" note (address.py's "call him
        'sir'" read as Dummy there: "Dummy, you overeager toaster, sir."). A job's result is told
        to Tudor and keeps it."""
        return source == "robot" and bool(self.rally_turns.get(text) or self.report_turns[text] > 0)

    def _after_reply(self, reply: str) -> None:
        """What Appy just said about Dummy (a dig, a compliment, an order of his own, or plain talk)
        goes to him with its intent (never in focus, never answering a report, never on a turn
        that passed a request of Tudor's on). Plain talk only to a Dummy who takes it as talk."""
        text, source = self._turn
        rally = None
        if source == "robot" and self.rally_turns.get(text):
            rally = self.rally_turns[text].pop(0)
            if not self.rally_turns[text]:
                del self.rally_turns[text]
        if (not reply or self.mode() != "banter" or self.dummy is None or self.pump is None
                or not self.pump.up or (source == "robot" and rally is None and self.report_turns[text] > 0)):
            return
        if self._live_off():  # he'd only note it and skip it: nothing sent, no gap used up
            return
        takes = getattr(self.dummy.link, "talk_intents", ())
        if rally is not None:  # answering him back
            self._remember(reply)
            reply_to, kind_asked = rally

            def answer_back():
                # what the model reads it as; it's said to him, so a line it finds plain (or not about
                # him) is plain talk. Without the model, the patterns, else the kind asked for, but
                # never praise unread (live 18 Dec: asked for a compliment, Gemma roasted him and he
                # bounced, pleased)
                verdict = self.banter.judge(reply, text)
                if verdict is not None:
                    intent, how = (verdict if verdict in (TEASE, PRAISE) else ABOUT), "model"
                else:
                    intent, how = self.banter.pattern_kind(reply), "patterns"
                    intent = intent or (ABOUT if kind_asked == PRAISE else kind_asked)
                if intent == ABOUT and intent not in takes:
                    return
                print(f"[robots] Dummy <- {intent} (reply to {reply_to}, by the {how}): {reply!r}")
                self._quiet()
                self.dummy.link.say(reply, intent=intent, reply_to=reply_to)
            self.run(answer_back)
            return
        if not self._dummy_turn(text, source):  # an opener, news line or other turn: not banter
            return
        # Tudor's line about him, or his job's result ("[robot] Dummy finished ...": "he" is him)
        about = names_robot(text or "") == "dummy"
        if source in TUDOR_SOURCES:  # what he said to Tudor about him counts (a job's result doesn't)
            self._remember(reply)
        tudor_asked = self._tudor_asked

        def send():
            # judged and sent here, off the turn's thread: the model's verdict is a side call
            if not (tag := self.banter.tag(reply, tudor_asked=tudor_asked, about_turn=about,
                                           robot_turn=source == "robot", context=text)):
                return
            intent, line = tag
            if intent == ABOUT and intent not in takes:
                # QA 13 Dec: an older Dummy acts on a command phrase in it ("Dummy's up." moved the arm)
                return
            print(f"[robots] Dummy <- {intent}: {line!r}")
            self._quiet()
            self.dummy.link.say(line, intent=intent)
        self.run(send)

    # ---------- what's heard ----------
    def route(self, text: str, source: str, at: float | None = None,
              began: float | None = None) -> Route:
        """Route a line (see router.py); stops go out at once, before anything else."""
        r = self.router.route(text, source, at, began)
        if r.stop:
            self.stop(r.stop, at if began is None else began)
        return r

    def peek(self, text: str, source: str, at: float | None = None, began: float | None = None) -> Route:
        """Who a line is for, asked ahead of its turn: nothing is noted, and nobody is stopped."""
        return self.router.peek(text, source, at, began)

    def hears_appy(self) -> bool:
        """Whether Dummy's mic is hearing Appy talk right now (or just did): what it brings then
        isn't Tudor."""
        return self.router.echo(self.router.clock())

    def turn_started(self, text: str = "", source: str = "", said_at: float | None = None,
                     follow: bool = True) -> None:
        """Appy starts talking: the router's echo window, and Dummy's ear ignores what it hears
        (his voice) until turn_done, a stop apart. `said_at`: when Tudor said `text`, if known.
        `follow` False (here and in turn_done): a line about a robot, not a turn with Tudor, so
        what he says without a name stays for whoever it was for."""
        self._turn, self._tudor_asked = (text or "", source or ""), False
        self._turn_said = self.clock() if said_at is None else said_at
        self._turn_running = True
        self._quiet()
        self.router.turn_started(follow)
        self._talking(True)

    def turn_done(self, reply: str = "", follow: bool = True) -> None:
        """Appy has finished talking; `reply` is what he said (for Dummy, robots/banter.py)."""
        self.router.turn_done(replied=follow)
        self._talking(False)
        self._turn_running = False
        self._quiet()
        try:
            self._after_reply(reply)
        finally:
            if self._turn[1] == "robot" and self.spar_turns[self._turn[0]] > 0:
                with self.lock:
                    self.spar_turns[self._turn[0]] -= 1
                    self.spar_turns += Counter()
                    self._spar_pending = None
            if self._turn[1] == "robot" and self.report_turns[self._turn[0]] > 0:
                self.report_turns[self._turn[0]] -= 1
                self.report_turns += Counter()  # drops the ones at 0

    def _live_off(self) -> bool:
        """Live is known to be off in his app (not known counts as on: an older Dummy)."""
        return getattr(self.dummy.link, "live", None) is False

    def _talking(self, on: bool) -> None:
        """Told in order by one worker (two threads could deliver "on" after "off")."""
        if self.dummy is None or self.pump is None or not self.pump.up:  # only while he's there
            return
        if self._talk_q is None:
            self._talk_q = queue.SimpleQueue()

            def tell():
                while True:
                    self.dummy.link.talking(self._talk_q.get())
            threading.Thread(target=tell, daemon=True, name="dummy-talking").start()
        self._talk_q.put(on)

    def heard_now(self, text: str, source: str) -> bool:
        """The moment a line is heard (the ear's thread, before the turn queue, the music filter and
        any turn that's running): a stop goes out now. True if it was one. Dummy's mic hearing
        Appy say "stop" is Appy's voice, not a stop. A stop sent twice (here, then routed) is fine."""
        if not (who := stop_target(text)):
            return False
        if source == "dummy_ear" and self.router.echo(self.router.clock()):
            return False
        self.stop([who], getattr(text, "began", None))
        return True

    def stop(self, targets: list[str], said_at: float | None = None) -> None:
        """Stop them now. `said_at`: when he began saying it (None: now), so what he said before it
        and is still waiting never moves them after it (_stopped_since)."""
        self._note_stop(targets, self.clock() if said_at is None else said_at)
        robots = []
        if self.dummy and ("all" in targets or "dummy" in targets):
            robots.append(self.dummy)
        if self.fifi.online and ("all" in targets or "fifi" in targets):
            robots.append(self.fifi)
        if self.dummy in robots:
            self.dummy.cancelled.set()  # a wake-up still booting won't turn Live on
        for robot in robots:
            print(f"[robots] STOP -> {robot.name}")
            self.run(robot.stop)

    def _note_stop(self, targets: list[str], said_at: float) -> None:
        with self._stops_lock:
            for name in ("dummy", "fifi"):
                if "all" in targets or name in targets:
                    self._stops[name] = max(said_at, self._stops.get(name, said_at))

    def _stopped_since(self, robot: str, said_at: float) -> bool:
        """Has a stop for `robot` been said after `said_at`?"""
        return said_at < self._stops.get(robot, float("-inf"))

    def stopped_since(self, robot: str, said_at: float | None) -> bool:
        """Whether a stop for `robot` was said after `said_at` (main, just before it speaks)."""
        return said_at is not None and self._stopped_since(robot, said_at)

    def to_robot(self, route: Route, text: str, heard_at: float | None = None,
                 began: float | None = None) -> str | None:
        """Focus mode: a line for a robot goes to that robot, which answers it itself. Returns what
        Appy should say if the line named him and he can't do it (refusals.py), else None. `text` is what
        was heard, `route.line` what he's sent. `heard_at`: when it was queued, `began`: when he began
        saying it; one from before the last stop, or that waited over LATE_S, isn't sent, and a stop
        said while he was asked drops what there was to say."""
        robot = self.dummy if route.robot == "dummy" else self.fifi
        if robot is None:
            return
        if robot is self.fifi and not self.fifi.takes_orders:
            return self._for_fifi(route)
        said_at = heard_at if began is None else began
        if said_at is not None and self._stopped_since(route.robot, said_at):
            print(f"[robots] not sent to {robot.name}, said before the stop: {text!r}")
            return
        if heard_at is not None and (waited := self.clock() - heard_at) > LATE_S:
            print(f"[robots] not sent to {robot.name}, it waited {waited:.0f} s: {text!r}")
            return
        # a Dummy that doesn't know follow-ups would take it as an order: his own ear has it, as ever
        if route.follow_up and robot is self.dummy and not self.dummy.link.takes_follow_up:
            print(f"[robots] not sent, this Dummy takes no follow-ups from me: {text!r}")
            return
        r = robot.say(route.line, need_wake=not route.follow_up, follow_up=route.follow_up)
        print(f"[robots] {robot.name} <- {route.line!r}: {r.get('result') or r.get('error')}")
        if route.follow_up:
            if r.get("ok"):
                self.router.exchanged(route.robot)
            return
        if said_at is not None and self._stopped_since(route.robot, said_at):  # while he was asked
            print(f"[robots] stopped since, so nothing more about: {text!r}")
            return
        if (robot is self.dummy and "error" in r  # either form: "can you wake up Dummy" is only
                # known as it was heard, "Dummy?" then "wake up" only as he's sent it
                and ("dummy_power", {"on": True}) in (robot_request(text), robot_request(route.line))):
            self._start_wake()  # "Dummy, wake up" with his app not running: only Appy can
            return
        # just his name: nothing, the sentence would shut the ear on the "wake up" that comes next
        if all(ROBOT[route.robot].fullmatch(w) for w in re.findall(r"\w+", route.line)):
            return
        line = refusal(robot.name, r)
        if line and self.clock() - self.refusals.get(line, -REFUSAL_GAP_S) >= REFUSAL_GAP_S:
            return line

    def _for_fifi(self, route: Route) -> str | None:
        """Focus: a line for Fifi while she takes no orders. What he put in or took out is noted
        (a stop or a wait doesn't matter: it moves nothing), the rest she can't do yet."""
        if load := load_line(route.line):
            line = load_problem(self._load_fifi(*load))
        elif route.follow_up or all(ROBOT["fifi"].fullmatch(w) for w in re.findall(r"\w+", route.line)):
            return None
        elif not self.fifi.online:
            line = refusal(self.fifi.name, {"error": OFFLINE})
        elif maybe_load(route.line):
            line = "I didn't get that, so nothing is noted for Fifi."
        else:
            line = "Fifi doesn't take orders by voice yet."
        if line and self.clock() - self.refusals.get(line, -REFUSAL_GAP_S) >= REFUSAL_GAP_S:
            return line
        return None

    def _load_fifi(self, put_in: list[str], took_out: list[str]) -> dict:
        r = self.fifi.load(put_in, took_out)
        if self.fifi_watch and isinstance(r.get("carrying"), list):
            self.fifi_watch.loaded(r["carrying"])
        print(f"[robots] fifi <- in {put_in}, out {took_out}: {r.get('error') or ('ok' if r.get('ok') else r)}")
        return r

    def refusal_said(self, line: str) -> None:
        """main is saying what to_robot returned: not again for REFUSAL_GAP_S."""
        self.refusals[line] = self.clock()

    # ---------- Dummy's events ----------
    def on_dummy_event(self, ev: dict) -> None:
        self.dummy.on_event(ev)  # a bedtime's park finishing
        kind = ev.get("kind")
        if kind == "heard" and self.put_heard and ev.get("text"):
            self.put_heard(ev["text"])
        elif kind == "stopped" and ev.get("by") != "appy":  # his own ear or his page: he has stopped
            self._note_stop(["dummy"], self.clock() - max(0.0, _num(ev.get("ago"))))
            self.dummy.cancelled.set()  # as in stop()
            print(f"[robots] Dummy was stopped ({ev.get('by')})")
        elif kind == "done":
            with self.lock:
                job = self.jobs.pop(ev.get("id"), None)
                job = job and job[:2]
                if job is None:
                    self.unclaimed[ev.get("id")] = (ev, self.clock())
            if job is not None:
                self._job_done(job, ev)
        elif kind == "live":
            self._live_changed(ev)
        elif kind == "report":
            self.banter.report_came()  # no dig at him for 2 min, answered or not
            self._quiet()
            now = self.clock()
            if self.mode() == "banter" and (rally := self._rally(ev)) is not None:
                text, reply_to, kind_asked = rally
                self.last_report = now
                self.rally_turns.setdefault(text, []).append((reply_to, kind_asked))
                self.queue_turn(text)
            elif self.mode() == "banter" and self.chatty and "round" in ev and ev.get("at") == "appy":
                pass  # chatty: a rally whose roll missed ends quietly. Answered the plain way, the line
                # never reaches him (live 19 Dec: "Fine, have it your way..." said to the room)
            elif self.mode() == "banter" and now - self.last_report >= self.report_gap:
                self.last_report = now
                text = report_text("report", "", ev)
                self.report_turns[text] += 1
                self.queue_turn(text)

    def _rally(self, ev: dict) -> tuple[str, int | None, str] | None:
        """(turn text, reply_to, kind) if Appy answers this report back, else None. Only his
        answers to Appy that say their round (a Dummy with rallies), with Live on."""
        if "round" not in ev or ev.get("at") != "appy" or self._live_off():
            return None
        if ev.get("ended"):
            chance, reply_to = LAST_WORD_CHANCE[self.chatty_level], None
        else:
            chances = RALLY_CHANCE[self.chatty_level]
            n = int(_num(ev.get("round"), 1))
            chance, reply_to = (chances[n - 1] if 1 <= n <= len(chances) else 0.0), ev.get("seq")
        if self.rng.random() >= chance:
            return None
        kind = self._pick_kind()
        return rally_text(ev, kind), reply_to, kind

    def _live_changed(self, ev: dict) -> None:
        """His "live" event: Appy's lines to him wait while it's off; an arm link lost is told."""
        on = ev.get("on")
        self.dummy.link.live = on if isinstance(on, bool) else None
        if on is not False or self.mode() != "banter":
            return
        if "why" in ev:
            lost = ev.get("why") == "link_lost"
        else:  # a Dummy that doesn't say why: his arm gone right now (a quick reconnect is missed)
            lost = self.dummy.state().get("arm") == "lost"
        now = self.clock()
        if lost and now - self.last_live_lost >= LIVE_LOST_GAP_S:
            self.last_live_lost = now
            self.queue_turn(LIVE_LOST_TEXT)

    def dummy_restarted(self) -> None:
        """His app restarted (the pump saw it): his job ids start over at 1, so the old ones would
        claim the new run's jobs, and a waited-for bedtime would cut his power on someone else's.
        Every restart is a break for the pump (a failed poll, or the restart itself): a job sent
        since the last failed poll went to the new run (a wake-up after his app was closed) and
        stays; one sent while the old run still answered is old."""
        breaks = self.pump.breaks
        self.dummy.link.live = None  # the new run's state read says
        with self.lock:
            old = len(self.jobs)
            self.jobs = {k: v for k, v in self.jobs.items() if breaks and v[3] == breaks}
            self.unclaimed = {}
            kept = len(self.jobs)
        bed = self.dummy.forget_jobs(breaks)
        print(f"[robots] Dummy's app restarted: {old - kept} old job{'' if old - kept == 1 else 's'} "
              f"forgotten{' (a bedtime: his power stays on)' if bed else ''}, {kept} kept (sent "
              f"since contact was lost, so the new run's)")
        if bed:
            self._bedtime(False, "his app restarted before he was parked, so his power stays on")

    def _register(self, job_id, kind: str, what: str) -> None:
        if job_id is None:
            return
        with self.lock:
            now = self.clock()
            self.unclaimed = {k: v for k, v in self.unclaimed.items() if now - v[1] <= UNCLAIMED_S}
            early = self.unclaimed.pop(job_id, None)
            # a job never reported (his app closed mid-job) mustn't wait forever: his ids start
            # over at 1 when the app restarts, and an old entry would claim a new job's "done"
            self.jobs = {k: v for k, v in self.jobs.items() if now - v[2] <= JOB_KEEP_S}
            if early is None:
                self.jobs[job_id] = (kind, what, now, self.pump.breaks if self.pump else 0)
        if early is not None:
            self._job_done((kind, what), early[0])

    def _job_done(self, job: tuple, ev: dict) -> None:
        kind, what = job
        if kind == "bed":  # Dummy.on_event finishes it (app closed, power off), then _bedtime
            return
        if kind == "wake" and ev.get("ok") and self.dummy.state().get("arm") == "lost":
            # his wake-up ran with no arm behind it (13 Dec): his own "awake" isn't true
            ev = {**ev, "ok": False, "result": "his app went through the wake-up, but the arm "
                                               "isn't connected to it (the link is lost)"}
        if kind == "wake" or self.mode() == "banter":  # in focus, his own beep was the answer
            self.queue_turn(report_text(kind, what, ev))

    def _bedtime(self, ok: bool, what: str) -> None:
        self.queue_turn(report_text("bed", "", {"ok": ok, "result": what}))

    # ---------- waking up and bedtime, off the turn ----------
    def _in_background(self, work: Callable[[], dict], then: Callable[[dict], None]) -> dict | None:
        """Run `work` in the background. Its answer if it came within QUICK_ANSWER_S; else None,
        and `then` gets the answer whenever it comes."""
        lock = threading.Lock()
        box: dict = {"r": None, "late": False}
        ready = threading.Event()

        def go():
            try:
                r = work()
            except Exception as e:  # never leave a robot half-handled without a word
                r = {"error": f"{type(e).__name__}: {e}"}
            with lock:
                box["r"] = r
                late = box["late"]
            ready.set()
            if late:
                then(r)

        self.run(go)
        ready.wait(QUICK_ANSWER_S)
        with lock:
            if box["r"] is not None:
                return box["r"]
            box["late"] = True
            return None

    def _wake_then(self, r: dict) -> None:
        if "error" in r:
            self.queue_turn(report_text("wake", "", {"ok": False, "result": r["error"]}))
        elif r.get("already"):
            self.queue_turn(report_text("wake", "", {"ok": True}))
        else:
            self._register(r.get("job"), "wake", "wake up")

    def _start_wake(self) -> dict | None:
        r = self._in_background(self.dummy.wake_up, self._wake_then)
        if r is not None and "error" not in r and not r.get("already"):
            self._register(r.get("job"), "wake", "wake up")
        return r

    def wake_for_hub(self) -> dict:
        """The Lab Hub's wake-up (POST /api/tablet/hub/dummy, only with APPY_HUB_WAKE=1). It is
        dummy_power(on=true)'s wake-up and it MOVES THE ARM: his outlets on, his app, Live on,
        the start pose and a stretch. Run to the end on the caller's thread (the hub's own), so the
        board shows it as waking until it's done; its outcome is said like the tool's (a turn when
        he has stretched, or when it failed). Nothing is said when he was already awake, or when a
        wake-up or bedtime was already running (`busy`: that one says its own outcome). A tap is
        Tudor's own hand, so focus mode doesn't stop it (focus only keeps the model from driving
        him)."""
        if self.dummy is None:
            return {"error": "Dummy isn't set up."}
        try:
            r = self.dummy.wake_up()
        except Exception as e:  # never leave a wake-up half-handled without a word
            r = {"error": f"{type(e).__name__}: {e}"}
        if r.get("error") == DUMMY_BUSY:
            return {**r, "busy": True}
        if not r.get("already"):
            self._wake_then(r)
        return r

    def dummy_busy(self) -> bool:
        """A wake-up or bedtime is running (the hub answers a tap with 409 then)."""
        lock = getattr(self.dummy, "lock", None)
        return bool(lock is not None and lock.locked())

    def _bed_then(self, r: dict) -> None:
        if "error" in r:
            self._bedtime(False, r["error"])
        elif "done" in r:
            self._bedtime(True, r["done"])
        else:
            self._register(r.get("job"), "bed", "bedtime")

    # ---------- the tools ----------
    def schemas(self) -> list[dict]:
        """The robot tools for the model: Dummy's when he's set up, fifi's once she's online."""
        out = []
        if self.dummy is not None:
            out += [
                _schema("dummy", (
                    "Pass on to Dummy (the robot arm on the workbench) what Tudor wants him to do, as a "
                    "short command in Tudor's words: 'pick up the pliers', 'bring it to me', 'put it "
                    "down', 'up 3 cm', 'turn left', 'open', 'wave', 'start pose'. Only when Tudor asks "
                    "for it. A pick or a gesture takes a while: you'll be told when he's done."),
                    {"say": {"type": "string", "description": "The command for Dummy."}}, ["say"]),
                _schema("dummy_power", (
                    "Wake Dummy up (on=true: power, his app, Live on, start pose) or put him to bed "
                    "(on=false: park, go limp, power off). Only when Tudor asks."),
                    {"on": {"type": "boolean"},
                     "tudor_says_parked": {"type": "boolean", "description": (
                         "Only with on=false, and only if Tudor himself just said Dummy is parked "
                         "or limp: cuts his power even with his app closed. Never on your own guess.")}},
                    ["on"]),
                STATUS_SCHEMA,
                _schema("robot_chatty", (
                    "Chatty test mode, for debugging you and Dummy together: 'max' (no gaps: you "
                    "spar with him on every turn and answer every reaction of his), 'test' (short "
                    "gaps) or 'off' (normal). Only when Tudor asks to change it."),
                    {"level": {"type": "string", "enum": list(CHATTY_LEVELS)}}, ["level"]),
            ]
        elif self.fifi.online:
            out.append(STATUS_SCHEMA)
        if self.fifi.online:
            out.append(LOAD_SCHEMA)
        if self.fifi.online and self.fifi.takes_orders:
            out.append(_schema("fifi", (
                "Pass on to fifi (the small desk robot) what Tudor wants: 'bring it to desk 2', "
                "'come to desk 1', 'go home'. Only when Tudor asks."),
                {"say": {"type": "string"}}, ["say"]))
        return out

    @staticmethod
    def _said_stop(name: str, what: str) -> str:
        print(f"[robots] not sent to {name}, asked before the stop: {what!r}")
        return _json({"error": SAID_STOP})

    def tool_dummy(self, say: str) -> str:
        self._tudor_asked = True
        if self.mode() == "focus":
            return _json({"error": FOCUS_ERROR})
        if self.dummy is None:
            return _json({"error": "Dummy isn't set up."})
        say = str(say or "").strip()
        if not say:
            return _json({"error": "Say what Dummy should do, like 'pick up the pliers' or 'up 3 cm'."})
        heard = said_to_dummy(say)  # as he knows it ("you did great" -> "good job"; an order without its thanks)
        if stop_target(say) or stop_target(heard):  # never behind the wait below: straight out
            # said in this turn: what he asked for after it, in the same breath, still goes
            self.stop(["dummy"], min(self._turn_said, self.clock()))
            return _json({"ok": True, "done": "stopped"})
        say = heard
        # praise, thanks or a scold is his reaction, not a job: it never waits for one or cuts one
        # off (his gesture waits out a pick; his mood hears it at once), and no "finished" turn
        cheer = is_cheer(say)
        st = self.dummy.state() if cheer else self.dummy.wait_idle()
        if cheer and st.get("moving") and not st.get("busy"):  # a step settling: a moment, then his gesture
            st = self.dummy.wait_idle()
        if why := self.dummy.can_drive(st):
            offer = {}
            if why.startswith("Live is off"):  # his to decide, but say how (Dec 2026: "Live is off", and that was it)
                offer = {"note": "Offer to wake Dummy up: that turns Live on. Only if he says yes: "
                                 "dummy_power (on=true), then this again once you're told he's up."}
            return _json({"error": why, **offer})
        if st.get("busy") and not cheer:  # still on the last job: a new command would cut it off (mid-carry)
            return _json({"error": "Dummy is still busy with the last thing. Say \"Dummy, stop\" "
                                   "first if he should drop it."})
        if self._stopped_since("dummy", self._turn_said):  # here: he may say it during the wait too
            return self._said_stop("Dummy", say)
        r = self.dummy.say(say)
        if "error" in r:
            return _json({"error": r["error"]})
        if cheer and r.get("kind") == "command":
            if not r.get("ok"):
                return _json({"ok": True, "heard": f"Dummy heard it, but couldn't show it now: {r.get('result')}"})
            return _json({"ok": True, "done": r.get("result")})
        if not r.get("ok"):
            if r.get("kind") == "unknown" and _TWO_ORDERS.search(say):
                return _json({"error": "Dummy takes one order at a time, so he did none of that. Call this once "
                                       "for each, in order: the next one waits for the one before."})
            return _json({"error": f"Dummy: {r.get('result')}"})
        if r.get("pending"):
            self._register(r.get("id"), "do", say)
            return _json({"ok": True, "dummy": f"on it: {r.get('result')}",
                          "note": "He's doing it now: don't say it's done, you'll be told when he finishes."})
        return _json({"ok": True, "done": r.get("result")})

    def tool_dummy_power(self, on=True, tudor_says_parked=False) -> str:
        self._tudor_asked = True
        if isinstance(on, str):
            on = on.strip().lower() in ("true", "on", "1", "yes")
        if isinstance(tudor_says_parked, str):
            tudor_says_parked = tudor_says_parked.strip().lower() in ("true", "on", "1", "yes")
        unheard = bool(tudor_says_parked) and not self._tudor_says_parked()
        tudor_says_parked = bool(tudor_says_parked) and not unheard
        if self.mode() == "focus":
            return _json({"error": FOCUS_ERROR})
        if self.dummy is None:
            return _json({"error": "Dummy isn't set up."})
        if self._stopped_since("dummy", self._turn_said):
            return self._said_stop("Dummy", "wake up" if on else "go to bed")
        if on:
            r = self._start_wake()
            if r is None or (r.get("ok") and not r.get("already")):
                return _json({"ok": True, "waking": "Waking Dummy up: power, his app, then Live. It takes "
                                                    "about 20 s; you'll be told when he's up, so don't "
                                                    "say he's awake yet."})
            if r.get("already"):
                return _json({"ok": True, "already": "Dummy is already awake and Live is on."})
            return _json({"error": r["error"]})
        r = self._in_background(lambda: self.dummy.put_to_bed(tudor_says_parked=tudor_says_parked),
                                self._bed_then)
        if r is None:
            return _json({"ok": True, "going": "Putting Dummy to bed. You'll be told when it's done."})
        if "error" in r:
            if unheard:
                return _json({"error": r["error"] + " (tudor_says_parked only counts when Tudor himself "
                                                    "says he's parked or limp, and he hasn't: ask him.)"})
            return _json({"error": r["error"]})
        if "done" in r:
            return _json({"ok": True, "done": r["done"]})
        self._register(r.get("job"), "bed", "bedtime")
        return _json({"ok": True, "going": "Dummy is parking, then going limp; then his power goes "
                                           "off. You'll be told when it's done."})

    def tool_robot_chatty(self, level: str = "max") -> str:
        level = str(level or "").strip().lower()
        if level not in CHATTY_LEVELS:
            return _json({"error": f"No chatty level {level!r}: it's off, test or max."})
        self.set_chatty(level)
        return _json({"ok": True, "chatty": level, "note": {
            "max": "Chatty test mode is at max: no gaps between your lines to Dummy and his "
                   "reactions. Safety rules unchanged. Tell Tudor in one short line.",
            "test": "Chatty test mode is on (short gaps). Tell Tudor in one short line.",
            "off": "Chatty test mode is off: back to normal. Tell Tudor in one short line."}[level]})

    def outlet_guard(self, outlet: str, on) -> str | None:
        """Why the power strip mustn't cut this outlet now, or None: Dummy's outlet (or all of them)
        off while he holds himself up would drop the arm."""
        if isinstance(on, str):  # "false" is a non-empty string: read it as power_strip does
            from power_strip import _TRUE
            on = on.strip().lower() in _TRUE
        if self.dummy is None or on or str(outlet).strip().lower() not in ("dummy", "all"):
            return None
        st = self.dummy.state()
        if st.get("limp"):
            return None
        if "error" in st:  # his app closed: he may still hold himself up, and only Tudor can tell
            if self._tudor_says_parked():
                return None
            return ("Nothing was switched: his outlet is still on. Dummy's app isn't running, so I "
                    "can't tell whether he's limp: cutting his power could drop the arm. If Tudor says "
                    "he's parked or limp, use dummy_power with on=false and tudor_says_parked=true; "
                    "otherwise tell him the outlet is still on.")
        return ("Dummy is awake and holding himself up: cutting his power would drop the arm. "
                "Use dummy_power with on=false: he parks and goes limp first.")

    def _tudor_says_parked(self) -> bool:
        """His word, not the model's: this message of Tudor's says Dummy is parked or limp."""
        text, source = self._turn
        return source in TUDOR_SOURCES and says_parked(text)

    def tool_robot_status(self, robot: str = "dummy") -> str:
        robot = str(robot or "dummy").strip().lower()
        if robot == "fifi":
            self._fifi_talk = self.clock()
            return _json({"fifi": self.fifi_watch.status() if self.fifi_watch else OFFLINE})
        if self.dummy is None:
            return _json({"error": "Dummy isn't set up."})
        st = self.dummy.state()
        if "error" in st:
            return _json({"dummy": "his app isn't running (he's off or asleep)"})
        arm = {"up": "connected", "sim": "simulated (no arm)", "lost": "not connected"}
        lost = st.get("arm") == "lost"  # live and awake on a lost link are his app's, not his
        out = {"live": st.get("live"), "awake": bool(st.get("awake")) and not lost,
               "busy": st.get("busy"), "holding": st.get("held"),
               "arm": arm.get(st.get("arm"), st.get("arm")),
               "takes_orders": bool(st.get("live")) and not lost and self.mode() == "banter",
               "chatty": self.chatty_level}
        notes = []
        if st.get("debug"):  # his page's "No limits" (debugging): set there only, never by Appy
            out["debug"], out["hand_check"] = True, st.get("hand_check") is not False
            notes.append("Debug mode is on in his app: no limits on his reactions and idle moves"
                         + ("" if out["hand_check"] else ", and his hand check is OFF: he moves even "
                            "with a hand near him") + ".")
        if lost:
            out["note"] = ("His app is open but has lost the arm (its power was likely cut), so he "
                           "can't move. To wake him up, use dummy_power with on=true: it powers "
                           "the arm back on.")
        if notes:
            out["note"] = " ".join(([out["note"]] if "note" in out else []) + notes)
        return _json({"dummy": out})

    def tool_fifi_load(self, put_in=None, took_out=None) -> str:
        put_in, took_out = _names(put_in), _names(took_out)
        if not put_in and not took_out:
            return _json({"error": "Nothing named: what did he put in or take out?"})
        self._fifi_talk = self.clock()
        r = self._load_fifi(put_in, took_out)
        if r.get("error") == UNSURE:
            return _json({"error": "Lost Fifi halfway, so nobody knows whether this is noted. Tell Tudor to check "
                                   "her screen before he says it again."})
        if "error" in r:
            return _json({"error": "Fifi is off or out of reach, so this is NOT noted. Tell Tudor."
                          if r["error"] == NO_ANSWER else r["error"]})
        out = {"ok": bool(r.get("ok")), "carrying": carried(r)}
        if r.get("not_found"):
            out["not_in_her"] = r["not_found"]
            out["note"] = "Not on her list, so nothing changed for it. Tell Tudor that."
        if r.get("no_room"):
            out["no_room_for"] = r["no_room"]
        if not out["ok"] and len(out) == 2:
            out["note"] = "Not all of it was noted: compare with what she's carrying."
        return _json(out)

    def tool_fifi(self, say: str) -> str:
        if self.mode() == "focus":
            return _json({"error": "Focus mode: Tudor talks to fifi himself."})
        if self._stopped_since("fifi", self._turn_said):
            return self._said_stop("fifi", str(say or ""))
        r = self.fifi.say(str(say or ""))
        if "error" in r:
            return _json({"error": r["error"]})
        return _json({"ok": bool(r.get("ok")), "fifi": r.get("result")})
