import atexit
import json
import math
import os
import queue
import random
import signal
import threading
import time
import traceback
from datetime import date, datetime
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()  # Must run before importing voice/kokoro so ONNX_PROVIDER is set

import activity as activity_pkg
import address
import backdrop
import bambu_model
import claude_watch
import farewell
import greeting_seeds
import startup
import last_time
import look as look_pkg
from apps import AppIndex, Apps
from kwin import KWinScripts
import hearing_workaround  # HEARING-WORKAROUND(respeaker)
import presence as presence_pkg
import prompt_parts
import presence.screen as screen_pkg
import quick_say
from presence.byes import Byes
from presence.state import led_on, outlet_on, project_names, today_tasks
from loose_ends import LooseEnds
from presence import topics as opener_topics
from presence.turns import READS, TimeLimit, printer_busy, set_usb_things, usb_things
import lab_hub as lab_hub_pkg
import self_block
import lab_hosts
import screenshots as shots_pkg
import tablet as tablet_pkg
import talked_over as talked_over_pkg
import whose
from tablet.clipboard import Copyable, Klipper
from tablet.mermaid import Diagrams, llm_fixer
from tablet.voice import note_line, request_turn, route as tablet_route
import names
import tools
import whiteboard as whiteboard_pkg
from whiteboard.frames import Camera as WhiteboardCamera
from whiteboard.read import MAX_TOKENS as WHITEBOARD_MAX_TOKENS
from agent import Agent, model_client
from claims import REDO, ClaimCheck
from compaction import COMPACT_AT, CONTEXT_TOKENS, SUMMARY_MAX, TAIL_BUDGET
from dj import DJ, Ducker
from echo import EchoCancel, Said, own_voice, rest_of_his, stop_in, without_his
from player import BackgroundPlayer
from hearing import Ear, Heard
from memory_client import MemoryClient
from memory_review import MemoryReview
from quiet_model import QuietModel
from desk_attach import SpecAttacher
from desk_client import DeskClient, projects_block
from desk_view import DeskView
from alarms import Alarms
from handover import Handover, hold_self_started
from handwriting import Reader, artist_hints
from note_attach import NoteAttacher, combine
from led_strip import LedStrip
from power_strip import PowerStrip
from song_carry import SongCarry
from printer import Printer
from printer_news import PrinterNews
import bug_report
import robots as robots_pkg
from robots import Robots
from robots.fifi_news import FifiNews
from robots.router import FOLLOW_UP_S, stop_target
from taste.note import NoteReader
from riff import ActivePlayer, Riff, RiffError, SpotifydPlayer
from respeaker import TwoVoices
from ring import Ring
from spotify import Spotify
from spotify_auth import TokenStore
from session_log import SessionLogger, default_logs_dir
from sound_stream import SoundStream
from status import StatusTracker
from taste.autodj import AutoDJ
from taste.discovery import Discovery
from taste.history import History
from taste.library import Library
from taste.llm import JsonLLM
from robots.tone import IntentClassifier
from taste.maintenance import Maintenance
from taste.match import Matcher
from taste.picker import Picker
from taste.playlists import Playlists
from taste.radio import AppyRadio
from taste.tags import ArtistTags
from voice import Speaker
from ui_bridge import UiBridge, VALID_EFFORTS

# How many of Tudor's artist/playlist names Whisper gets as hints (its prompt is ~224 tokens)
MUSIC_HOTWORDS = 40
# Keep the mic shut this long after Appy's last sound: speaker latency + room echo
ECHO_GRACE_S = 0.3
QUIT_WORDS = {"quit", "exit", "shutdown"}


# Turns Appy starts on its own (4.2): queued as (source, prompt, monotonic time queued)
SELF_STARTED = ("presence", "remark", "printer", "alarm", "proactive", "startup", "tablet",
                "claude", "whiteboard", "robot", "fifi", "redo")  # "redo": he said it, but never did it (claims.py)
# The ones that only talk: offered every tool (the same prompt prefix as his turns, so the
# cache holds), but no call is made; an offer waits for his "yes" (Agent.run_turn's act)
# An alarm too (4.4 PR 2 review): its prompt can't say "no tools" (that stays in the history and
# stopped his "push it to 4"), so the code holds it
TALK_ONLY = ("presence", "remark", "printer", "startup", "alarm", "proactive", "tablet", "claude",
             "whiteboard", "robot", "fifi")
# Reported back to presence's remark rules, said or dropped: remarks, and the openers, event
# lines and back-off of 4.4 PR 3 ("proactive")
REMARK_LIKE = ("remark", "proactive")
# How often the power strip is read for the idle-devices line (Dummy, the USB ports: 4.4 PR 3)
DEVICES_EVERY_S = 300.0
CHATTY_DEVICES_EVERY_S = 30.0  # APPY_ROBOTS_CHATTY=1: Dummy's idle line comes within a minute or two
# Appy's own prompts, logged as "presence": the memory side leaves those out (not Tudor's words)
LOGGED_AS_PRESENCE = ("remark", "printer", "startup", "proactive", "tablet", "claude",
                      "whiteboard", "robot", "fifi", "redo")
# A self-started turn waiting longer than this is old news ("welcome back" a minute later)
SELF_STARTED_FRESH_S = 30.0
# A robot's result ("Dummy picked up the pliers") is still news after Tudor spoke meanwhile
ROBOT_REPORT_FRESH_S = 120.0
# ...except these: something he asked for (a whiteboard capture's result). Never dropped as
# stale; they wait behind his turn instead (self_started_waits), and are said in focus mode too
NEVER_STALE = ("whiteboard",)
TALKING_S = 20.0  # speech started this recently and no turn yet: he's still talking
# ...but not for ever: song lyrics start the ear too, so after this long it's said anyway
# (still behind any turn of his that's queued)
TALKING_WAIT_MAX_S = 60.0
STALE_SOON_WAIT_S = SELF_STARTED_FRESH_S - 5  # ...or this, when waiting longer would only lose it


def self_started_is_stale(source: str, queued_at: float, last_user_turn: float,
                          now: float) -> bool:
    """Drop a self-started turn if Tudor spoke after it was queued (his turn answered for
    it: a greeting after he's already talking is odd) or it waited too long. An alarm is never
    dropped: it waits behind his turn (it's marked fired already)."""
    if source == "alarm":
        return False
    if source == "robot":  # a robot's report is still news after he spoke (robots)
        return now - queued_at > ROBOT_REPORT_FRESH_S
    return last_user_turn >= queued_at or now - queued_at > SELF_STARTED_FRESH_S


def self_started_waits(pending: list[str], talking_since: float | None, now: float,
                       queued_at: float | None = None, at_most: float = TALKING_WAIT_MAX_S) -> bool:
    """Whether a turn Appy starts should wait (it's put back on the queue): a turn of his is
    queued behind it, or he started talking and his turn isn't in yet (for `at_most` seconds
    after it was queued)."""
    if any(source in ("voice", "text", "dummy_ear") for source in pending):  # Dummy's mic: his too
        return True
    if queued_at is not None and now - queued_at > at_most:
        return False
    return talking_since is not None and now - talking_since < TALKING_S


def held_back(source: str, pending: list[str], talking_since: float | None, now: float,
              queued_at: float) -> bool:
    """self_started_waits for a turn from `source`, which mustn't go stale by waiting."""
    lasts = not self_started_is_stale(source, queued_at, -math.inf, queued_at + TALKING_WAIT_MAX_S)
    return self_started_waits(pending, talking_since, now, queued_at,
                              TALKING_WAIT_MAX_S if lasts or source in NEVER_STALE else STALE_SOON_WAIT_S)


def says_quit(text: str, source: str, focus: bool, his_turn: bool = False) -> bool:
    """Whether a line is only "quit". Spoken in focus it needs his name ("Appy, quit"), unless the
    router has said it's his turn. Never from Dummy's mic, which may be hearing Appy say it."""
    if source == "dummy_ear":
        return False
    if source == "voice" and focus:
        if (to := names.addressed(text)) and to.who == "appy":
            text = to.line
        elif not his_turn:
            return False
    return text.lower().strip(".!?") in QUIT_WORDS


def listen_for_him(show, end, begun, seconds: float) -> threading.Timer:
    """`show` his listening face, and `end` it after `seconds` unless speech or a turn began
    meanwhile. `begun()` counts those; `show` itself counts as one."""
    mine = begun() + 1
    show()

    def over():
        if begun() == mine:
            end()
    timer = threading.Timer(seconds, over)
    timer.daemon = True
    timer.start()
    return timer


def sort_heard(spoken: str, own_words: Said, heard_now, only_stop: bool = False) -> str | None:
    """A line from Appy's mic, the moment it's heard: what to queue, or None if it was only his own
    voice, by the sound (Heard.whose, also for a song) or by the words. A stop for the robots goes out
    here (`heard_now`, Robots.heard_now), and is never taken for his voice; one said among his words is
    all that's queued of the line. A line that begins with his words is queued without them. An error
    here never ends the ear's thread: the line is queued as it was heard. While he talks, a line with
    nobody else in it by the sound ("appy?") is his too, unless it's a hush: one too many does no harm.
    `only_stop`: of a line begun while he talks, only a hush is queued, whoever it sounds like, or what
    Tudor says after his last words."""
    before, own_words.before = own_words.before, ""
    try:
        if heard_now(spoken, "voice"):
            return spoken
        began, ended = getattr(spoken, "began", None), getattr(spoken, "ended", None)
        said = own_words.near(began, spoken)
        if stop := stop_in(spoken, said, stop_target):
            stop = Heard(stop, began, getattr(spoken, "utterance", None), getattr(spoken, "whose", None))
            heard_now(stop, "voice")
            return stop
        if (voice := getattr(spoken, "whose", None)) in ("appy", "speakers"):
            print(f"[hearing] by the sound, that was {'me' if voice == 'appy' else 'the music'}", flush=True)
            own_words.before = spoken if voice == "appy" else ""
            return None
        # "tudor" is asked too, until the sound has proved itself on the real board (whose.py)
        if own_voice(spoken, said) or rest_of_his(before, spoken, said) or (
                own_words.stopped_in(began, spoken) and not talked_over_pkg.is_hush(spoken)):
            print("[hearing] that was me", flush=True)
            own_words.before = spoken
            return None
        if (rest := without_his(spoken, said)) != spoken:
            print(f"[hearing] it began with me: {spoken!r}", flush=True)
            spoken = Heard(rest, began, getattr(spoken, "utterance", None), voice)
            # Tudor's answer, in one line with the end of his voice: it went on well after he was done
            after_him = voice == "tudor" and ended is not None and not own_words.near(ended)
            if after_him or not (only_stop and own_words.talking(began)):
                return spoken
        if only_stop and own_words.talking(began):
            if hush := talked_over_pkg.hush_in(spoken, lambda part: own_voice(part, said)):
                return Heard(hush, began, getattr(spoken, "utterance", None), voice)
            print("[hearing] over me, and no stop word: dropped", flush=True)
            own_words.before = spoken
            return None
        if said and voice == "appy?" and not talked_over_pkg.is_hush(spoken):
            print("[hearing] nobody else in that, so it was me", flush=True)
            own_words.before = spoken
            return None
        if said:  # for when it was him after all
            print(f"[hearing] over me, and by the sound {'Tudor' if voice == 'tudor' else 'I am not sure who'}", flush=True)
    except Exception as e:
        print(f"[hearing] sorting {spoken!r} failed: {type(e).__name__}: {e}", flush=True)
    return spoken


class OverHim:
    """What Tudor says over Appy's turn, the ear being open: until it's taken off the queue or
    thrown away, that turn's end neither brings the music up nor tells anybody he's quiet."""

    def __init__(self, ear, release, quiet):
        """`release()` lets the music back up from Tudor's hold; `quiet()`: the turn is over."""
        self.ear, self.release, self.quiet = ear, release, quiet
        self.done = 0  # the newest utterance taken or thrown away
        self._lock = threading.Lock()  # the ear's thread and the main loop both settle

    def settled(self, count: int | None) -> None:
        with self._lock:
            self.done = max(self.done, count or 0)

    def talking(self) -> bool:
        return self.ear.stayed_open and self.ear.utterance > self.done

    def release_user(self) -> None:
        if not self.talking():
            self.release()

    def turn_over(self) -> None:
        if not self.ear.stayed_open:  # the turn cut off whatever he was saying
            self.settled(self.ear.utterance)
        if not self.talking():
            self.quiet()


def who_for(line: str, music: str, peek, heard_at: float | None = None, began: float | None = None) -> str:
    """A line Tudor said over him, before its turn comes (talked_over.py): for him, a hush, or neither.
    `music` is hearing_workaround.judge's word on it, `peek` Robots.peek; the times are Robots.route's:
    in focus, what was begun before his turn isn't an answer to it."""
    if music == "drop":
        return talked_over_pkg.OTHERS
    if talked_over_pkg.is_hush(line):
        return talked_over_pkg.HUSH
    if stop_target(line):  # a robot's
        return talked_over_pkg.OTHERS
    return talked_over_pkg.HIM if peek(line, "voice", heard_at, began).action in (
        "turn", "listen") else talked_over_pkg.OTHERS


def drop_queued(turn_queue: queue.Queue, source: str, which=lambda item: True) -> None:
    with turn_queue.mutex:
        kept = [item for item in turn_queue.queue if item[0] != source or not which(item)]
        turn_queue.queue.clear()
        turn_queue.queue.extend(kept)


def hushed(line: str, presence) -> None:
    """Tudor only told him to be quiet: no turn comes of it, but this is what one would have done."""
    presence.heard()
    presence.replied(line)  # "be quiet": no remarks for an hour
    presence.not_an_answer()
    tools.forget_question()


def got_across(source: str, heard: str | None, hush: str, lines: list) -> bool:
    """Was a line of his own told: said to the end (`heard` None), or as good as? A remark that was
    hushed is, however little of it was heard: it would come again within the minute."""
    if heard is None or (hush and source in REMARK_LIKE):
        return True
    return talked_over_pkg.told(lines, lead=1 if source == "presence" else 0)  # a hello, before the news


def take_back(turn_queue: queue.Queue, utterances: list[int]) -> None:
    """Tudor said a line to him, and then "never mind": it isn't answered. A robot's stop always goes."""
    drop_queued(turn_queue, "voice", lambda item: item[3] in utterances and not stop_target(item[1]))


def each(*steps) -> None:
    """Run every step; one that fails is printed and doesn't keep the others from running."""
    for step in steps:
        try:
            step()
        except Exception:
            traceback.print_exc()


def run_turns(one_turn, recover) -> None:
    """One turn after another, until one returns "quit". An error in a turn ends that turn, not Appy:
    `recover()` then clears up what it left."""
    while True:
        try:
            if one_turn() == "quit":
                return
        except Exception:
            print("[turn] failed:", flush=True)
            traceback.print_exc()
            each(recover)


def his_next_waits(turn_queue: queue.Queue, *also: str) -> bool:
    """Whether something Tudor said or typed (or a turn from `also`) already waits its turn."""
    with turn_queue.mutex:
        return any(item[0] in ("voice", "text", *also) for item in turn_queue.queue)


def tell_robot(robots, route, text: str, heard_at: float | None, began: float | None,
               count: int | None, utterance, settle, say) -> None:
    """Focus: hand a line to its robot, and `say` why he can't, if he can't (Robots.to_robot).
    Never over what Tudor has started saying (the ear's pause would cut it off, and it may be a
    stop): not since he was asked (`utterance()`, the ear's count), nor since the line itself
    (`count`, None from Dummy's mic). `settle()` ends the listening face first; a stop that has
    landed by then drops the reason too."""
    before = utterance()
    refused = robots.to_robot(route, text, heard_at, began)
    settle()
    if (refused and utterance() == before and count in (None, before)
            and not robots.stopped_since(route.robot, heard_at if began is None else began)):
        robots.refusal_said(refused)
        say(refused)


def load_system_prompt() -> str:
    prompt_path = Path(os.getenv("PROMPT_FILE", "prompt.txt"))
    return prompt_path.read_text(encoding="utf-8").strip()


def _sigterm_as_interrupt(signum, frame):
    raise KeyboardInterrupt  # so `finally` runs: music back up, spotifyd stopped


def main():
    # bin/appy sends SIGTERM if Ctrl+C takes more than 5 s; the default handler would
    # skip the cleanup below and leave the "Appy" player running
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    turn_queue: queue.Queue[tuple[str, str]] = queue.Queue()

    # Reasoning effort is switchable at runtime from the UI's effort picker
    initial_effort = os.getenv("REASONING_EFFORT", "none").strip().lower()
    effort_state = {"value": initial_effort if initial_effort in VALID_EFFORTS else "none"}

    def set_effort(value: str):
        effort_state["value"] = value
        print(f"[effort -> {value}]")
        ui.effort(value)  # echo so every connected UI converges on the same value

    def on_user_text(text: str):
        turn_queue.put(("text", text, time.monotonic()))
        status.queue_turn()

    # The workbench tablet (tablet/), once it's made below: its APPY tile shows his state too
    tablet_box: dict = {"tablet": None}

    def emit_status(state: str):
        ui.status(state)
        if tablet_box["tablet"]:
            tablet_box["tablet"].set_appy_state(state)

    # Created before the bridge so a message arriving right away finds it
    status = StatusTracker(emit_status)
    # The memory review coordinator, once memory is set up (the bridge's callbacks need it)
    review_box: dict = {"review": None}

    def on_memory_decision(slug: str, decision: str, text, before=None):
        if review_box["review"]:
            review_box["review"].decide(slug, decision, text, before)

    def on_memory_undo(commits=None):
        if review_box["review"]:
            review_box["review"].undo(commits)

    def on_memory_auto_approve(on: bool):
        if review_box["review"]:
            review_box["review"].set_auto_approve(on)

    desk_box: dict = {"view": None}  # the desk card's view, once memory is known

    def on_desk_done(item_id: str):
        if desk_box["view"]:
            desk_box["view"].clicked_done(item_id)

    def on_desk_undone(item_id: str):
        if desk_box["view"]:
            desk_box["view"].clicked_undone(item_id)

    def on_desk_open(slug: str, part: str):
        if desk_box["view"]:
            desk_box["view"].clicked_open(slug, part)

    def on_desk_projects():
        if desk_box["view"]:
            desk_box["view"].clicked_projects()

    def on_desk_undo(commits):
        if desk_box["view"]:
            desk_box["view"].undo(commits)

    # Start WebSocket bridge immediately so the UI shows "loading..." during boot
    ui = UiBridge(
        on_user_text=on_user_text,
        on_set_effort=set_effort,
        get_effort=lambda: effort_state["value"],
        get_mode=tools.current_mode,
        on_compact=lambda: turn_queue.put(("compact", "")),
        on_memory_decision=on_memory_decision,
        on_memory_undo=on_memory_undo,
        on_memory_auto_approve=on_memory_auto_approve,
        on_desk_done=on_desk_done,
        on_desk_undone=on_desk_undone,
        on_desk_open=on_desk_open,
        on_desk_projects=on_desk_projects,
        on_desk_undo=on_desk_undo,
    )
    ui.start()
    status.announce("booting")

    client = model_client(
        base_url=os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1",
        api_key=os.getenv("API_KEY", "ollama"),
    )

    # Music: Appy's own background player (spotifyd) for playing things by name; transport
    # follows whichever player is playing, his or Riff
    background = BackgroundPlayer()
    have_spotify = bool(os.getenv("SPOTIFY_CLIENT_ID", "").strip())
    if not have_spotify:
        # Without the Web API nothing can start songs on it: don't put an idle "Appy"
        # device on Tudor's account
        print("[music] background player off: SPOTIFY_CLIENT_ID not set")
    elif not background.start():
        print(f"[music] background player off: {background.problem}")

    def restart_player() -> bool:
        """spotifyd died mid-session: bring it back for the next play request."""
        if not have_spotify:
            return False
        started = background.start()
        print(f"[music] background player {'restarted' if started else 'off: ' + str(background.problem)}")
        return started

    # Pause/skip/volume/ducking go to whichever is playing (his player first when both are)
    riff = Riff()
    appy_player = SpotifydPlayer(pid=background.pid)  # his own instance only
    music = ActivePlayer([appy_player, riff])

    def pause_riff():
        """Appy's player took over; Spotify doesn't stop Riff by itself."""
        try:
            if riff.is_playing():
                riff.pause()
        except RiffError:
            pass

    spotify = Spotify(TokenStore()) if os.getenv("SPOTIFY_CLIENT_ID", "").strip() else None
    library = Library(spotify=spotify)
    taste_llm = JsonLLM(client, os.getenv("MODEL", "google/gemma-4-26b-a4b"))
    tags = ArtistTags(llm=taste_llm, library=library)
    matcher = Matcher(library)  # names Whisper misheard -> the closest in his library
    history = History()  # what played this session (fed by the auto-DJ's watcher)
    # his music note (in long-term memory) shapes both pickers; the memory client joins below
    note_reader = NoteReader(None, library)
    playlist_picker, radio_picker = (Picker(library, tags, note=note_reader) for _ in range(2))
    # a few songs he doesn't have yet, in the same vein: named by the model, checked on Spotify
    # (one cache, shared by new playlists and the auto-DJ; both pickers hold the same dislikes)
    discovery = Discovery(taste_llm, spotify, library, tags=tags,
                          disliked=radio_picker.is_disliked) if spotify else None
    playlists = Playlists(spotify, library, playlist_picker, history,
                          llm=taste_llm, discovery=discovery) if spotify else None

    def own_repeating() -> bool:
        try:
            return appy_player.loop() == "Track"
        except RiffError:
            return False
    # after a single song or a vibe, Appy keeps playing by himself on his own player
    # (its own picker: what played in the last 2 hours isn't picked again, but may still go
    # into a new playlist)
    auto_dj = AutoDJ(radio_picker, AppyRadio(spotify, library), spotify, history, tags=tags,
                     library=library, llm=taste_llm, repeating=own_repeating,
                     discovery=discovery) if spotify else None
    dj = DJ(music, spotify, player_running=background.running, pause_others=pause_riff,
            own_player=appy_player, start_player=restart_player, matcher=matcher,
            playlists=playlists, auto_dj=auto_dj)
    tools.set_dj(dj)
    song_carry = SongCarry(dj, [appy_player, riff])  # to and from the board's lite Appy
    # the lab power strip, over the local network (see power_strip.py)
    power_strip = PowerStrip.from_env()
    tools.set_power_strip(power_strip)
    if power_strip:  # what's plugged into the USB ports, for the offers (4.4 PR 3)
        usb = next((o for o in power_strip.outlets if o.get("name") == "usb"), {})
        set_usb_things(usb_things(usb.get("location")))
    # the lab LED strip, through the same CLI (see led_strip.py)
    led_strip = LedStrip.from_env()
    tools.set_led_strip(led_strip)
    # the 3D printer, over the local network (see printer.py); started once the agent is made
    printer = Printer.from_env()
    tools.set_printer(printer)
    news: PrinterNews | None = None  # when printer news is said (printer_news.py), made below
    fifi_news: FifiNews | None = None  # when her battery is low (robots/fifi_news.py), made below
    # Claude Code sessions and usage (claude_watch.py), made once the tablet and activity are
    claude_box: dict = {"news": None}

    turns = {"begun": 0}  # turns, and speech of his, so far (listen_for_him)

    def turn_started():  # no remark, no printer news and no Claude news over a turn
        turns["begun"] += 1
        presence.turn_started()
        if news:
            news.turn_started()
        if fifi_news:
            fifi_news.turn_started()
        if claude_box["news"]:
            claude_box["news"].turn_started()

    def turn_done():
        presence.turn_done()
        if news:
            news.turn_done()
        if fifi_news:
            fifi_news.turn_done()
        if claude_box["news"]:
            claude_box["news"].turn_done()

    def on_track_change(player, now: dict):
        """A new song on a player (the watcher thread): Appy's own songs go into the
        session's history, and the auto-DJ keeps Appy Radio two songs ahead; the card
        shows each song the radio moves on to."""
        dj.saw_song(now, player)  # every player's, for "what was playing?" on that one
        if player is not appy_player or auto_dj is None:
            return
        if moved_on := auto_dj.on_track_change(now):
            card = dj.music_card("play_music", json.dumps({"playing": moved_on["title"], "queued": False,
                                                           **moved_on}))
            if card:
                ui.widget(card)

    # whether music plays, for presence (4.4 PR 3): while it does, the ear hears lyrics, so only
    # his turns break the quiet before an opener; and a stop that lasts is an event line
    music_now: dict = {"playing": False, "hub": None}  # "hub": presence, once it's made

    def on_player_tick():
        ducker.tick()
        own, riffs = appy_player.is_playing(), riff.is_playing()
        if auto_dj is not None:  # the pause and moved-to-Riff stop rules
            auto_dj.tick(own_playing=own, riff_playing=riffs)
        song_carry.watch()
        music_now["playing"] = own or riffs
        if music_now["hub"] is not None:  # a stop right after a turn of his was his own
            music_now["hub"].music(own or riffs, by_him=time.monotonic() - turn_times["user"] < 20)

    # Riff goes quiet while Tudor talks to Appy and while Appy answers
    # The saved volumes live on disk while ducked, so a crash can't leave the music down
    # The ReSpeaker takes the music out of what it hears: no need to go nearly silent for Tudor then
    ducker = Ducker(music, state_file=Path.home() / ".cache" / "appy" / "ducked.json",
                    mic_is_clean=lambda: echo_cancel.active(),  # made further down, before the ear starts
                    streams={appy_player: SoundStream(background.pid)})  # his fades never reach Spotify
    ducker.recover()
    dj.set_volume_hook(ducker.on_volume_change, ducker.saved_volume)
    # so "resume" follows what Tudor last played (also by hand in Riff), and for the auto-DJ
    music.watch(on_track_change=on_track_change, on_tick=on_player_tick)
    print(f"[music] Riff + background player via MPRIS; Spotify "
          f"{'on' if spotify else 'off (SPOTIFY_CLIENT_ID not set)'}")

    # what Appy says, to tell what the mic hears of it from Tudor
    own_words = Said(lambda: ear.hears_appy)

    def on_audio(state: str):
        own_words.audio(state)
        status.set_audio(state)
        if state == "silent":
            ducker.release("appy")
        elif state != "paused":  # then he still holds it, and Tudor's talking
            ducker.hold("appy")
            over_him.release_user()  # Tudor's done: his music comes back up to "softer"

    # Talked over, he falls silent (talked_over.py); APPY_FALL_SILENT=0: he finishes first
    fall_silent = os.getenv("APPY_FALL_SILENT", "1").strip() != "0"
    # Over him only stop words count, as his own voice passes for Tudor's too often; APPY_TALK_OVER=all:
    # anything Tudor says does
    only_stop = fall_silent and os.getenv("APPY_TALK_OVER", "stop").strip().lower() != "all"
    speaker = Speaker(on_audio=on_audio, on_text=own_words.add, on_part=own_words.part, quick=fall_silent)
    # A wake flips the UI to "listening"; if that speech is then discarded as noise,
    # re-send the real state so the mascot doesn't stay stuck listening.
    talking = {"since": None}  # when he last started talking, until his turn is taken

    def on_speech_start():
        talking["since"] = time.monotonic()
        turn_started()  # no remark while he's talking
        presence.heard_speech(music_now["playing"])  # the quiet before an opener is over
        if status.heard_speech(over_him=ear.left_open):
            ui.wake()
        ducker.hold("user")
        talked_over.speech(ear.utterance)

    def on_speech_discarded():
        talking["since"] = None
        over_him.settled(ear.utterance)
        if not ear.left_open:  # else it was during a turn of Appy's, which isn't done yet
            turn_done()
        status.speech_discarded()
        ducker.release("user")

    # Presence (4.2): where Tudor is in the room (see presence/).
    turn_times = {"user": 0.0}

    def queue_self_started(source: str, text: str | None):
        if text:
            turn_queue.put((source, text, time.monotonic()))

    desk_box: dict = {"client": None}  # the desk client is made further down

    def room_state(place: str) -> dict:
        """What a remark may offer at this place (presence.turns.READS): each reader is run
        with a time limit (presence/state.py)."""
        wanted = READS.get(place, ())
        readers = {}
        if "music" in wanted:
            readers["music"] = lambda: dj.riff_state() == "playing"
        outlets = [name for name in ("lamp", "dummy", "usb", "soldering_iron") if name in wanted]
        if power_strip and outlets:
            strip: dict = {}
            strip_lock = threading.Lock()

            def outlet(name):
                with strip_lock:  # one strip call for all the outlets (they run in parallel)
                    if "json" not in strip:
                        strip["json"] = power_strip.status()
                return outlet_on(strip["json"], name)
            for name in outlets:
                readers[name] = lambda name=name: outlet(name)
        if "led" in wanted and led_strip:
            readers["led"] = lambda: led_on(led_strip.status())
        if "tasks" in wanted and desk_box["client"]:
            readers["tasks"] = lambda: today_tasks(desk_box["client"].agenda(), date.today())
        if "projects" in wanted and desk_box["client"]:
            readers["projects"] = lambda: project_names(desk_box["client"].projects())
        if "printer" in wanted and printer:
            readers["printer"] = printer.summary
        return readers

    # The seeds come later (greeting_seeds.start below): a hello from the cameras before
    # then gets one at its turn
    greeting_seeds.expect()
    # APPY_PRESENCE=0 turns it off; without the cameras he's always "in the room"
    presence = presence_pkg.build(
        queue_self_started, tools.current_mode, state=room_state,
        kept_news=lambda: "; ".join(filter(None, (
            news.take_kept() if news else None,  # the printer's news kept while he was out
            claude_box["news"].take_kept() if claude_box["news"] else None))) or None,
        on_printer_said=lambda job, kind: news.told(job, kind) if news else None)
    tools.set_presence(presence)
    music_now["hub"] = presence
    # Dummy (the arm) and fifi, through their /appy API (robots/); Dummy's mic forwards what it
    # hears while Appy routes, and those lines join the queue like his own ear's
    # what each of Appy's lines about Dummy is to him (a dig, praise, plain talk) is the model's call
    # (robots/tone.py), off the turn's thread; the patterns only if it doesn't answer
    robots = Robots.build(
        power_strip, tools.current_mode,
        queue_turn=lambda text: queue_self_started("robot", text),
        put_heard=lambda text: on_dummy_heard(text),
        classify=IntentClassifier.build(client, os.getenv("MODEL", "google/gemma-4-26b-a4b")))

    def on_dummy_heard(text: str):
        """A line from Dummy's mic, the moment it's heard: a stop goes out now; if it isn't Appy's
        own voice, Tudor's talking (the quiet before an opener is over, as for Appy's ear)."""
        robots.heard_now(text, "dummy_ear")
        if not robots.hears_appy():
            presence.heard_speech(music_now["playing"])
        turn_queue.put(("dummy_ear", text, time.monotonic()))

    tools.set_robots(robots)
    # where Tudor is goes to Dummy (his personality): every move and arrival, and every 60 s
    robots.place = presence.place
    presence.on_place(robots.place_changed)
    robots.start()
    if robots.fifi_watch:  # her battery: when it's low he says so by himself
        fifi_news = FifiNews(queue_self_started, tools.current_mode, presence.is_present, presence.place,
                             robots.fifi_watch.battery)
        fifi_news.start()
    if printer:
        def desk_projects():
            return project_names(desk_box["client"].projects()) if desk_box["client"] else None
        news = PrinterNews(queue_self_started, tools.current_mode, presence.is_present,
                           printer.told, projects=desk_projects, current=printer.summary)
        printer.on_event = news.event
        presence.corner_busy = lambda: printer_busy(printer.summary())
        news.start()

    ear = Ear(on_speech_start=on_speech_start, on_speech_discarded=on_speech_discarded,
              # HEARING-WORKAROUND(respeaker): cap turns while the mic hears music
              utterance_cap=lambda: hearing_workaround.utterance_cap(music))
    over_him = OverHim(ear, release=lambda: ducker.release("user"), quiet=turn_done)

    def on_paused():
        ducker.hold("user")
        status.interrupted()
        ui.wake()

    def on_hushed(line: str):
        turn_times["user"] = time.monotonic()
        hushed(line, presence)
        if not over_him.talking():  # nobody has started talking since
            on_speech_discarded()

    talked_over = talked_over_pkg.TalkedOver(
        speaker, lambda: ear.speaking, on_pause=on_paused, on_carry_on=status.carry_on,
        on_cut=status.cut_off, on_hushed=on_hushed, on_lost=over_him.settled,
        on_taken_back=lambda utterances: take_back(turn_queue, utterances), only_stop=only_stop)
    speaker.on_held = talked_over.tick
    ear.on_nothing = talked_over.nothing
    if fall_silent and not only_stop:
        ear.on_over_him = talked_over.over_him
    robots.one_ear = ear.on_respeaker  # while it hears the room, Dummy's own mic can rest
    ear.start()
    # The ReSpeaker gets what the speakers play, to cancel it (APPY_ECHO_CANCEL, echo.py): while
    # that works, the ear stays open as Appy talks
    echo_cancel = EchoCancel(os.getenv("APPY_ECHO_CANCEL", ""), ear.on_respeaker, two_voices=TwoVoices())
    ear.open_while = echo_cancel.active
    atexit.register(echo_cancel.stop)  # also when he ends before the main loop's finally
    # Whose voice the ear hears, by the sound: next to a recording of what's played (APPY_WHOSE)
    reference = whose.listen_in(ear, echo_cancel)
    atexit.register(reference.stop)
    echo_cancel.start()
    led_ring = Ring(talking=lambda: ear.speaking)  # the ReSpeaker's LEDs follow the voice (APPY_RING, ring.py)
    atexit.register(led_ring.stop)
    led_ring.start()

    def load_music_names():
        """Teach Whisper the names in Tudor's library ("Kiss" was heard as "give me a
        kiss", "Prince" as "grace")."""
        try:
            names = spotify.music_vocabulary()[:MUSIC_HOTWORDS]
        except Exception as e:
            print(f"[music] couldn't read the library for Whisper: {e}")
            return
        ear.set_hotwords(", ".join(names))
        print(f"[music] Whisper knows {len(names)} artist/playlist names")

    # The library index, its artists' tags and the music note, kept fresh in the background
    # (rebuilt when old or after Appy edits a playlist; retried after a bad boot); never
    # blocks boot or a turn
    maintenance = Maintenance(library, matcher, tags, note_reader)
    if spotify:
        threading.Thread(target=load_music_names, daemon=True).start()
        maintenance.start()

    spec_box: dict = {"attacher": None}  # SpecAttacher, once the desk is up

    def show_tool_card(name: str, result: str):
        """Pop a card out next to Appy for tools that have one."""
        if name == "get_weather" and (card := tools.weather_card(result)):
            ui.widget(card)
        if name == "claude_usage":  # the usage card: comes up, then fades like the weather
            claude.tool_card()
        if card := dj.music_card(name, result):
            ui.widget(card)
        if name == "set_mode":  # the mascot's resting face shows the mode
            ui.mode(tools.current_mode())
        if review_box["review"]:  # "Remembered: ..." chip with Undo
            review_box["review"].tool_committed(name, result)
        if attacher and name in ("memory_remember", "memory_forget", "music_dislike"):
            # a new or changed note: re-read the index off the turn's thread
            threading.Thread(target=attacher.refresh, daemon=True).start()
        if spec_box["attacher"] and name in ("desk_add", "desk"):  # a spec changed: attach it afresh
            try:
                added = json.loads(result)
            except ValueError:
                added = None
            if isinstance(added, dict) and added.get("kind") == "spec" and added.get("project"):
                spec_box["attacher"].changed(str(added["project"]))
        if spec_box["attacher"] and name == "desk":  # a spec line taken out: the same
            try:
                done = json.loads(result)
            except ValueError:
                done = None
            if isinstance(done, dict) and done.get("removed") and done.get("project"):
                spec_box["attacher"].changed(str(done["project"]))
        if name in ("memory_remember", "memory_forget"):  # the music note may have changed
            threading.Thread(target=note_reader.refresh, daemon=True).start()
            seeds.refresh_async()  # a forgotten fact is no greeting seed

    model = os.getenv("MODEL", "google/gemma-4-26b-a4b")
    log = SessionLogger(default_logs_dir())
    log.start(model=model, effort=effort_state["value"])

    # Long-term memory lives on the Mac. Its context goes into the system prompt once,
    # here, so the prompt stays byte-for-byte the same all run (KV cache); changes made
    # during the run reach Appy as a note on his next message (Agent.note_memory_change).
    memory = MemoryClient.from_env(log.session_id)
    tools.set_memory(memory)
    note_reader.memory = memory
    note_reader.pickers = [playlist_picker, radio_picker]
    dj.set_taste(memory, [playlist_picker, radio_picker], refresh=note_reader.refresh)
    if memory:  # the maintenance loop makes sure the music note exists and reads it
        maintenance.wake()
    if memory:  # first thing: the Mac drops whatever it has the model doing
        threading.Thread(target=memory.activity, daemon=True).start()
    context = memory.context() if memory else None
    if context is not None:
        notes = len(context["index"].splitlines())
        print(f"[memory] core ~{math.ceil(len(context['core']) / 3.2)} tokens, {notes} notes")
    elif not os.getenv("MEMORY_URL", "").strip():
        print("[memory] off (MEMORY_URL not set)")
    # His version, always (4.4): asked, he knows it without the desk
    version = startup.read_version()
    # The desk (tasks, reminders, project notes) lives on the Mac beside memory
    desk_client = DeskClient.from_memory(memory)
    desk_box["client"] = desk_client
    # What he is and where he runs, from what's on at start
    board_mark = Path.home() / ".local/share/appy/board-asked"  # a board asked for him (handover.py)
    what_he_is = self_block.at_start(os.environ, presence=presence, printer=printer,
                                     desk=desk_client, mark=board_mark)
    projects = ""
    desk_view = None
    spec_attacher = None
    if desk_client:
        def on_projects(projects):
            tools.set_desk_projects(projects)
            ear.set_projects([str(p.get("title") or "") for p in projects])
            if spec_box["attacher"]:
                spec_box["attacher"].refresh()
        desk_view = DeskView(desk_client, ui, on_projects=on_projects)
        desk_view.start()
        desk_box["view"] = desk_view
        tools.set_desk(desk_view)
        desk_view.refresh_projects()
        # Only at startup: the prompt stays fixed (KV cache). New projects arrive in tool results.
        projects = projects_block(desk_view.projects(), desk_view.news(date.today()))
        spec_attacher = spec_box["attacher"] = SpecAttacher(desk_view)
    else:
        tools.set_desk(None)
    # What's the same at every launch first, the rest after the tools: the Mac reuses its reading
    # of the prompt up to the first difference (prompt_parts.py)
    prompt = prompt_parts.build(
        load_system_prompt(), memory_on=memory is not None, context=context,
        version_line=startup.version_line(version), self_block=what_he_is, projects=projects,
        extra=robots_pkg.CHATTY_PROMPT if robots.chatty else "",  # testing the robots: he can say so
        last_time=last_time.block(default_logs_dir(), datetime.now().astimezone(), log.path),
        last=prompt_parts.facts_last())
    # Notes the user names get attached to their message (Gemma rarely calls memory_read)
    attacher = NoteAttacher(memory, context["index"]) if memory and context else None
    # One real thing of his for the greetings (desk, memory, weather), gathered in the background
    seeds = greeting_seeds.start(desk_view, memory.context if memory else None,
                                 lambda: tools.TOOL_MAP["get_weather"](0),
                                 settled=lambda: opener_topics.settled_keys(desk_client))
    titles = address.Address()  # when he says "sir"/"boss": about 1 reply in 3, chosen in code
    # What openers talk about (4.4 PR 3): journal moments and follow-ups, ideas on notes and
    # specs, memory; the cooldown is the greeting seeds' own. Only with the cameras (no remarks,
    # no openers); APPY_OPENERS=0 turns them off
    # Loose ends (4.4 PR 4): the Mac's open threads as one more kind; his answer to one gets a
    # hint so the model can close it (loose_ends.py). Any topic he answers rests for 30 days
    topics = loose = None
    if presence.remarks is not None and presence.remarks.openers is not None:
        loose = LooseEnds(desk_client) if desk_client else None
        topics = opener_topics.build(seeds, desk_view, desk_client, memory.context if memory else None)
        topics.start()
        presence.set_topics(topics, loose, opener_topics.Answered(seeds))
    if os.getenv("APPY_DUMP_PROMPT"):  # exactly what the model gets as its system prompt
        dump = log.path.with_suffix(".prompt.txt")
        try:
            dump.parent.mkdir(parents=True, exist_ok=True)
            dump.write_text("\n\n[After the tools]\n".join(p for p in (prompt.fixed, prompt.facts) if p),
                            encoding="utf-8")
            print(f"[memory] system prompt -> {dump}")
        except OSError as exc:
            print(f"[memory] couldn't write {dump}: {exc}")
    if memory:  # logs left behind by a crash or while the Mac was down
        threading.Thread(target=memory.upload_leftovers, args=(log.path.parent, log.path),
                         daemon=True).start()

    # The workbench tablet is Appy's screen (APPY_TABLET=0 turns it off): notes typed there
    # come to the overlay and to his next turn; a measurement request is said once
    copyable, clipboard = Copyable(), Klipper()

    def on_tablet_note(note: dict):
        print(f"[tablet] note: {note['text'][:60]!r}")
        ui.note(note["id"], note["text"], (note.get("at") or "")[11:16])
        agent.note_for_next_turn(note_line(note))
        copyable.offer(note["text"], "note")

    def on_tablet_request(req: dict):
        print(f"[tablet] measurement request: {len(req['items'])} item(s)")
        if presence.is_present() and tools.current_mode() != "focus":
            queue_self_started("tablet", request_turn(req))

    tablet = tablet_box["tablet"] = tablet_pkg.build(
        on_note=on_tablet_note, on_request=on_tablet_request,
        diagrams=Diagrams(fix=llm_fixer(JsonLLM(client, os.getenv("MODEL", "google/gemma-4-26b-a4b"),
                                                max_tokens=1200))))
    tools.set_tablet(tablet)

    # Screen sight (4.5 piece 2): the KWin window watcher (APPY_ACTIVITY=0 turns it off), "look at
    # this" (APPY_LOOK=0), and opening and closing apps
    app_index = AppIndex()
    activity = activity_pkg.build(entries=app_index.name_for, counting=presence.is_present)
    # started in the main loop's try, so its finally always unloads the KWin script
    # Screen remarks (4.5 PR 5): a long stretch, a notable app opened, back on a project after
    # days away, and the `screen` opener kind, through 4.4's openers (only with the cameras;
    # APPY_SCREEN_REMARKS=0, APPY_ACTIVITY=0 or APPY_OPENERS=0 turn them off). What was said is
    # kept with the greeting seeds' cooldown, so a restart doesn't say it again
    if presence.remarks is not None:
        presence.remarks.remember(seeds.is_fresh, seeds.use)
        presence.set_screen(screen_pkg.build(activity, fresh=seeds.is_fresh, use=seeds.use))
    looker = look_pkg.build(client, model, activity=activity, store=tablet.store if tablet else None)
    tools.set_look(looker)
    tools.set_apps(Apps(app_index, activity=activity, kwin=KWinScripts()))

    # Screenshots (jv4.6.3, APPY_SCREENSHOTS=0 turns them off): one list of his screenshots, Appy's
    # looks, whiteboard photos and smartboard pages (the overlay's panel), sent to the Lab Hub's
    # smartboard or the tablet only when he asks; a page back is said in one line
    shots = shots_pkg.build(
        os.environ, ui=ui, tablet=tablet,
        say=lambda t: (queue_self_started("tablet", t)
                       if presence.is_present() and tools.current_mode() != "focus" else None))
    tools.set_screenshots(shots)
    if shots:
        shots.start()

    # Whiteboard capture (APPY_WHITEBOARD=0 turns it off): a background job that reads the board
    # through Dummy's camera, files it, shows it on the tablet and says one line when it's done
    board_job = whiteboard_pkg.build(
        camera=WhiteboardCamera(bench=presence.bench_camera,
                                dummy=os.getenv("DUMMY_URL", "").strip() or "http://127.0.0.1:8080"),
        llm=JsonLLM(client, model, max_tokens=WHITEBOARD_MAX_TOKENS),
        diagrams=tablet.diagrams if tablet else Diagrams(fix=llm_fixer(JsonLLM(client, model,
                                                                              max_tokens=1200))),
        tablet=tablet, desk=desk_view, copyable=copyable, queue=queue_self_started,
        present=presence.is_present, mode=tools.current_mode)
    tools.set_whiteboard(board_job)

    # Claude Code (4.5 piece 3): appy-hook posts to 127.0.0.1:8004; "needs you" / "finished"
    # lines (APPY_CLAUDE_WATCH=0 silences them), the tablet badge and the usage card
    claude = claude_watch.build(ui=ui, tablet=tablet, presence=presence, activity=activity,
                                mode=tools.current_mode, queue=queue_self_started)
    claude_news = claude_box["news"] = claude.news
    tools.set_claude(claude)  # "what's the claude usage like?": the claude_usage tool, forced

    agent = Agent(
        client,
        model=model,
        temperature=float(os.getenv("TEMPERATURE", "0.6")),
        system_prompt=prompt.fixed,
        facts=prompt.facts,
        tools=prompt_parts.tool_order(tools.TOOL_SCHEMAS + (tools.MEMORY_TOOL_SCHEMAS if memory else [])
               + (tools.DESK_TOOL_SCHEMAS if desk_view else [])
               + (power_strip.schemas() if power_strip else [])
               + (led_strip.schemas() if led_strip else [])
               + (printer.schemas() if printer else [])
               + (tools.TABLET_TOOL_SCHEMAS if tablet else [])
               + (tools.SCREENSHOT_TOOL_SCHEMAS if shots else [])
               + (tools.LOOK_TOOL_SCHEMAS if looker else []) + tools.APPS_TOOL_SCHEMAS
               + tools.CLAUDE_TOOL_SCHEMAS + tools.COLORS_TOOL_SCHEMAS
               + (tools.WHITEBOARD_TOOL_SCHEMAS if board_job else []),
               varying=(tools.PRESENCE_TOOL_SCHEMAS if presence.remarks is not None else [])
               + robots.schemas()),
        speaker=speaker,
        ui=ui,
        status=status,
        on_tool_result=show_tool_card,
        stale_tools=tools.STALE_TOOLS,
        log=log,
        compact_at=int(os.getenv("COMPACT_AT", str(COMPACT_AT))),
        tail_budget=int(os.getenv("TAIL_BUDGET", str(TAIL_BUDGET))),
        summary_max=int(os.getenv("SUMMARY_MAX", str(SUMMARY_MAX))),
        context_limit=int(os.getenv("CONTEXT_TOKENS", str(CONTEXT_TOKENS))),
        # APPY_DUMP_COMPACTION=1: write each compaction's prompt + summary next to the log
        compaction_dump=log.path.with_suffix("") if os.getenv("APPY_DUMP_COMPACTION") else None,
        note_attacher=combine(attacher, spec_attacher),
        pinned_expression=tools.pinned_expression,
        keep_latest_tools=frozenset({"look"}),  # "what was the error again?" a few turns on
    )
    if fall_silent:
        agent.cut = talked_over.cut
    if os.getenv("APPY_QUIET_COMPACT", "1") != "0":  # a long talk is shortened while he's quiet
        agent.quiet_model = QuietModel(os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1", model, os.getenv("API_KEY") or "")
    # "Lamp on" and the questions a tool asks: said in code, with no second trip to the model
    if os.getenv("APPY_QUICK_SAY", "1") != "0":
        agent.quick_say = lambda name, args, result: quick_say.line(
            name, args, result, tools.turn_text(), tools.current_mode())
    if os.getenv("APPY_MEANWHILE", "1") != "0":  # "Let me look." while a slow tool runs
        agent.meanwhile = quick_say.meanwhile
    # "Playing it." with no call behind it: judged after the turn, logged, and done after all (redo)
    if os.getenv("APPY_CLAIM_CHECK", "1") != "0":
        agent.on_no_call = ClaimCheck.build(client, model, agent.tools, log)
        if os.getenv("APPY_CLAIM_REDO", "1") != "0":
            def redo(user: str, claim: str, tool: str) -> None:
                if tools.worked_lately(tool):  # "yeah, I added it", and he did, a turn ago
                    print(f"[redo] left alone: {tool} went through lately")
                    return
                turn_queue.put(("redo", REDO.format(claim=claim, user=user), time.monotonic(), user, tool))
            agent.on_no_call.redo = redo
            agent.on_no_call.turn = lambda: turn_times["user"]
    if printer:
        printer.start()  # its events can queue printer news from now on
    handover: Handover | None = None

    def adopt_settings(mode: str, effort: str):
        """The mode and effort the lite Appy was left in."""
        if mode in tools.VALID_MODES and mode != tools.current_mode():
            tools.set_mode(mode)
            ui.mode(tools.current_mode())
        if effort in VALID_EFFORTS and effort != effort_state["value"]:
            set_effort(effort)

    # The Lab Hub (lab_hub.py): the board in the lab reads its cards from the tablet server, and
    # Appy's state and chat from what the overlay is told (APPY_LAB_HUB=0 turns it off)
    # (its workstation, NAS and Mac mini cards: lab_hosts.py, each host polled on its own thread;
    # its 3D model, from Bambu Studio on this machine: bambu_model.py)
    lab_hub = lab_hub_pkg.build(os.environ, version=version, tablet=tablet, printer=printer, dj=dj,
                                desk=desk_client, sessions=claude.sessions, led_strip=led_strip,
                                hosts=lab_hosts.from_env(os.environ),
                                models=bambu_model.from_env(os.environ, printer),
                                power_strip=power_strip, robots=robots)  # Dummy's wake: APPY_HUB_WAKE=1
    if lab_hub:
        ui.add_tap(lab_hub.on_ui)
        # what he writes on the board with the pen, as text (his artists help with the names)
        lab_hub.reader = Reader(client, os.getenv("MODEL", "google/gemma-4-26b-a4b"), lambda: artist_hints(library))
        lab_hub.feed = lab_hub_pkg.UiFeed(ui)  # Appy on the board: the overlay's twin
        ui.add_tap(lab_hub.feed.on_ui)
        # its PROJECTS card opens a project in place (the desk card's payload, shown nowhere else)
        lab_hub.desk_build = lambda slug, part: (desk_box["view"]._build("project", None, slug, part, fresh=False)
                                                 if desk_box["view"] else {"error": "the desk is off"})
        # The board's other Appy (lite, on its laptop) while this one is off: what each tells the
        # other when the board switches (handover.py)
        lab_hub.handover = handover = Handover(
            mode=tools.current_mode, effort=lambda: effort_state["value"],
            told=printer.told if printer else None,
            on_exchange=lambda entries: turn_queue.put(("handover", entries)),
            on_chat=lambda entries: (lab_hub.feed.take(entries), lab_hub.take(entries)),
            on_settings=adopt_settings,
            on_told=lambda job, kind: news.told(job, kind) if news else None,
            on_news=lambda event: news.take_over(event) if news else None,
            mark=board_mark)
        handover.news = news
        handover.song, song_carry.touch = song_carry.export, handover.touch
        handover.on_song = lambda song: song_carry.receive(song, play=True)
        ui.add_tap(handover.on_ui)
        handover.on_ui({"type": "status", "state": status.state})
        lab_hub.on_ui({"type": "status", "state": status.state})
        if ui.last_context:  # how full the context is, if it was told before the hub's tap
            lab_hub.on_ui(ui.last_context)
        lab_hub.start()
    if shots and lab_hub:  # the smartboard: pushes through the hub's feed, pages back through its server
        shots.attach_hub(lab_hub)
    if tablet:  # after the agent: a note typed on the tablet goes to it
        tablet.set_appy_state(status.state)
        tablet.start(os.getenv("APPY_TABLET_HOST", "0.0.0.0").strip() or "0.0.0.0", tablet_pkg.PORT)

    # Presence's bye: ready-made lines, their audio made now, so it plays the moment Tudor
    # steps through the door (the model was 1-11 s late, he was out of earshot)
    byes = Byes(speaker.render)
    bye_limit = TimeLimit()  # presence/turns.py: not at every trip to the door
    threading.Thread(target=byes.warm, daemon=True).start()

    def on_memory_change(line: str):
        agent.note_memory_change(line)
        if attacher:
            attacher.refresh()
        seeds.refresh_async()
        threading.Thread(target=note_reader.refresh, daemon=True).start()
    if memory:  # the overlay's review panel for what the consolidator learned
        review_box["review"] = MemoryReview(memory, ui.memory_proposals, ui.memory_committed,
                                            emit_error=ui.memory_error,
                                            emit_settings=ui.memory_settings,
                                            on_change=on_memory_change)
        review_box["review"].start()

    def _voice_forwarder():
        while ear.running:
            spoken = ear.listen()
            if spoken is None:
                turn_queue.put(("quit", ""))
                break
            if spoken:
                # a stop for the robots goes out now, not behind a turn or the music filter
                count = getattr(spoken, "utterance", None)
                if (spoken := sort_heard(spoken, own_words, robots.heard_now, only_stop)) is None:
                    if count == ear.utterance:  # nobody has started talking since
                        on_speech_discarded()
                    talked_over.nothing(count)
                    continue
                if isinstance(spoken, Heard):  # when it was heard, for the two-ear dedupe
                    spoken.queued = time.monotonic()
                began = getattr(spoken, "began", None)

                def judge(spoken=spoken, began=began) -> str:
                    return who_for(spoken, hearing_workaround.judge(
                        "voice", music, spoken,
                        None if replied_at is None or began is None else began - replied_at,
                        robots_too=tools.current_mode() == "focus", cancelling=echo_cancel.active()),
                        robots.peek, getattr(spoken, "queued", None), began)

                def take(verdict: str | None, spoken=spoken, began=began, count=count) -> None:
                    if verdict == talked_over_pkg.HUSH:
                        print(f"[talked over] quiet: {spoken!r}", flush=True)
                        over_him.settled(count)
                        if count == ear.utterance:
                            talking["since"] = None
                    elif verdict == talked_over_pkg.HIM:
                        talked_over_pkg.put_next(turn_queue, ("voice", spoken, began, count), SELF_STARTED)
                    else:
                        turn_queue.put(("voice", spoken, began, count))
                talked_over.heard(count, spoken, judge, take)

    def cut_off() -> str | None:
        """After speaker.wait(): what was heard of him, if he was cut off; None if he said it all."""
        if not talked_over.cut.is_set():
            return None
        heard = agent.cut_short(speaker.said(), talked_over.hush)
        if heard is not None:
            drop_queued(turn_queue, "redo")  # for something he said in it, or didn't get to
        return heard

    def say_ready(user_text: str, line: str, expression: str, source: str, follow: bool = True):
        """Say a line made in code (no model round), and keep it in the history. `follow` False:
        no window for a line without a name after it (Robots.turn_started)."""
        turn_started()
        talked_over.turn_started()
        presence.heard()
        tools.new_turn(user_text)
        log.user(text=user_text, source=source)
        ear.pause()
        robots.turn_started(follow=follow)  # Dummy's mic hears Appy now, not Tudor
        # a status turn like any other: takes back a typed message's queue_turn, and a spoken
        # one's "listening"; "idle" at the end, as run_turn's finally does
        in_turn["typed"] = False
        status.begin_turn(queued=source == "text")
        try:
            print(f"Appy [{expression}]: {line}\n", flush=True)
            speaker.speak(line)
            now = datetime.now()
            agent.record_said(user_text, line, expression,
                              stamp=tools.turn_stamp(now.strftime("%I:%M %p"),
                                                     now.strftime("%a %-d %b %Y"),
                                                     presence.place_words()))
            speaker.wait()
            cut_off()
        finally:
            status.set_phase("idle")
            ear.resume(grace=ECHO_GRACE_S)
            robots.turn_done(follow=follow)
            over_him.release_user()
            over_him.turn_over()
            talked_over.turn_over()

    threading.Thread(target=_voice_forwarder, daemon=True).start()
    # Pre-heat the LLM server's KV cache in the background; the first turn waits for it
    fixed_id, facts_id = prompt.fingerprint()

    def first_word(seconds: float) -> None:
        print(f"[start] first word {seconds:.1f} s, fixed {fixed_id}, facts {facts_id}")
        log.launch(seconds, fixed_id, facts_id)
    agent.on_first_word = first_word
    if memory and prompt_parts.facts_last():  # the Mac keeps the fixed part warm for the next start
        agent.on_preheated = lambda: threading.Thread(
            target=memory.keep_warm, args=(model, prompt.fixed, agent.tools), daemon=True).start()
    agent.preheat_async()
    tools.prefetch()

    agent.report_context()  # the compact ring starts empty: no conversation yet
    status.publish(force=True)  # clears "booting"
    # Every start greets him (4.4): today's start count now and then, and what's new once
    # after an update. Only the launcher's checkout counts (a dev run would use up the news)
    starts = startup.Starts() if startup.own_starts(startup.ROOT, os.environ) else None
    start_count = starts.record() if starts else None
    start_news = (startup.news_since(starts.announced(), version, startup.whats_new())
                  if starts else None)
    print(f"[startup] start {start_count} today" if starts else "[startup] dev run: not counted")
    if start_news:
        print(f"[startup] announcing {version}")
    if starts and desk_client:  # what was built, for the Mac's idle pass (not from a dev run)
        threading.Thread(target=startup.send_releases, args=(desk_client, version),
                         daemon=True).start()
    queue_self_started("startup", startup.startup_turn(
        datetime.now().hour, start_count, startup.mention_count(start_count, random.Random()),
        start_news, version))
    # Timed reminders said when due (4.4 PR 2), in focus mode too; APPY_ALARMS=0 turns them off.
    # Started after the greeting is queued, so a reminder due at boot comes after the hello
    alarms = None
    if desk_client and os.getenv("APPY_ALARMS", "1").strip() != "0":
        alarms = Alarms(agenda=desk_client.agenda, is_present=presence.is_present,
                        mode=tools.current_mode,
                        queue=lambda text: queue_self_started("alarm", text))
        alarms.start()
    # Dummy and the USB ports left on while he's away from the bench (4.4 PR 3): the strip is
    # read every few minutes, only while openers run
    devices_stop = threading.Event()
    devices_wake = threading.Event()  # chatty switched (robot_chatty): the next read on the new beat
    if presence.remarks is not None:
        robots.on_chatty.append(lambda level: (presence.remarks.chatty_idle(level != "off"),
                                               devices_wake.set()))
    if power_strip and presence.remarks is not None and presence.remarks.openers is not None:
        def watch_devices():
            while not devices_stop.is_set():
                devices_wake.wait(CHATTY_DEVICES_EVERY_S if robots.chatty else DEVICES_EVERY_S)
                if devices_stop.is_set():
                    break
                if devices_wake.is_set():
                    devices_wake.clear()
                    continue  # a new beat: wait it out (no read straight away)
                try:
                    status_json = power_strip.status()
                    seen = {name: outlet_on(status_json, name) for name in ("dummy", "usb")}
                    presence.devices(None if all(v is None for v in seen.values())
                                     else [name for name, on in seen.items() if on])
                except Exception as exc:
                    print(f"[presence] devices: {type(exc).__name__}: {exc}")
        threading.Thread(target=watch_devices, daemon=True).start()
    if handover:
        handover.alarms = alarms
        handover.set_ready()  # the board's laptop may switch to him now
    ready_at = time.monotonic()
    print("Appy ready (voice + UI). Say 'quit' or press Ctrl+C to exit.\n")

    reason = "quit"
    # HEARING-WORKAROUND(respeaker): when Appy last finished replying to a spoken turn
    # that counted on its own ("ok"), on time.monotonic
    replied_at: float | None = None
    # the item being seen to: whose result is still owed (not_said), was it typed and not begun yet,
    # and the number of its utterance
    in_turn: dict = {"owes": None, "typed": False, "count": None}

    def not_said(source: str | None):
        """A turn of his own that came to nothing: whoever queued it may bring it again."""
        if source in REMARK_LIKE:
            presence.remark_result(False)  # still due: it comes in the next quiet minute
        elif source == "printer" and news:
            news.result(False)  # comes again once it's quiet
        elif source == "presence" and news:
            news.hello_result(False)  # the printer news it took is kept again
        elif source == "alarm" and alarms:
            alarms.result(False)
        elif source == "fifi" and fifi_news:
            fifi_news.result(False)  # comes again in a minute
        if source == "claude" and claude_news:
            claude_news.result(False)  # needs-you comes again; finished is gone
        elif source == "presence" and claude_news:
            claude_news.hello_result(False)

    def recover():
        """A turn failed, anywhere in it (run_turns): nothing stays held, shut or waited for."""
        over_him.settled(in_turn["count"])
        talking["since"] = None
        each(speaker.wait,  # what he had said of it
             lambda: in_turn["typed"] and status.begin_turn(queued=True),  # it doesn't wait any more
             lambda: status.set_phase("idle"),
             lambda: ear.resume(grace=ECHO_GRACE_S),
             robots.turn_done,
             over_him.release_user,
             over_him.turn_over,
             talked_over.turn_over,
             lambda: not_said(in_turn["owes"]))

    try:
        if activity is not None and activity.start():  # the KWin script; stopped in finally
            print("[activity] watching the active window")
        behind = backdrop.build(  # dark on a light desktop, light on a dark one, or as he's asked
            ui.backdrop, activity.active_output if activity is not None else lambda: None)
        ui.on_placed = behind.placed
        if activity is not None:
            activity.subscribe(behind.window_changed)
        behind.start()
        tools.set_backdrop(behind)
        ui.emit({"type": "backdrop", "light": None})  # connected already: where is he?
        def one_turn():
            """Take the next item off the queue and see it through; "quit" when that's what it was."""
            nonlocal replied_at
            source, user_input, *heard_meta = turn_queue.get()
            in_turn.update(owes=source, typed=source == "text",
                           count=heard_meta[1] if source == "voice" else None)
            if source == "compact":  # the UI's compact button; runs between turns
                agent.maybe_compact(force=True)
                agent.report_context()  # also when there was nothing to fold
                return None
            if source == "handover":  # the chat the board's lite Appy had; between turns
                agent.take_over(user_input)
                agent.maybe_compact()  # a long one on top of a long talk could be too much
                return None
            if source in SELF_STARTED and handover and hold_self_started(
                    handover.first.is_set(), handover.asked, time.monotonic() - ready_at,
                    before=handover.asked_before):
                # his hello waits a moment for the board's chat; Tudor's own turns never do
                later = threading.Timer(0.25, turn_queue.put, args=((source, user_input, *heard_meta),))
                later.daemon = True
                later.start()
                return None
            if handover and source not in SELF_STARTED:  # what he asked the board's one before it was cut off
                agent.take_over(handover.take_unanswered())
            if source == "bye":  # presence: he just walked out; said at once, no model
                queued_at = heard_meta[0] if heard_meta else time.monotonic()
                if self_started_is_stale(source, queued_at, turn_times["user"], time.monotonic()):
                    return None
                tools.forget_question()  # whatever he was asked, he left
                heard = None
                if bye_limit.take():  # one lately: he goes quietly, only the board is told
                    turn_started()
                    talked_over.turn_started()
                    line, expression = byes.next()
                    samples = byes.audio(line)
                    log.user(text=user_input, source="presence")
                    ear.pause()
                    robots.turn_started()  # Dummy's mic hears Appy now, not Tudor
                    try:
                        print(f"Appy [{expression}]: {line}\n", flush=True)
                        if samples is not None:
                            speaker.play(samples, line)
                        else:  # its audio isn't made yet (just started): make it now
                            speaker.speak(line)
                        now = datetime.now()
                        agent.record_said(user_input, line, expression,
                                          stamp=tools.turn_stamp(now.strftime("%I:%M %p"),
                                                                 now.strftime("%a %-d %b %Y"),
                                                                 presence.place_words()))
                        speaker.wait()
                        heard = cut_off()
                    finally:
                        ear.resume(grace=ECHO_GRACE_S)
                        robots.turn_done()
                        over_him.release_user()
                        over_him.turn_over()
                        talked_over.turn_over()
                presence.turn_answered("bye", ())  # he left: an opener before it wasn't answered
                # a hello waiting: he's back already; the bye talked over: he hasn't left
                if heard is None and not his_next_waits(turn_queue, "presence"):
                    farewell.tell_board(lab_hub, "left")
                return None
            if source in SELF_STARTED:
                queued_at = heard_meta[0] if heard_meta else time.monotonic()
                with turn_queue.mutex:
                    pending = [item[0] for item in turn_queue.queue]
                if held_back(source, pending, talking["since"], time.monotonic(), queued_at):
                    if source == "redo":  # maybe he's saying the same thing again: his turn does it
                        print("[redo] dropped: he's talking")
                        return None
                    # behind his turn: back on the queue in a second, its time kept
                    later = threading.Timer(1.0, turn_queue.put, args=((source, user_input, queued_at),))
                    later.daemon = True
                    later.start()
                    return None
                if source not in NEVER_STALE and self_started_is_stale(
                        source, queued_at, turn_times["user"], time.monotonic()):
                    print(f"[{source}] dropped: Tudor spoke meanwhile, or it waited too long")
                    not_said(source)
                    return None
                if source == "printer" and news:
                    user_input = news.recheck()
                    if not user_input:
                        print("[printer] dropped: told meanwhile (by the board's lite Appy)")
                        return None
                if source == "fifi" and fifi_news:
                    user_input = fifi_news.recheck()
                    if not user_input:
                        print("[fifi] dropped: no longer so")
                        return None
                if source == "alarm" and alarms and not presence.is_present():
                    print("[alarm] held: he left the room; it comes again when he's back")
                    alarms.result(False)
                    return None
                if source in REMARK_LIKE and not presence.remark_wanted():
                    # he moved on, spoke, went into focus or on a break since it was queued
                    print(f"[{source}] dropped: no longer fits")
                    presence.remark_result(False)
                    return None
                if source == "claude" and claude_news:
                    # answered or moved on since it was queued: that line is withdrawn
                    user_input = claude_news.recheck()
                    if not user_input:
                        print("[claude] dropped: answered meanwhile")
                        return None
                turn_started()
                talked_over.turn_started()
                redo_said, redo_tool = heard_meta[1:3] if source == "redo" else ("", "")
                tools.new_turn(redo_said, redo=source == "redo")  # the tools' own guards read what he said
                user_input = greeting_seeds.fill_later(user_input)  # a hello from before the seeds
                # logged as "presence": the memory side leaves those prompts out (it's Appy's own
                # prompt, not something Tudor said)
                log.user(text=user_input,
                         source="presence" if source in LOGGED_AS_PRESENCE else source)
                if memory:
                    threading.Thread(target=memory.activity, daemon=True).start()
                ear.pause()
                robots.turn_started(user_input, source)  # Dummy's mic hears Appy now, not Tudor
                status.begin_turn(queued=False)
                said, heard = False, None
                if source == "claude" and claude_news and claude_news.in_flight_hot():
                    claude.show_hot_card()  # running hot: the card comes up with the line, and fades
                try:
                    now = datetime.now()
                    text, hint = greeting_seeds.split_note(user_input)  # the hello's seed
                    greeting = source in ("startup", "presence")  # a hello: always a title
                    # answering Dummy back: no "sir" note, its "him" would be Dummy
                    title = ("" if source == "redo" or robots.answers_dummy(text, source)
                             else titles.pick(tools.current_mode(), greeting))
                    agent.run_turn(text, hint=address.join(hint, title, robots.hint(text, source)),
                                   stamp=tools.turn_stamp(now.strftime("%I:%M %p"),
                                                          now.strftime("%a %-d %b %Y"),
                                                          presence.place_words()),
                                   effort=effort_state["value"],
                                   force=tools.ForcedCall(redo_tool, None) if redo_tool else None,
                                   act=source not in TALK_ONLY)
                    speaker.wait()
                    said = agent.last_turn_ok  # an LLM error rolled it back: not said (review)
                    if said:
                        heard = cut_off()
                        said = got_across(source, heard, talked_over.hush, speaker.said())
                    if said or heard:
                        presence.appy_spoke(source)  # no opener right after it
                        presence.turn_answered(source, ())  # his next turn isn't to an older opener
                        if source in TALK_ONLY:  # HEARING-WORKAROUND(respeaker)
                            replied_at = time.monotonic()  # his answer needs no "Appy"
                finally:
                    ear.resume(grace=ECHO_GRACE_S)
                    # (nothing heard: the turn is gone, and the last reply is an older one)
                    robots.turn_done(agent.last_reply() if said and heard != "" else "")
                    over_him.release_user()  # his voice did it already, unless the model failed
                    over_him.turn_over()  # the remark rules keep quiet for a minute after any turn
                    in_turn["owes"] = None  # told right here
                    if source in REMARK_LIKE:  # with his line: a yes to it does what it offered
                        presence.remark_result(said, agent.last_reply() if said and heard != "" else "")
                    elif source == "printer" and news:
                        news.result(said, cut=heard is not None, hushed=bool(talked_over.hush))
                    elif source == "fifi" and fifi_news:
                        fifi_news.result(said)
                    elif source == "presence" and news:
                        news.hello_result(said, hushed=bool(talked_over.hush))
                    elif source == "alarm" and alarms:  # not said: due again (review)
                        alarms.result(said and bool(agent.last_reply()))
                    elif source == "startup" and starts and heard is None \
                            and startup.should_mark(said, agent.last_reply(), start_news):
                        starts.mark_announced(version)  # told: old news from now on
                    if source == "claude" and claude_news:
                        claude_news.result(said, cut=heard is not None, hushed=bool(talked_over.hush))
                    elif source == "presence" and claude_news:
                        claude_news.hello_result(said, hushed=bool(talked_over.hush))
                    if handover and source in ("printer", "alarm", "presence"):
                        handover.touch()  # what was told goes along with the chat
                    talked_over.turn_over()  # after those: a hush is about what was just said
                if heard is None or talked_over.hush:  # else Tudor's next line goes first
                    agent.maybe_compact()
                return None
            # HEARING-WORKAROUND(respeaker): while music plays, the song isn't Tudor.
            # Before the quit words, so a lyric can't quit Appy either.
            heard_at = getattr(user_input, "queued", None)  # Appy's mic: when it was heard
            if source in ("dummy_ear", "text"):  # Dummy's mic, or typed: queued as (text, when it came in)
                heard_at, heard_meta = (heard_meta[0] if heard_meta else None), []
            began, count = heard_meta if heard_meta else (None, None)
            over_him.settled(count)
            focus = tools.current_mode() == "focus"
            said_at = heard_at if began is None else began
            verdict = hearing_workaround.judge(
                "voice" if source == "dummy_ear" else source, music, user_input or "",
                None if replied_at is None or began is None else began - replied_at,
                robots_too=focus, cancelling=source == "voice" and echo_cancel.active())
            if user_input and verdict == "drop":
                print(f"[hearing] not for me (music playing, no \"Appy\"): {user_input!r}", flush=True)
                talking["since"] = None
                if count is not None and count == ear.utterance:  # nobody has started talking since
                    on_speech_discarded()
                return None
            # in focus a "quit" without his name waits for the routing: it may not be for him
            if source == "quit" or says_quit(user_input, source, focus):
                print("\nExiting...")
                return "quit"
            if not user_input:
                return None
            # the robots: a stop goes out now; in focus, a line for Dummy or fifi goes to them, and
            # one for nobody here is dropped; a line both mics heard counts once (robots/router.py)
            route = robots.route(user_input, source, heard_at, began)
            if route.action == "robot" or route.stop:
                presence.not_an_answer()
            if route.action == "listen":  # just "Appy": what he says next needs no name
                replied_at = time.monotonic()
                if source == "dummy_ear" or count == ear.utterance:  # else he's already saying it
                    listen_for_him(on_speech_start, on_speech_discarded,
                                   lambda: ear.utterance + turns["begun"], FOLLOW_UP_S)
                return None
            if route.action != "turn":
                def settle():
                    if source == "voice" and count is not None and count == ear.utterance:
                        on_speech_discarded()
                if route.action == "robot":
                    tell_robot(robots, route, user_input, heard_at, began, count,
                               lambda: ear.utterance, settle,
                               lambda line: say_ready(
                                   user_input, line, tools.pinned_expression() or "neutral",
                                   source="voice", follow=False))
                else:
                    print(f"[robots] {route.note}: {user_input!r}", flush=True)
                    settle()
                return None
            if says_quit(user_input, source, focus, his_turn=True):
                print("\nExiting...")
                return "quit"
            dummys_ear = source == "dummy_ear"  # it may be hearing anybody: never a goodbye
            if dummys_ear:
                source = "voice"  # from here on, a spoken line like his own ear's

            talking["since"] = None  # his turn is in
            if source == "voice":
                ui.transcript(user_input, is_final=True)
            else:
                print(f"You (UI): {user_input}")

            # "pair the tablet", "copy that", "put it away" (the usage card): done in code, said as
            # a ready-made line ("show my usage" is a model turn: claude_usage, forced; "open my
            # screenshots" one too: screenshots_panel, never forced)
            if (tablet and (ready := tablet_route(user_input, tablet, copyable, clipboard))) or (
                    ready := claude.route(user_input, tools.pinned_expression() or "neutral")):
                turn_times["user"] = time.monotonic()
                presence.not_an_answer()
                say_ready(user_input, *ready, source=source)
                return None

            if (about := bug_report.reported(user_input)) is not None:  # "that was a bug": kept, in code
                try:
                    kept = bug_report.save(log.path, user_input, about, {
                        "version": version, "mode": tools.current_mode(), "effort": effort_state["value"],
                        "model": model, "prompt": [fixed_id, facts_id]})
                    print(f"[bug] kept: {kept}")
                    ready = ("Got it. I kept the last ten minutes.", "neutral")
                except OSError as exc:
                    print(f"[bug] couldn't keep it: {exc}")
                    ready = ("I couldn't save that one.", "skeptical")
                turn_times["user"] = time.monotonic()
                presence.not_an_answer()
                say_ready(user_input, *ready, source=source)
                return None

            turn_times["user"] = time.monotonic()
            turn_started()
            talked_over.turn_started()
            heard = None
            # a turn of his (not any voice: the DJ's lyrics start the ear too) means he's here
            presence.heard()
            # a "no thanks" to a remark: no offers for a while; a bare yes: do all it offered
            yes_to_remark = presence.replied(user_input)
            tools.new_turn(user_input)  # a yes to "Remove X from Y?" counts from this message on
            clock = tools.turn_time()  # the stamp and forced_call (reminder times) read the same clock
            now, day = clock.strftime("%I:%M %p"), clock.strftime("%a %-d %b %Y")
            log.user(text=user_input, source=source)
            if memory:  # the Mac's consolidator yields to live chat
                threading.Thread(target=memory.activity, daemon=True).start()
            ear.pause()  # don't let Appy hear itself
            robots.turn_started(user_input, source, said_at)  # Dummy's mic hears Appy now, not Tudor
            in_turn["typed"] = False
            status.begin_turn(queued=source == "text")
            try:
                force = tools.forced_call(
                    user_input, agent.recent_tools,
                    # HEARING-WORKAROUND(respeaker): only short music commands count
                    strict_music=hearing_workaround.strict_music(source, music),
                    last_reply=agent.last_reply())  # "what's it reading?" after his weather
                agent.run_turn(
                    user_input,
                    hint=address.join(seeds.first_turn(user_input),  # a seed for his greeting
                                      titles.pick(tools.current_mode(),  # sometimes a "sir"
                                                  greeting_seeds.is_greeting(user_input)),
                                      yes_to_remark,
                                      activity.hint() if activity else "",  # what's in front
                                      # his answer to a loose-end question: what it could close
                                      loose.replied(user_input) if loose else "",
                                      robots.hint(user_input, source),  # about Dummy: the framing
                                      robots.fifi_note(user_input, source),  # about Fifi: how she is
                                      claude.hint(user_input),  # old usage numbers: say how old
                                      tools.song_note(user_input, force)),  # "that's my jam": which
                    stamp=tools.turn_stamp(now, day, presence.place_words()),
                    effort=effort_state["value"],
                    force=force,
                )
                if not agent.last_turn_ok:
                    tools.forget_question()  # rolled back, and he heard an apology instead
                if agent.last_turn_ok:  # a failed one was rolled back: his next try counts
                    presence.turn_answered(source, agent.last_turn_tools | ({force.name} if force else set()),
                                           turn_times["user"] if said_at is None else said_at)
                speaker.wait()
                heard = cut_off() if agent.last_turn_ok else None
                if source == "voice" and verdict == "ok":  # HEARING-WORKAROUND(respeaker)
                    replied_at = time.monotonic()  # an answer to this needs no name
            finally:
                ear.resume(grace=ECHO_GRACE_S)
                # a dig at Dummy goes to him (robots/banter.py), if it was heard
                robots.turn_done(agent.last_reply()
                                 if heard is None or talked_over_pkg.told(speaker.said()) else "")
                over_him.release_user()  # Tudor's turn is over; Appy's voice holds its own
                over_him.turn_over()
                talked_over.turn_over()
            # A goodbye answered: the board goes to sleep. Not a line that may be the music's
            # (verdict), nor when he already said more
            if (heard is None and not dummys_ear and verdict == "ok" and agent.last_turn_ok and agent.last_reply()
                    and farewell.is_farewell(user_input) and not his_next_waits(turn_queue)):
                farewell.tell_board(lab_hub, "said")
            # Between turns, once Appy has finished speaking; anything said meanwhile is
            # queued in turn_queue, not lost. Cut off, he takes that line first
            if heard is None or talked_over.hush:
                agent.maybe_compact()
            return None

        run_turns(one_turn, recover)
    except KeyboardInterrupt:
        print("\nExiting...")
    except Exception:
        reason = "error"
        raise
    finally:
        ducker.close()  # first: the launcher SIGTERMs us 5 s after Ctrl+C
        speaker.cut()  # silent at once, not when everything below is done
        if handover:
            handover.bye()  # the board switches to its lite Appy at once
        if activity is not None:  # second, quick: a KWin script left loaded would outlive Appy
            try:
                activity.stop()
            except Exception as exc:
                print(f"[activity] couldn't stop: {type(exc).__name__}: {exc}")
        background.stop()  # before the slow parts (log upload), so no "Appy" device lingers
        reference.stop()
        echo_cancel.stop()
        led_ring.stop()
        if alarms:
            alarms.stop()
        devices_stop.set()
        devices_wake.set()
        if topics:
            topics.stop()
        log.end(reason=reason)
        robots.close()
        presence.stop()  # after the log: stopping waits on the camera threads
        if news:
            news.stop()
        if fifi_news:
            fifi_news.stop()
        if printer:
            printer.stop()
        if review_box["review"]:
            review_box["review"].stop()
        if desk_view:
            desk_view.stop()
        if lab_hub:
            lab_hub.stop()
        if shots:
            shots.stop()
        if tablet:
            tablet.stop()
        if board_job:
            board_job.stop()
        claude.stop()
        if memory:
            uploaded = memory.upload_log(log.path)
            print(f"[memory] log {'uploaded' if uploaded else 'kept locally'}")
        ear.stop()
        speaker.close()


if __name__ == "__main__":
    main()
