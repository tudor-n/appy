"""The lite Appy: the board's stand-in while the workstation is off.

It runs all the time on the lab board's laptop (repo lab-hub), beside hub-server, which decides
who the board's Appy is and tells it with POST /api/tablet/hub/role (this machine only). It's the
same Appy (agent, prompt, memory, desk, printer, strips, the board's cards and chat) without what
needs the workstation: ears, cameras, the desktop, Claude sessions, Dummy. Music is his own, on the TV
(lite_music.py), once the laptop is logged in to Spotify. His voice is made on the Mac mini and played on
the TV too (lite_voice.py), once that's set up.

- **Standby** (`Role`): the workstation's Appy is there. No turn, no announcement, no model, memory,
  desk or strip call; only the printer's connection and the NAS and Mac cards stay warm. A message
  or a tick from the board is refused (409): hub-server sends those to the active one.
- **Active**: typed chat, and print news and reminders while Tudor is there. There are no zones:
  the board's screensaver says whether he is (`here`, Tudor 2026-12-22). On: all of it is held.
  A song playing pauses with it. Off: what was held is told in one message. "Told" means shown with the screensaver off.
- hub-server repeats the role every few seconds; silent for LEASE_S, lite is on standby again.
- After an unplanned takeover (the workstation went silent rather than saying goodbye) nothing is
  announced for QUIET_S: he may still be there behind a Wi-Fi drop, telling the same things.
- Dummy's outlet can't be switched off here: he may be holding himself up, and without his server
  nobody can see whether he's limp.

What the two Appys tell each other is handover.py. Needs only requirements-lite.txt.
Design: lab-hub docs/superpowers/specs/2026-12-22-lite-appy-design.md.
"""
from __future__ import annotations

import json
import math
import os
import queue
import re
import signal
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from dotenv import load_dotenv

import address
import farewell
import lab_hosts
import lab_hub as lab_hub_pkg
import startup
import tablet as tablet_pkg
import tools
from agent import Agent, model_client
from alarms import Alarms, reminder_lines
from compaction import COMPACT_AT, CONTEXT_TOKENS, SUMMARY_MAX, SUMMARY_PREFIX, TAIL_BUDGET, split
from desk_attach import SpecAttacher
from desk_client import DeskClient, projects_block
from desk_view import DeskView
from handover import Handover
from handwriting import Reader, artist_hints
from led_strip import LedStrip
from lite_music import LiteMusic
from lite_voice import LiteVoice, NoVoice
import prompt_parts
from memory_client import MemoryClient
from memory_review import MemoryReview
from note_attach import NoteAttacher, combine
from power_strip import ALL, PowerStrip
from printer import Printer
from printer_news import PrinterNews
from robots.fifi import Fifi
from robots.fifi_battery import Battery
from robots.fifi_watch import FifiWatch
from self_block import self_block
from session_log import NullLogger, SessionLogger
from status import StatusTracker
from ui_bridge import VALID_EFFORTS, UiBridge

HOST, PORT = "127.0.0.1", 8005  # 8003 is the workstation Appy's, 8004 his Claude Code listener's
DATA = Path.home() / ".local/share/appy-lite"
LEASE_S = 30.0
QUIET_S = 60.0
ALARMS_EVERY_S = 30.0
FIRST_ALARMS_S = 7 * 86400.0  # his very first run: a reminder due longer ago than this isn't news
LOAD_EVERY_S = 60.0       # memory or the desk couldn't be read at a takeover: tried again this often
TICK_S = 0.5
STANDBY_CARDS = ("printer", "nas", "mac", "drops")  # the ones read on standby too
OFFERED = ("get_weather", "set_mode")               # of tools.TOOL_SCHEMAS; the rest is music
KEEP_DUMMY_ON = ("Dummy's outlet stays on while the workstation is off: he may be holding himself "
                 "up, and nobody can check that he's limp.")
# Why the workstation's Appy is away, as hub-server sees it (Lite.away): the machine is off, or it's on
# and only he is closed
OFF = "Tudor's workstation is off"
CLOSED = "Tudor's workstation is on, but the Appy on it is closed"
NO_MUSIC = "I can't play music from here. The Appy on your workstation can, once he's back."
# about music, but not a clear command: the model answers, told again right by the question
ABOUT_MUSIC = re.compile(r"\b(?:music|songs?|tracks?|albums?|playlists?|spotify|riff|tunes?|play(?:ing)?"
                         r"|pause|resume|unpause|skip|volume|louder|quieter|jazz|rock|metal|pop|rap|techno|lo-?fi"
                         r"|put\s+(?:on|some))\b", re.IGNORECASE)
NO_MUSIC_HINT = ("[You have no music here: nothing plays, and you can't start, change or stop it. If he's "
                 "asking for that, say it needs the Appy on the workstation, who isn't running.]")
# Dummy himself, not his outlet or his project on the desk. Asked to wake him, the model says he's up,
# or switches his outlet on for "dummy, wave" (live, and measured on it: 22 Dec 2026)
ABOUT_DUMMY = re.compile(r"\bdummy\b", re.IGNORECASE)
DUMMY_ELSEWHERE = re.compile(r"\b(?:outlet|socket|plug|power|strip|(?:turn|switch)(?:ed)?|on|off|project|tasks?|specs?|notes?|todo"
                             r"|to-?do|ideas?|remind\w*|add|log|bugs?|parts?|desk|remember|forget|left|print\w*|fix\w*"
                             r"|finish\w*|done)\b", re.IGNORECASE)
DUMMY_HINT = ("[Dummy can't be reached from here: he runs with the Appy on the workstation, who is away. You can't wake him, "
              "move him, put him to sleep, tell him anything or know how he is; if that's what this asks, say so "
              "plainly and call nothing.]")
# Typed while he's talking, this only means him: the next "stop" is the music's again
HUSH = re.compile(r"(?:(?:ok(?:ay)?|appy|please|just)[\s,]+)*(?:stop(?:\s+(?:it|talking))?|quiet|be\s+quiet|hush|shh+|shush"
                  r"|shut\s+up|enough|that's\s+enough)(?:[\s,]+(?:appy|please|now))*[\s.!]*", re.IGNORECASE)
BYE_S = 15.0  # the board goes to sleep once his goodbye was heard, or after this
THERE = "on the workstation or here"  # where the chat handed over was had
SUMMARY_KEPT_S = 6 * 3600.0  # a stint this long after the last one starts without its summary
JUST_LEFT = "The workstation's back, so the full me has the board again. Send me that once more?"
STANDBY = "the workstation's Appy is here: this one is on standby"

LITE_PROMPT = (
    "[Right now]\n"
    "{away}, so you're running as a lite version of yourself on the lab "
    "board's laptop, on the big TV. You're the same Appy. He types to you from his phone and {answers}. "
    "You have the desk, memory, the "
    "weather, the 3D printer{music} and the strips. You can't {no_music}see his screen, open apps, take "
    "screenshots, read the whiteboard, check Claude Code or move Dummy until the Appy "
    "there is back. If he asks for one of those, say so in a few plain words; never pretend you did it. "
    "Don't bring any of this up unless it matters to what he asked."
)


def lite_prompt(music: bool, away: str = OFF, voice: bool = False) -> str:
    answers = ("hears your answers from the TV, and reads them there: you have no ears here" if voice else
               "reads your answers on the TV: you have no voice and no ears here")
    return LITE_PROMPT.format(away=away, answers=answers, music=", music (it plays on the TV)" if music else "",
                              no_music="" if music else "play music, ")


def drop_summary(messages: list[dict]) -> None:
    """The compaction summary out of the history, if there is one."""
    if len(messages) >= 3 and str(messages[1].get("content") or "").startswith(SUMMARY_PREFIX):
        del messages[1:3]


def _plain(lines: str) -> str:
    """The announcement's facts as they are, for when there's no model to word them."""
    facts = [line.removeprefix("- ").replace(" (a reminder he set)", "") for line in lines.split("\n")]
    return " ".join(fact[:1].upper() + fact[1:] + "." for fact in facts)


class GuardedStrip:
    """The power strip, except that nothing switches Dummy's outlet off."""

    def __init__(self, strip: PowerStrip):
        self._strip = strip

    def __getattr__(self, name):
        return getattr(self._strip, name)

    def switch(self, outlet: str, on) -> str:
        off = (on.strip().lower() not in ("true", "on", "1", "yes")) if isinstance(on, str) else not on
        name = str(outlet).strip().lower()
        if off and "dummy" in self._strip.names and name in ("dummy", ALL):
            return json.dumps({"error": KEEP_DUMMY_ON})
        return self._strip.switch(outlet, on)


class Role:
    """Whether this is the board's Appy now, and whether Tudor is there. Thread-safe."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._active = self._here = False
        self._until = self._quiet_until = 0.0

    def update(self, active: bool, here: bool, planned: bool) -> None:
        with self._lock:
            now = self._clock()
            was = self._active and now < self._until
            self._active, self._here, self._until = active, here, now + LEASE_S
            if active and not was:
                self._quiet_until = now if planned else now + QUIET_S

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active and self._clock() < self._until

    @property
    def here(self) -> bool:
        """The screensaver is off. Unknown counts as on (he isn't there)."""
        with self._lock:
            return self._here and self._active and self._clock() < self._until

    @property
    def in_view(self) -> bool:
        """The screensaver was off when last heard, whoever's board it is by now: what's on the
        screen is seen."""
        with self._lock:
            return self._here

    def may_announce(self) -> bool:
        with self._lock:
            now = self._clock()
            return self._active and self._here and self._quiet_until <= now < self._until


class Lite:
    """Everything is handed in, so tests run it on fakes. `step()` runs one queued thing (the
    worker thread's loop), `tick()` looks for something to announce (the ticker's)."""

    def __init__(self, *, client, model: str, prompt: str, memory: MemoryClient | None = None,
                 printer: Printer | None = None, power_strip=None, led_strip=None, music=None, voice=None, hosts=(),
                 env=os.environ, data: Path = DATA, clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = datetime.now, preheat: bool = True, fifi: Fifi | None = None):
        self.base_prompt, self.model, self.memory = prompt, model, memory
        self.printer, self.data, self.clock, self.now = printer, Path(data), clock, now
        self.music = music  # lite_music.LiteMusic, or None: not set up
        self.voice = voice or NoVoice()  # lite_voice.LiteVoice
        self._preheat = preheat
        self.version = startup.read_version()
        self.role = Role(clock)
        self.turns: queue.Queue[tuple] = queue.Queue()
        self.away = self._said_away = OFF
        self._parts = None             # the prompt, given why the workstation is away
        self._facts_last = prompt_parts.facts_last(env)
        self.review: MemoryReview | None = None  # one per stint: it asks the Mac now and then
        self._away_at = -math.inf      # when the last stint ended
        self._was_active = False       # on the worker's side: what it last prepared for
        self._busy = False             # an announcement is queued or being made
        self._allowed, self._alarms_at = False, 0.0
        self._loaded, self._loading, self._load_at = False, False, 0.0
        self._uploading = threading.Lock()
        self._stop = threading.Event()
        self._role_lock = threading.Lock()
        self._told_active = False
        effort = env.get("REASONING_EFFORT", "none").strip().lower()
        self.effort = effort if effort in VALID_EFFORTS else "none"
        # whether the mode and effort come from him or from the workstation's Appy: just started,
        # they're only defaults, and handed over they'd replace the ones the workstation has
        self._settings_his = False

        self.ui = UiBridge(on_user_text=self._typed, on_set_effort=self._set_effort,
                           get_effort=lambda: self.effort, get_mode=tools.current_mode,
                           on_memory_decision=lambda *a: self.review and self.review.decide(*a),
                           on_memory_undo=lambda commits=None: self.review and self.review.undo(commits),
                           on_memory_auto_approve=lambda on: self.review and self.review.set_auto_approve(on),
                           on_compact=lambda: self.turns.put(("compact",)),
                           on_desk_done=lambda i: self.desk and self.desk.clicked_done(i),
                           on_desk_undone=lambda i: self.desk and self.desk.clicked_undone(i),
                           on_desk_open=lambda s, p: self.desk and self.desk.clicked_open(s, p),
                           on_desk_projects=lambda: self.desk and self.desk.clicked_projects(),
                           on_desk_undo=lambda c: self.desk and self.desk.undo(c))
        self.status = StatusTracker(self.ui.status)
        self.titles = address.Address()
        self.voice.here, self.voice.on_audio = lambda: self.role.here, self._audio

        self.desk_client = DeskClient.from_memory(memory)
        self.desk = self.specs = self.notes = None
        if self.desk_client:
            self.desk = DeskView(self.desk_client, self.ui, on_projects=self._projects)
            self.specs = SpecAttacher(self.desk)
        self.power = GuardedStrip(power_strip) if power_strip else None
        tools.set_memory(memory)
        tools.set_desk(self.desk)
        tools.set_power_strip(self.power)
        tools.set_led_strip(led_strip)
        tools.set_printer(printer)
        tools.set_dj(music.dj if music else None)
        if music:
            music.on_card = self.ui.widget
            music.set_memory(memory)

        self.news = None
        if printer:  # nobody is ever "present" to it: it keeps the news, tick() tells it
            self.news = PrinterNews(lambda source, text: None, tools.current_mode, lambda: False,
                                    printer.told, clock=clock, current=printer.summary)
            printer.on_event = self._print_event
        self.alarms = None
        if self.desk_client and env.get("APPY_ALARMS", "1").strip() != "0":
            self.alarms = Alarms(agenda=self.desk_client.agenda, is_present=self.role.may_announce,
                                 mode=tools.current_mode, queue=lambda text: None,
                                 store=self.data / "alarms.json", clock=now, first_run_s=FIRST_ALARMS_S)

        schemas = ([s for s in tools.TOOL_SCHEMAS if music or s["function"]["name"] in OFFERED]
                   + (tools.MEMORY_TOOL_SCHEMAS if memory else [])
                   + (tools.DESK_TOOL_SCHEMAS if self.desk else [])
                   + (self.power.schemas() if self.power else [])
                   + (led_strip.schemas() if led_strip else [])
                   + (printer.schemas() if printer else []))
        self.offered = {s["function"]["name"] for s in schemas}
        self.agent = Agent(
            client, model=model, temperature=float(env.get("TEMPERATURE", "0.6")),
            system_prompt=prompt, tools=schemas, run_tool=self._run_tool, speaker=self.voice,
            ui=self.ui, status=self.status, on_tool_result=self._tool_card,
            stale_tools=tools.STALE_TOOLS, log=NullLogger(),
            compact_at=int(env.get("COMPACT_AT", str(COMPACT_AT))),
            tail_budget=int(env.get("TAIL_BUDGET", str(TAIL_BUDGET))),
            summary_max=int(env.get("SUMMARY_MAX", str(SUMMARY_MAX))),
            context_limit=int(env.get("CONTEXT_TOKENS", str(CONTEXT_TOKENS))),
            pinned_expression=tools.pinned_expression)

        # Fifi is on the WiFi by herself, so her card works without the workstation. Only the card: no
        # tool and no word about her battery
        self.fifi_watch = FifiWatch(fifi, Battery(self.data / "fifi_battery.json"),
                                    active=lambda: self.role.active) if fifi and fifi.online else None
        self.tablet = tablet_pkg.build(env={}, root=self.data)
        self.hub = lab_hub_pkg.build({}, version=self.version, tablet=self.tablet, printer=printer,
                                     dj=music.dj if music else None,
                                     desk=self.desk_client, led_strip=led_strip,
                                     power_strip=self.power, hosts=list(hosts), fifi_watch=self.fifi_watch)
        self.hub.reader = Reader(client, model, lambda: artist_hints(getattr(self.music, "library", None)))
        self.hub.drop_source("dummy")  # his server is on the workstation: unknown, not down
        self.hub.gate = lambda name: self.role.active or name in STANDBY_CARDS
        self.hub.allow = self._only_active
        self.hub.on_role = self.on_role
        self.hub.feed = lab_hub_pkg.UiFeed(self.ui)
        self.hub.feed.allow = self._only_active
        if self.desk:
            self.hub.desk_build = lambda slug, part: self.desk._build("project", None, slug, part, fresh=False)
        self.hub.handover = self.handover = Handover(
            mode=lambda: tools.current_mode() if self._settings_his else None,
            effort=lambda: self.effort if self._settings_his else None,
            told=printer.told if printer else None, alarms=self.alarms,
            on_exchange=lambda entries: self.turns.put(("handover", entries)),
            on_chat=lambda entries: (self.hub.feed.take(entries), self.hub.take(entries)),
            on_settings=self._adopt, on_told=lambda job, kind: self.news and self.news.told(job, kind),
            on_news=lambda event: self.news and self.news.take_over(event),
            adopt="always")
        self.handover.news = self.news
        if music:
            self.handover.song = lambda: music.carry.export() if self.role.active else None
            self.handover.on_song = lambda song: music.carry.receive(song, play=False)
            music.carry.touch = self.handover.touch
        for tap in (self.hub.on_ui, self.hub.feed.on_ui, self.handover.on_ui):
            self.ui.add_tap(tap)

    # -- hub-server's side -----------------------------------------------------------------------
    def _only_active(self) -> None:
        if not self.role.active:
            raise LookupError(STANDBY)

    def on_role(self, body: dict) -> dict:
        active, here, planned = (body.get(k) for k in ("active", "here", "planned"))
        if not (isinstance(active, bool) and isinstance(here, bool)):
            raise ValueError("active and here must be true or false")
        if isinstance(body.get("machine"), bool):
            self.away = CLOSED if body["machine"] else OFF
        if isinstance(body.get("voice"), bool):  # the board's voice button
            self.voice.enabled = body["voice"]
        with self._role_lock:
            new = active and not self.role.active
            self.role.update(active, here, planned is not False)
            if not (self.voice.enabled and self.role.here):
                self.voice.cut()
            self._follow_role()
        cards = body.get("cards")  # the other Appy's last ones, so none is empty until it's read
        if new and isinstance(cards, dict):
            for name, value in cards.items():
                if name not in STANDBY_CARDS and name != "music":  # that song ended with him
                    self.hub.seed(name, value)
            fifi = cards.get("fifi")
            if self.fifi_watch and isinstance(fifi, dict) and fifi.get("charging") is True:
                self.fifi_watch.battery.carry_on_charging()
        return {"ok": True, "active": self.role.active}

    def _follow_role(self) -> None:  # with self._role_lock held
        """The worker gets ready for the board, or puts things away, between turns."""
        if self.role.active != self._told_active:
            self._told_active = self.role.active
            print(f"[lite] {'the board is his' if self._told_active else 'standby'}")
            if not self._told_active:
                self.hub.expire()
            self.turns.put(("role", self._told_active))

    # -- the board's side ------------------------------------------------------------------------
    def _typed(self, text: str) -> None:
        self.status.queue_turn()  # first: the worker may take it at once
        talking = self.voice.cut()
        self.turns.put(("hush" if talking and HUSH.fullmatch(text.strip()) else "text", text))

    def _audio(self, state: str) -> None:
        """His voice: about to be heard, heard, or done. The music is quieter meanwhile."""
        self.status.set_audio(state)
        if self.music and state != "queued":
            (self.music.ducker.hold if state == "playing" else self.music.ducker.release)("appy")

    def _print_event(self, event) -> None:
        self.news.event(event)
        self.handover.touch()  # kept for him: the workstation's Appy may be the one to say it

    def _set_effort(self, value: str) -> None:
        self.effort, self._settings_his = value, True
        self.ui.effort(value)
        self.handover.touch()

    def _adopt(self, mode: str, effort: str) -> None:
        self._settings_his = True
        if mode in tools.VALID_MODES and mode != tools.current_mode():
            tools.set_mode(mode)
            self.ui.mode(mode)
        if effort in VALID_EFFORTS and effort != self.effort:
            self.effort = effort
            self.ui.effort(effort)

    def _projects(self, projects: list) -> None:
        tools.set_desk_projects(projects)
        if self.specs:
            self.specs.refresh()

    def _run_tool(self, name: str, arguments: str) -> str:
        if name not in self.offered:
            return json.dumps({"error": f"{name} needs the Appy on the workstation. {self.away}."})
        return tools.run_tool(name, arguments)

    def _memory_changed(self, line: str) -> None:
        """Undone, approved or edited on the board, or saved by the Mac itself (the review's thread)."""
        self.agent.note_memory_change(line)
        if notes := self.notes:
            notes.refresh()
        if self.music:
            self.music.note.refresh()

    def _tool_card(self, name: str, result: str) -> None:
        if self.review:  # the "Remembered: ..." pill, with Undo
            self.review.tool_committed(name, result)
        if name == "get_weather" and (card := tools.weather_card(result)):
            self.ui.widget(card)
        if self.music and (card := self.music.dj.music_card(name, result)):
            self.ui.widget(card)
        if name == "set_mode":
            self._settings_his = True
            self.ui.mode(tools.current_mode())
        if name in ("memory_remember", "memory_forget", "music_dislike") and self.notes:
            threading.Thread(target=self.notes.refresh, daemon=True).start()
        if name in ("memory_remember", "memory_forget") and self.music:  # the music note may have changed
            threading.Thread(target=self.music.note.refresh, daemon=True).start()
        if name in ("desk_add", "desk") and self.specs:
            for project in self.desk.projects():  # a spec may have changed: attach it afresh
                self.specs.changed(str(project.get("slug") or ""))

    # -- the worker: one thing at a time -----------------------------------------------------------
    def step(self, timeout: float | None = None) -> bool:
        """Runs the next queued thing; False when nothing came in `timeout` seconds."""
        try:
            kind, *rest = self.turns.get(timeout=timeout) if timeout else self.turns.get_nowait()
        except queue.Empty:
            return False
        if kind == "role":
            self._prepare() if rest[0] else self._put_away()
        elif kind == "handover":
            self.agent.take_over(rest[0], where=THERE)
            self._compact() if self.role.active else self._trim()
        elif kind == "load":
            try:
                if self._was_active and not self._loaded and self.role.active:
                    self._load()
            finally:
                self._loading = False
        elif kind == "compact":
            if self.role.active:
                if self.agent.maybe_compact(force=True):
                    self._load(again=True)
                self.agent.report_context()
        elif kind in ("text", "hush"):
            if self.role.active and kind == "hush":  # "stop", and he did: no model for that
                self.status.begin_turn(queued=True)
                self.agent.record_said(rest[0], "Okay.", "neutral", stamp=self._stamp())
                self.status.set_phase("idle")
            elif self.role.active:
                self._answer(rest[0])
            else:  # the board was handed back while this waited: nothing runs on standby
                self.status.begin_turn(queued=True)
                self.ui.response(JUST_LEFT)
                self.status.set_phase("idle")
        elif kind == "announce":
            self._announce(*rest)
        return True

    def _prepare(self) -> None:
        """The board is his: the memory, the projects and the log of this stint."""
        if self._was_active or not self.role.active:
            return
        self._was_active = True
        if self.clock() - self._away_at >= SUMMARY_KEPT_S:
            drop_summary(self.agent.messages)  # "getting the gripper print done tonight", days ago
        if self.music:
            self.music.wake()
        self.agent.log = log = SessionLogger(self.data / "logs")
        log.start(model=self.model, effort=self.effort)
        if self.memory:
            self.memory.session_id = self.desk_client.session_id = log.session_id
            self.review = MemoryReview(self.memory, self.ui.memory_proposals, self.ui.memory_committed,
                                       emit_error=self.ui.memory_error, emit_settings=self.ui.memory_settings,
                                       on_change=self._memory_changed)
            self.review.start()
        self._trim()
        self._load()
        if self._preheat:
            tools.prefetch()

    def _load(self, again: bool = False) -> None:
        """His memory and projects, into the prompt. What the Mac didn't answer is asked for again
        later (tick): a stint can last weeks, and after a power cut he's up before the Mac.
        `again`: after a compaction, which dropped the notes attached before and what he was told to
        remember or forget (the model's cache is gone then anyway); no answer keeps what's there."""
        context = self.memory.context() if self.memory else None
        if again and self.memory and context is None:
            if self.notes:
                self.notes.forget_attached()
            self.specs = SpecAttacher(self.desk) if self.desk else None
            self.agent.note_attacher = combine(self.notes, self.specs)
            return
        projects = self.desk.refresh_projects() if self.desk else True
        self._loaded = projects and (context is not None or not self.memory)
        self._load_at = self.clock()
        block = self_block(  # what he is and where he runs, from his own parts
            lite=True, board=True, presence=False, openers=False, claude=False, lite_ready=False,
            alarms=self.alarms is not None, printer=self.printer is not None,
            handwriting=self.hub.reader is not None)
        listed = ""
        if self.desk:
            news = self.desk.news(self.now().date()) if projects else {}  # the Mac away: not asked
            listed = projects_block(self.desk.projects(), news)
        # what changes goes after the tools, as the workstation's does (prompt_parts.py)
        self._parts = lambda why: prompt_parts.build(
            self.base_prompt, memory_on=self.memory is not None, context=context,
            version_line=startup.version_line(self.version), self_block=block, projects=listed,
            changing=why, last=self._facts_last)
        self._say_why()
        # new ones each time: what was attached in an earlier stint may have changed since
        self.notes = NoteAttacher(self.memory, context["index"]) if context else None
        self.specs = SpecAttacher(self.desk) if self.desk else None
        self.agent.note_attacher = combine(self.notes, self.specs)
        if self._preheat:
            self.agent.preheat_async()

    def _say_why(self) -> None:
        """The prompt, with why the workstation's Appy is away."""
        self._said_away = self.away
        prompt = self._parts(lite_prompt(bool(self.music), self._said_away, bool(self.voice)))
        self.agent.messages[0]["content"] = prompt.fixed
        self.agent.set_facts(prompt.facts)

    def _trim(self) -> None:
        """Only the recent chat stays (and the summary, if there is one). No model call: he hears
        all the workstation's chat on standby, for weeks."""
        if parts := split(self.agent.messages, self.agent.tail_budget):
            _, middle, tail = parts
            self.agent.messages[-len(tail) - len(middle):] = tail

    def _put_away(self) -> None:
        """The workstation's Appy is back: this stint's log goes to the memory service."""
        if not self._was_active:
            return
        self._was_active, self._away_at = False, self.clock()
        self.voice.cut()
        if self.review:
            review, self.review = self.review, None
            review.stop()
            self.ui.last_proposals = None  # answered on the workstation maybe: asked for again next time
        if self.desk:
            self.desk.run("close")  # or the next takeover shows this stint's card again, as it was
        if self.music:
            self.music.sleep()
        log, self.agent.log = self.agent.log, NullLogger()
        log.end(reason="standby")
        if not self._stop.is_set():  # quitting: the next start sends it
            self._upload()

    def _upload(self) -> None:
        """Finished logs go to the memory service, on a thread of their own: with the Mac away it
        only waits, and he may be needed again meanwhile."""
        def run():
            if self._uploading.acquire(blocking=False):
                try:
                    self.memory.upload_leftovers(self.data / "logs", self.data / "logs" / "none")
                finally:
                    self._uploading.release()
        if self.memory:
            threading.Thread(target=run, daemon=True, name="lite-logs").start()

    def _stamp(self) -> str:
        now = tools.turn_time() or self.now()
        return tools.turn_stamp(now.strftime("%I:%M %p"), now.strftime("%a %-d %b %Y"))

    def _answer(self, text: str) -> None:
        tools.new_turn(text)
        self.agent.take_over(self.handover.take_unanswered(), where=THERE)
        # looked at only when he asks: a shutdown closes Appy first, then the machine goes, and a new
        # prompt costs the model its cache
        if self._parts and self.away != self._said_away:
            self._say_why()
        self.agent.log.user(text=text, source="text")
        if self.memory:  # the Mac's consolidator yields to live chat
            threading.Thread(target=self.memory.activity, daemon=True).start()
        self.status.begin_turn(queued=True)
        self.voice.begin()
        force = tools.forced_call(text, self.agent.recent_tools, last_reply=self.agent.last_reply())
        if force and force.name not in self.offered:
            force = None
        hint = self.titles.pick(tools.current_mode())
        if not force and ABOUT_DUMMY.search(text) and not DUMMY_ELSEWHERE.search(text):
            hint = "\n".join(part for part in (hint, DUMMY_HINT) if part)
        if not force and "play_music" not in self.offered:
            # the chat before is full of songs he did start, on the workstation: asked for one here,
            # the model says "playing it now" whatever the prompt says (live, 22 Dec 2026)
            music = tools.music_call(text)
            if music and music.name in ("play_music", "music_playlist"):
                self.agent.record_said(text, NO_MUSIC, "neutral", stamp=self._stamp())
                self.voice.speak(NO_MUSIC)
                self.status.set_phase("idle")
                return
            if music or ABOUT_MUSIC.search(text):
                hint = "\n".join(part for part in (hint, NO_MUSIC_HINT) if part)
        if song := tools.song_note(text, force):  # "that's my jam": which one is on
            hint = "\n".join(part for part in (hint, song) if part)
        self.agent.run_turn(text, hint=hint, stamp=self._stamp(), effort=self.effort, force=force)
        self._goodbye(text)  # before the compaction: that can take a while
        self._compact()

    def _goodbye(self, text: str) -> None:
        """His goodbye was answered: the board goes to sleep (and `here` with it: a song pauses). Not
        when he typed more meanwhile: lite's reply doesn't wake the board, so he'd never see it.
        The screensaver silences him, so he says it first."""
        if farewell.is_farewell(text):
            self.voice.wait(BYE_S)
        with self.turns.mutex:
            more = any(item[0] == "text" for item in self.turns.queue)
        if (self.agent.last_turn_ok and self.agent.last_reply() and self.role.active and not more
                and farewell.is_farewell(text)):
            farewell.tell_board(self.hub, "said")

    def _compact(self) -> None:
        if self.role.active and self.agent.maybe_compact():  # a model call: never on standby
            self._load(again=True)

    # -- what he says on his own -------------------------------------------------------------------
    def tick(self) -> None:
        """Called every TICK_S: notices a role that ran out, and queues what's to be told once
        he may tell it: all of it in one message."""
        with self._role_lock:
            self._follow_role()
        if self.music:
            self.music.presence(self.role.here)
        self.voice.tick()
        if self.news:
            self.news.tick()
        allowed, before = self.role.may_announce(), self._allowed
        self._allowed = allowed
        now = self.clock()
        if (self._was_active and self.role.active and not self._loaded and not self._loading
                and now - self._load_at >= LOAD_EVERY_S):
            self._loading = True
            self.turns.put(("load",))
        if not allowed or self._busy or not self.turns.empty():
            return
        due = []
        if self.alarms and (not before or now - self._alarms_at >= ALARMS_EVERY_S):
            self._alarms_at = now
            due = self.alarms.take()
        kept = self.news.take_kept(current=True) if self.news else None
        if not kept and not due:
            return
        lines = [f"- {line}" for line in (kept or "").replace(" while he was out", "").split("; ") if line]
        lines += [f"{line} (a reminder he set)" for line in reminder_lines(due, self.now())]
        self._busy = True
        self.turns.put(("announce", "\n".join(lines), bool(kept), bool(due)))

    def _announce(self, lines: str, news: bool, reminders: bool) -> None:
        said = False
        try:
            if not self.role.may_announce():
                return
            how = ("One short line, plain (it's focus mode)." if tools.current_mode() == "focus" else
                   "One or two short, casual lines, in your voice.")
            tools.new_turn("")
            text = (f"[presence] Tudor is at the lab board, and he hasn't heard this yet:\n{lines}\n"
                    f"Tell him all of it, naming each print and reminder. {how} No greeting.")
            self.agent.log.user(text=text, source="presence")
            self.status.begin_turn(queued=False)
            self.voice.begin()
            self.agent.run_turn(text, stamp=self._stamp(), effort=self.effort, act=False)
            if not (self.agent.last_turn_ok and self.agent.last_reply()):  # no model (the Mac's off?)
                self.agent.record_said(text, _plain(lines), "neutral", stamp=self._stamp())
            said = self.role.in_view  # told: it's on the screen, and he's still in front of it
        finally:
            if news:
                self.news.hello_result(said)
            if reminders:
                self.alarms.result(said)
            self._busy = False
            self.handover.touch()
        self._compact()

    # -- running ---------------------------------------------------------------------------------
    def start(self, host: str = HOST, port: int = PORT) -> bool:
        if not self.tablet.start(host, port):
            return False
        if self.desk:
            self.desk.start()
        if self.printer:
            self.printer.start()
        if self.fifi_watch:
            self.fifi_watch.start()
        if self.music:
            self.music.start()
        self.voice.start()
        self.hub.start()
        self._upload()  # a crash's log

        def ticker():
            while not self._stop.wait(TICK_S):
                try:
                    self.tick()
                except Exception as exc:  # never let the thread die
                    print(f"[lite] tick: {type(exc).__name__}: {exc}")
        threading.Thread(target=ticker, daemon=True, name="lite-tick").start()
        self.status.publish(force=True)
        self.handover.set_ready()
        return True

    def run(self, restart: Callable[[], bool] = lambda: False) -> None:
        """Until stopped, or `restart()` says a new version is in (between turns)."""
        while not self._stop.is_set():
            try:
                if not self.step(timeout=1.0) and not self.voice.talking and restart():
                    print("[lite] updated: restarting")
                    return
            except Exception as exc:  # one bad turn mustn't take the board's Appy down
                print(f"[lite] turn failed: {type(exc).__name__}: {exc}")
                self.status.set_phase("idle")

    def stop(self) -> None:
        self._stop.set()
        self.handover.bye()
        self._put_away()
        self.voice.stop()
        if self.music:
            self.music.stop()
        if self.fifi_watch:
            self.fifi_watch.stop()
        if self.printer:
            self.printer.stop()
        if self.desk:
            self.desk.stop()
        self.hub.stop()
        self.tablet.stop()


def _changed(path: Path) -> Callable[[], bool]:
    """True once `path` was replaced (deploy.sh writes it last)."""
    def mtime():
        try:
            return path.stat().st_mtime
        except OSError:
            return None
    first = mtime()
    return lambda: mtime() not in (None, first)


def lab_pollers(env) -> list:
    """The NAS and the Mac (this machine isn't the workstation). The Mac over ssh only with
    LITE_MAC_SSH, the ssh host whose key can only run the stats script (lab-hub's lite-stats.sh sets
    it); MAC_SSH is the workstation's own login and is never used here."""
    env = {**env, "MAC_SSH": env.get("LITE_MAC_SSH", "")}
    return [h for h in lab_hosts.from_env(env) if h.name != "workstation"]


def main() -> None:
    load_dotenv()

    def interrupt(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    data = Path(os.getenv("LITE_DATA") or DATA).expanduser()
    prompt = Path(os.getenv("PROMPT_FILE", "prompt.txt")).read_text(encoding="utf-8").strip()
    client = model_client(base_url=os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1",
                          api_key=os.getenv("API_KEY", "ollama"))
    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    lite = Lite(
        client=client, model=model, prompt=prompt, music=LiteMusic.from_env(client, model),
        voice=LiteVoice.from_env(),
        memory=MemoryClient.from_env("0000-00-00_000000"), data=data, hosts=lab_pollers(os.environ),
        printer=Printer.from_env(data=data, client_id="appy-lite"),
        power_strip=PowerStrip.from_env(), led_strip=LedStrip.from_env(), fifi=Fifi.from_env())
    port = int(os.getenv("LITE_PORT", str(PORT)))
    if not lite.start(HOST, port):
        raise SystemExit(1)
    print("Lite Appy ready, on standby.", flush=True)
    try:
        lite.run(restart=_changed(Path(__file__).resolve().parent / ".deployed"))
    except KeyboardInterrupt:
        pass
    finally:
        lite.stop()


if __name__ == "__main__":
    main()
