"""What the rig tries on him. A scenario is a function of the Rig, by its name; `fresh` ones start an
Appy of their own, the others share one."""
import collections
import json
import os
import random
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

import audio
from model import Model, Reply
from world import MIC_RATE, RATE, RUN, SPEAKERS, World

ROOT = Path(__file__).resolve().parent.parent.parent
OVER_HIM = Path("/rig/over-him")  # real recordings, read only: nothing of them is printed or kept
OWNER = "bm_george"  # the voice that plays the owner; his own is am_puck

QUESTION = "What's next on the list?"
OTHER = "No, I meant the other project."
MORE = "And how heavy is it?"
STOP = "Okay, that's enough."
ROBOT_STOP = "Dummy, stop!"
WEATHER = "What's the weather like?"
SAID = (QUESTION, OTHER, MORE, STOP, ROBOT_STOP, WEATHER, "Thanks, that helps a lot.", "Tell me about the dock.",
        "Which one is still open?", "How long does that take?")
LONG = ("[neutral] There are three things open on the rover, the dock, the wiring for the display, and the last "
        "test drive on the carpet. The dock is the big one, because the printer needs another hour for its base. "
        "The wiring is done on paper, and nobody has soldered it yet. After that it only needs a clean floor and "
        "a full battery, and then it can drive the whole round on its own.")
SHORT = "[happy] The other one is nearly finished."


# How loud the owner and what's left of Appy are in the mic, left and right, in dB: as in the real takes
OWNER_DB, ECHO_DB = (-30, -27), (-50, -24)


class Failed(Exception):
    """What the rest of a scenario needs didn't happen."""


class Appy:
    """One running main.py."""
    count = holds = 0

    def __init__(self, rig: "Rig", settle: str = "2", env: dict | None = None):
        Appy.count += 1
        self.rig, self.events, self.out, self.shown = rig, [], [], []
        self._read = 0
        (RUN / "events.jsonl").write_text("")
        self.log = (rig.out / f"appy-{Appy.count}.log").open("w")
        self.began = time.monotonic()
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "dev/rig/appy.py")], cwd=ROOT, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, errors="replace", env={**os.environ, "RIG_SETTLE_S": settle, "APPY_WHOSE": "0" if rig.judge == "hook" else "", **(env or {})})
        threading.Thread(target=self._pull, daemon=True).start()
        threading.Thread(target=self._overlay, daemon=True).start()

    def _pull(self) -> None:
        for line in self.proc.stdout:
            self.out.append((time.monotonic(), line.rstrip("\n")))
            if not self.rig.private:
                self.log.write(f"{time.monotonic() - self.began:8.2f} {line}")
                self.log.flush()

    def _overlay(self) -> None:
        """The overlay's side of the WebSocket: what he shows."""
        from websockets.sync.client import connect
        while self.proc.poll() is None:
            try:
                with connect("ws://127.0.0.1:8001/ws") as ws:
                    self.ws = ws
                    for raw in ws:
                        self.shown.append((time.monotonic(), json.loads(raw)))
            except Exception:
                time.sleep(0.1)

    def do(self, what: str, **more) -> None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(json.dumps({"do": what, **more}).encode(), str(RUN / "appy.sock"))

    def type(self, text: str) -> None:
        self.ws.send(json.dumps({"type": "user_text", "text": text}))

    def seen(self) -> list[dict]:
        raw = (RUN / "events.jsonl").read_text()
        lines = raw[:raw.rfind("\n") + 1].splitlines()
        self.events += [json.loads(line) for line in lines[self._read:]]
        self._read = len(lines)
        return self.events

    def all(self, event: str, after: float = 0.0, **like) -> list[dict]:
        return [e for e in self.seen() if e["event"] == event and e["at"] >= after
                and all(e.get(k) == v for k, v in like.items())]

    def wait(self, event: str, after: float = 0.0, within: float = 15.0, **like) -> dict:
        until = time.monotonic() + within
        while time.monotonic() < until:
            if found := self.all(event, after, **like):
                return found[0]
            if self.proc.poll() is not None:
                raise Failed(f"he ended ({self.proc.returncode}) before {event} {like}")
            time.sleep(0.01)
        raise Failed(f"no {event} {like or ''} within {within:.0f} s")

    def printed(self, text: str, after: float = 0.0) -> bool:
        return any(text in line for at, line in list(self.out) if at >= after)

    def wait_printed(self, text: str, after: float = 0.0, within: float = 60.0) -> None:
        until = time.monotonic() + within
        while not self.printed(text, after):
            if time.monotonic() > until or self.proc.poll() is not None:
                raise Failed(f"he never printed {text!r}")
            time.sleep(0.02)

    def state(self) -> str:
        return next((m["state"] for _, m in reversed(list(self.shown)) if m.get("type") == "status"), "")

    def face(self) -> str:
        """The last of the status or the listening face the overlay was sent."""
        return next((m.get("state", "listening") for _, m in reversed(list(self.shown))
                     if m.get("type") in ("status", "wake")), "")

    def active(self) -> bool:
        t = time.monotonic()
        self.do("active")
        return self.wait("active", t, 5)["active"]

    def quiet(self, within: float = 40.0, lasting: float = 1.2) -> None:
        """Wait until no turn runs and nothing is being said."""
        until, since = time.monotonic() + within, None
        while time.monotonic() < until:
            events = self.seen()
            last = {}
            for e in events:
                last[e["event"]] = e
            busy = (last.get("audio", {}).get("state", "silent") != "silent"
                    or last.get("ear_paused", {"at": 0})["at"] > last.get("ear_resumed", {"at": 0})["at"]
                    or last.get("turn", {"at": 0})["at"] > last.get("ear_resumed", {"at": 0})["at"])
            now = time.monotonic()
            since = None if busy else since or now
            if since and now - max(since, events[-1]["at"] if events else 0) >= lasting:
                return
            time.sleep(0.05)
        raise Failed(f"he wasn't done within {within:.0f} s (shows {self.face()!r})")

    def stop(self, how: int = signal.SIGINT, within: float = 15.0) -> float:
        """Seconds until he was gone."""
        t = time.monotonic()
        self.proc.send_signal(how)
        try:
            self.proc.wait(within)
        except subprocess.TimeoutExpired:
            self.proc.send_signal(signal.SIGUSR1)
            time.sleep(0.5)
            self.proc.kill()
            self.proc.wait()
            raise Failed(f"still there {within:.0f} s after signal {how}")
        return time.monotonic() - t


class FakeDummy:
    """The arm's /appy API, just enough to be there: which stops came, and when."""

    def __init__(self):
        self.stops: list[float] = []
        me = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): ...

            def answer(self, data):
                raw = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if "/appy/events" in self.path:
                    time.sleep(2)
                    return self.answer({"seq": 0, "events": [], "boot": "rig"})
                self.answer({"live": False, "awake": True})

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/appy/stop":
                    me.stops.append(time.monotonic())
                self.answer({"ok": True})
        server = ThreadingHTTPServer(("127.0.0.1", 8080), Handler)
        server.daemon_threads = True
        server.handle_error = lambda *_: None  # he was ended while it answered
        threading.Thread(target=server.serve_forever, daemon=True).start()


class Rig:
    def __init__(self, out: Path):
        self.out, self.private = out, False
        self.world, self.model, self.dummy = World(out), Model(), None
        self.appy: Appy | None = None
        self.voice: dict[str, np.ndarray] = {}
        self.failed: list[str] = []
        self.name = ""
        # Who says that it's the owner: "hook", the rig, at every line over him (whose.py is off);
        # "whose", whose.py, as in the product, with the speakers' sound in the mic; or "both"
        self.judge = "hook"

    # ---------- results ----------
    def check(self, ok, what: str, detail: str = "") -> bool:
        print(f"  {'ok  ' if ok else 'FAIL'}  {what}{': ' + detail if detail else ''}", flush=True)
        if not ok:
            self.failed.append(f"{self.name}: {what}")
        return bool(ok)

    def note(self, what: str) -> None:
        print(f"        {what}", flush=True)

    def end_appy(self) -> None:
        """Ctrl+C, once the scenarios that shared him are done."""
        if self.appy and self.appy.proc.poll() is None:
            try:
                self.appy.stop()
            except Failed as e:
                self.check(False, "Ctrl+C ended him after that", str(e))

    # ---------- the owner ----------
    def make_voice(self) -> None:
        import onnxruntime as ort
        from kokoro_onnx import Kokoro
        ort.set_default_logger_severity(3)
        os.environ["ONNX_PROVIDER"], was = "CPUExecutionProvider", os.environ["ONNX_PROVIDER"]
        kokoro = Kokoro(str(ROOT / "kokoro-v1.0.onnx"), str(ROOT / "voices-v1.0.bin"))
        os.environ["ONNX_PROVIDER"] = was
        for text in SAID:
            samples, rate = kokoro.create(text, voice=OWNER, speed=1.0, lang="en-us")
            n = len(samples) * MIC_RATE // rate
            self.voice[text] = np.interp(np.arange(n) * rate / MIC_RATE, np.arange(len(samples)), samples) * 0.6

    def say(self, text: str) -> float:
        """The owner says a line. Returns a moment before it's in the mic."""
        t = time.monotonic()
        voice = self.voice[text]
        if self.judge == "whose":
            voice = np.stack([voice * 10 ** ((db - audio.level(voice)) / 20) for db in OWNER_DB], 1)
        self.world.say(voice)
        return t

    def echo(self) -> None:
        """From here on the mic hears him a little."""
        his = audio.level(np.fromfile(RUN / f"voice-{self.appy.all('made')[0]['n']}.f32", "<f4"))
        self.world.leak(*(db - his for db in ECHO_DB))

    def mumble(self, seconds: float = 0.9) -> float:
        """Sound with a voice's shape and no words: an utterance that comes to nothing. For whose.py it's as
        loud as the owner (a cough, a hum): far under what's left of Appy it isn't to be noticed."""
        t = time.monotonic()
        line = self.voice[OTHER][::-1][:int(seconds * MIC_RATE)]
        if self.judge == "whose":
            line = np.stack([line * 10 ** ((db - audio.level(line)) / 20) for db in OWNER_DB], 1)
        else:
            line = line / np.abs(line).mean() * 0.003
        self.world.say(line)
        return t

    def real_takes(self) -> list[tuple[str, np.ndarray]]:
        """(the owner or a noise, both channels of the mic) from his recordings: what was said over him."""
        takes = []
        for folder in take_folders():
            data = json.loads((folder / "events.json").read_text())
            with wave.open(str(folder / "mic.wav")) as w:
                mic = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, w.getnchannels()) / 32768
            for e in data["events"]:
                if e["who"] in ("tudor", "noise") and not e["music"]:
                    a, b = (int((e[k] - data["mic_t0"]) * data["rate"]) for k in ("at", "until"))
                    kind = "a noise" if e["who"] == "noise" else "a line, him quiet" if "alone" in e["round"] else "a line over him"
                    takes.append((kind, mic[a:b]))
        return takes

    def signal(self, after: float | None) -> None:
        """From here on, every line over him is signalled this many seconds after it began (None: not)."""
        self.appy.do("auto", after=None if self.judge == "whose" else after)

    # ---------- him ----------
    def start(self, **kwargs) -> Appy:
        self.appy = Appy(self, **kwargs)
        return self.appy

    def ready(self, **kwargs) -> Appy:
        """An Appy past his hello, with the echo cancelling settled."""
        self.model.script.clear()
        a = self.start(**kwargs)
        a.wait_printed("Appy ready", within=90)
        a.wait("turn", within=20)
        a.quiet()
        self.until_active()
        return a

    def until_active(self, within: float = 40) -> None:
        until = time.monotonic() + within
        while not self.appy.active():
            if time.monotonic() > until:
                raise Failed("the echo cancelling never got active")
            time.sleep(0.2)

    def learn(self) -> None:
        """For whose.py: the mic hears him from now on, and he talks alone until it knows how much."""
        self.echo()
        for _ in range(2):
            self.turn(Reply(LONG))
            self.appy.quiet(60)

    def turn(self, *replies: Reply, ask: str = QUESTION) -> float:
        """The owner asks and he starts answering out loud. Returns when he was asked."""
        self.model.script.clear()
        self.model.script.extend(replies)
        t = self.say(ask)
        self.appy.wait("line", t)
        return t

    def made(self, after: float, until: float = 1e12) -> list[np.ndarray]:
        """The audio of the lines that began to be heard, in order."""
        by_text = collections.defaultdict(list)
        for e in self.appy.all("made"):
            by_text[e["text"]].append(e["n"])
        return [np.fromfile(RUN / f"voice-{by_text[e['text']][-1]}.f32", "<f4")
                for e in self.appy.all("line", after) if e["at"] < until and by_text[e["text"]]]

    def speakers(self, t0: float, t1: float | None = None) -> tuple[np.ndarray, float]:
        """What the speakers played, and when its first sample was."""
        spk, _, zero = self.world.tape.between(t0, time.monotonic() if t1 is None else t1)
        return spk, zero

    def played(self, after: float, until: float | None = None) -> audio.Played:
        spk, zero = self.speakers(after, until)
        made = self.made(after, until or 1e12)
        p = audio.compare(spk, made, after - zero)
        if (p.lost_ms or p.clicks) and not self.private:  # to listen to
            name = self.out / f"{self.name}-{int(after)}"
            for end, rate, x in (("heard", RATE, spk), ("made", audio.RATE, np.concatenate(made) if made else spk[:0])):
                with wave.open(f"{name}-{end}.wav", "wb") as w:
                    w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
                    w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
        return p

    def silence(self, since: float, lasting: float = 0.4) -> float | None:
        """Seconds from `since` until the speakers were quiet (for `lasting` at least)."""
        spk, zero = self.speakers(since - 0.5)
        at = audio.silent_from(spk, RATE, since - zero, lasting)
        return None if at is None else at + zero - since

    def owners_first_sound(self, after: float) -> float:
        _, mic, zero = self.world.tape.between(after, time.monotonic())
        at = audio.onset(mic, RATE)
        if at is None:
            raise Failed("the mic never got the owner's line")
        return zero + at


def scenario(fn=None, *, fresh: bool = False, judge: str = "both", also: bool = False):
    """`judge`: see Rig; the ones that share an Appy are "hook", and with `also` "whose" too, after that."""
    def add(f):
        f.fresh, f.judge, f.also = fresh, judge if fresh else "hook", also
        SCENARIOS[f.__name__] = f
        return f
    return add(fn) if fn else add


SCENARIOS: dict = {}


def names() -> str:
    return "\n".join(f"{name:18} {(fn.__doc__ or '').strip().splitlines()[0]}" for name, fn in SCENARIOS.items())


# ---------- the scenarios ----------
@scenario(fresh=True)
def startup(rig: Rig):
    """From the start to his first word and a whole hello, with the real 25 s of settling"""
    rig.model.script.append(Reply("[happy] Good to see you, boss. The bench is clear and the printer is idle."))
    a = rig.start(settle="")
    a.wait_printed("Appy ready", within=90)
    ready = time.monotonic() - a.began
    a.wait("line", within=20)
    a.quiet()
    first = rig.played(a.began)
    rig.check(first.whole(), "his hello is whole", str(first))
    rig.note(f"ready after {ready:.1f} s, first word at the speakers after {first.first + 0:.1f} s")
    rig.until_active()
    rig.note(f"the echo cancelling was active {time.monotonic() - a.began:.1f} s after the start")
    rig.check(len(rig.world.modules_of_appy()) == 3, "his output and the two loopbacks are there")
    t = rig.turn(Reply(SHORT))
    a.quiet()
    rig.check(rig.played(t).whole(), "a question after that is answered", str(rig.played(t)))


@scenario
def question(rig: Rig):
    """A spoken question, answered out loud"""
    a = rig.appy
    t = rig.turn(Reply(LONG))
    a.quiet()
    p = rig.played(t)
    asked = rig.owners_first_sound(t) + len(rig.voice[QUESTION]) / MIC_RATE
    rig.check(p.whole() and p.lines == 4, "the whole answer is heard", str(p))
    spk, zero = rig.speakers(t)
    rig.note(f"from the end of the question to his first sound: {zero + p.first - asked:.2f} s (model: 0.15 s)")
    rig.check(a.face() == "idle", "the overlay is idle after it", a.face())


def over(rig: Rig, line: str | None, *replies: Reply, after: float = 2.5, first: Reply | None = None,
         ask: str = QUESTION) -> tuple[float, float]:
    """He answers QUESTION at length, and `after` seconds into it the owner says `line` (None: a mumble).
    Returns when he was asked, and when that line's first sound was in the mic."""
    a = rig.appy
    rig.signal(0)
    t = rig.turn(first or Reply(LONG), *replies, ask=ask)
    time.sleep(after)
    s = rig.mumble() if line is None else rig.say(line)
    a.wait("hold", s, 5)
    time.sleep(0.4)
    return t, rig.owners_first_sound(s)


def how_fast(rig: Rig, sound: float) -> None:
    """From the owner's first sound, and from the signal, to silence at the speakers."""
    signal_at = rig.appy.all("hold", sound)[0]["at"]
    quiet = rig.silence(sound, lasting=0.3)
    rig.check(quiet is not None and sound + quiet - signal_at < 0.15, "he falls silent",
              f"{quiet * 1000:.0f} ms after the owner's first sound, {(sound + quiet - signal_at) * 1000:.0f} ms "
              "after the signal" if quiet is not None else "never")


def answered(rig: Rig, after: float, what: str = "the next line is answered") -> None:
    """The SHORT reply is heard, whole, and how long after the owner stopped talking."""
    p = rig.played(rig.appy.wait("line", after, text=SHORT.split("] ")[1])["at"] - 0.3)
    rig.check(p.whole() and p.lines == 1, what, str(p))


@scenario(also=True)
def line(rig: Rig):
    """Talked over with a line for him: silent at once, and that line is the next turn"""
    a = rig.appy
    t, sound = over(rig, OTHER, Reply(SHORT), first=Reply(LONG, cps=25))
    how_fast(rig, sound)
    cut = a.wait("cut", sound, 10)["at"]
    turn = a.wait("turn", cut, 10)
    a.quiet()
    rig.check(turn["text"] == OTHER, "the line is the next turn", repr(turn["text"]))
    answered(rig, cut)
    first, second = [r for r in rig.model.requests if not r.side and r.at > t][:2]
    rig.check(first.hung_up is not None and first.hung_up - cut < 0.5, "the model is hung up on",
              f"{(first.hung_up - cut) * 1000:.0f} ms after the cut" if first.hung_up else "never")
    ended = sound + len(rig.voice[OTHER]) / MIC_RATE
    spk, zero = rig.speakers(cut)
    rig.note(f"from the end of the line to the cut {cut - ended:.2f} s, to his next word "
             f"{zero + audio.onset(spk, RATE) - ended:.2f} s")
    said = [m["content"] for m in second.body["messages"] if m["role"] == "assistant"][-1]
    rig.check(LONG.split("] ")[1].startswith(said) and 10 < len(said) < 150, "the history has only what was heard",
              repr(said))
    rig.check(not a.all("line", cut + 0.05, text=LONG.split(". ")[1] + "."), "nothing of the old reply is said later")


def goes_on(rig: Rig, t: float, sound: float, what: str) -> audio.Played:
    p = rig.played(t)
    rig.check(p.lines == 4 and p.lost_ms == 0 and p.clicks == 0 and len(p.holes) + sum(b > 300 for b in p.between) <= 1,
              what, str(p))
    on = rig.appy.all("carry_on", sound)
    if on:
        rig.note(f"held for {on[0]['at'] - rig.appy.all('hold', sound)[0]['at']:.2f} s")
    return p


@scenario
def noise(rig: Rig):
    """Talked over by something without words: he goes on from there with nothing lost"""
    a = rig.appy
    t, sound = over(rig, None)
    how_fast(rig, sound)
    a.wait("carry_on", sound, 10)
    a.quiet()
    goes_on(rig, t, sound, "all of his answer is heard, in one piece but for the hold")
    rig.check(len(a.all("turn", sound)) == 0, "no turn comes of it")
    rig.check(a.face() == "idle", "the overlay is idle after it", a.face())


@scenario
def noises(rig: Rig):
    """Five noises in one answer: still nothing lost"""
    a = rig.appy
    rig.signal(0)
    t = rig.turn(Reply(LONG))
    for _ in range(5):
        time.sleep(1.2)
        s = rig.mumble(0.6)
        a.wait("hold", s, 5)
        a.wait("carry_on", s, 10)
    a.quiet()
    p = rig.played(t)
    rig.check(p.lines == 4 and p.lost_ms == 0 and p.clicks == 0, "all of his answer is heard", str(p))


@scenario(also=True)
def stop(rig: Rig):
    """Talked over with "stop": he's quiet, doesn't answer, and hears the next question"""
    a = rig.appy
    t, sound = over(rig, STOP)
    how_fast(rig, sound)
    cut = a.wait("cut", sound, 10)["at"]
    a.quiet()
    time.sleep(1)
    rig.check(not a.all("turn", sound), "no turn comes of it")
    spk, _ = rig.speakers(cut + 0.1)
    rig.check(np.abs(spk).max() < audio.QUIET, "not a sound after it")
    rig.check(a.face() == "idle", "the overlay is idle after it", a.face())
    u = rig.turn(Reply(SHORT), ask=MORE)
    a.quiet()
    answered(rig, u, "the next question is answered")

    turns = [r for r in rig.model.requests if not r.side]
    told = turns[-1].last_user
    rig.check("that's enough" in told and MORE in told, "the model is told he was cut off by it")


@scenario(also=True)
def robot_stop(rig: Rig):
    """Talked over with a stop for the arm: that goes out at once, and he goes on"""
    a = rig.appy
    before = len(rig.dummy.stops)
    t, sound = over(rig, ROBOT_STOP)
    how_fast(rig, sound)
    a.wait("carry_on", sound, 10)
    a.quiet()
    stops = rig.dummy.stops[before:]
    ended = sound + len(rig.voice[ROBOT_STOP]) / MIC_RATE
    rig.check(stops, "the arm is stopped", f"{stops[0] - ended:.2f} s after the end of the words" if stops else "")
    goes_on(rig, t, sound, "all of his answer is heard, in one piece but for the hold")
    rig.check(len(a.all("turn", sound)) == 0, "no turn comes of it")


@scenario(also=True)
def thinking(rig: Rig):
    """A line while he still thinks: that one is answered, and he's hung up on the first"""
    a = rig.appy
    rig.signal(0)
    rig.model.script.clear()
    rig.model.script.extend([Reply(LONG, first=6), Reply(SHORT)])
    t = rig.say(QUESTION)
    turn = a.wait("turn", t)["at"]
    time.sleep(1)
    s = rig.say(OTHER)
    second = a.wait("turn", s, 12, text=OTHER)
    a.quiet()
    first = next(r for r in rig.model.requests if not r.side and r.at > turn - 0.1)
    rig.check(first.hung_up is not None, "the model is hung up on")
    rig.check(not first.sent, "before it wrote anything")
    answered(rig, second["at"])
    rig.check(len(a.all("line", t)) == 1, "and only that is said")
    asked = [r for r in rig.model.requests if not r.side][-1].last_user
    rig.check(QUESTION.rstrip("?.") in asked, "the model still knows the first question", repr(asked[-200:]))


@scenario
def between(rig: Rig):
    """A line between two of his sentences, while the model is slow to write the second"""
    a = rig.appy
    first = LONG.index(". ") + 2
    t, sound = over(rig, OTHER, Reply(SHORT), first=Reply(LONG, pause=(first + 8, 14)), after=9)
    cut = a.wait("cut", sound, 10)["at"]
    a.quiet()
    rig.check(len(a.all("line", t, )) == 2, "his first sentence, then the answer to the line",
              f"{len(a.all('line', t))} lines")
    answered(rig, cut)
    p = rig.played(t, cut)
    rig.check(p.whole(), "the first sentence was heard whole", str(p))


@scenario(also=True)
def twice(rig: Rig):
    """Two lines over him, one right after the other: neither is lost"""
    a = rig.appy
    t, sound = over(rig, OTHER, Reply(SHORT), Reply(SHORT))
    time.sleep(max(0, sound + len(rig.voice[OTHER]) / MIC_RATE + 0.5 - time.monotonic()))
    rig.say(MORE)
    a.wait("turn", sound, 20, text=MORE)
    a.quiet()
    asked = [e["text"] for e in a.all("turn", sound)]
    rig.check(asked == [OTHER, MORE], "both are turns, in that order", repr(asked))
    p = rig.played(a.all("turn", sound, text=MORE)[0]["at"])
    rig.check(p.whole() and p.lines == 1, "the second is answered", str(p))
    rig.check(a.face() == "idle", "the overlay is idle after it", a.face())


@scenario
def noise_line(rig: Rig):
    """A noise over him, and at once a line"""
    a = rig.appy
    t, sound = over(rig, None, Reply(SHORT))
    time.sleep(max(0, sound + 0.9 + 0.35 - time.monotonic()))
    rig.say(OTHER)
    turn = a.wait("turn", sound, 20)
    a.quiet()
    rig.check(turn["text"] == OTHER, "the line is the next turn", repr(turn["text"]))
    answered(rig, turn["at"])


@scenario
def tool(rig: Rig):
    """A line while a tool of his runs: it finishes, and its answer isn't said"""
    a = rig.appy
    rig.signal(0)
    a.do("tool", seconds=4)
    rig.model.script.clear()
    rig.model.script.extend([Reply(tool=("get_weather", {"day": 0})), Reply(SHORT)])
    t = rig.say(WEATHER)
    a.wait("tool", t, 15)
    time.sleep(0.7)
    s = rig.say(OTHER)
    turn = a.wait("turn", s, 15, text=OTHER)
    a.quiet()
    a.do("tool", seconds=0)
    done = a.wait("tool_done", t)["at"]
    rig.check(turn["at"] > done, "the tool finished first", f"the next turn {(turn['at'] - done) * 1000:.0f} ms after it")
    rig.check(len(a.all("line", t)) == 1, "nothing of its answer is said")
    answered(rig, turn["at"])
    turns = [r for r in rig.model.requests if not r.side and r.at > t]
    rig.check(len(turns) == 2 and any(x in turns[-1].last_user for x in ("hasn't been told", "before you answered")),
              "the model knows that he said nothing of it",
              f"{len(turns)} requests, {turns[-1].last_user!r}")


@scenario(also=True)
def own_line(rig: Rig):
    """A line over something he said by himself"""
    a = rig.appy
    rig.signal(0)
    rig.model.script.clear()
    rig.model.script.extend([Reply(LONG), Reply(SHORT)])
    t = time.monotonic()
    a.do("self", source="robot", text="[Dummy put the pliers down on the mat. Tell him in a line.]")
    a.wait("line", t, 20)
    time.sleep(2)
    s = rig.say(OTHER)
    a.wait("hold", s, 5)
    time.sleep(0.4)
    how_fast(rig, rig.owners_first_sound(s))
    turn = a.wait("turn", s, 12)
    a.quiet()
    rig.check(turn["text"] == OTHER, "the line is the next turn", repr(turn["text"]))
    answered(rig, turn["at"])


@scenario
def holds(rig: Rig):
    """Held for half a second, 24 times in one answer: is the sound right after that whole"""
    a, n = rig.appy, 0
    t = rig.turn(Reply(LONG))
    while n < 24 and len(a.all("line", t)) < 4:
        time.sleep(0.35)
        n += 1
        a.do("over_unheard", n=Appy.holds + n)
        time.sleep(0.5)
        a.do("nothing", n=Appy.holds + n)
    Appy.holds += n
    a.quiet()
    p = rig.played(t)
    rig.check(p.lost_ms == 0 and p.slips <= 2 and p.clicks == 0, f"whole after {n} holds", str(p))


@scenario
def no_word(rig: Rig):
    """Held, and the ear never says what came of it: he goes on by himself"""
    a = rig.appy
    t = rig.turn(Reply(LONG))
    time.sleep(2)
    s = time.monotonic()
    Appy.holds += 1
    a.do("over_unheard", n=Appy.holds)
    a.wait("hold", s, 5)
    on = a.wait("carry_on", s, 12)["at"]
    a.quiet()
    goes_on(rig, t, s, "all of his answer is heard, in one piece but for the hold")
    rig.check(on - s < 6, "within 6 s", f"{on - s:.1f} s")


@scenario
def error(rig: Rig):
    """An exception in a turn: the next one works"""
    a = rig.appy
    a.do("fail")
    rig.model.script.clear()
    t = rig.say(QUESTION)
    a.wait_printed("[turn] failed", t, 15)
    a.quiet()
    rig.check(a.face() == "idle", "the overlay is idle after it", a.face())
    u = rig.turn(Reply(SHORT), ask=MORE)
    a.quiet()
    answered(rig, u, "the next question is answered")


@scenario
def model_refuses(rig: Rig):
    """The model answers 500: he says so once, and the next question works"""
    a = rig.appy
    rig.model.script.clear()
    rig.model.script.extend([Reply(status=500)] * 2)
    t = rig.say(QUESTION)
    a.wait("turn", t)
    a.quiet()
    rig.check(len(a.all("line", t)) == 1, "he says that he can't answer", f"{len(a.all('line', t))} lines")
    u = rig.turn(Reply(SHORT), ask=MORE)
    a.quiet()
    answered(rig, u, "the next question is answered")
    roles = [m["role"] for m in [r for r in rig.model.requests if not r.side][-1].body["messages"]]
    rig.check(not any(x == y == "user" for x, y in zip(roles, roles[1:])), "no two user messages in a row")


@scenario
def model_breaks(rig: Rig):
    """The connection breaks in the middle of a sentence, then the model hangs in one"""
    a = rig.appy
    for what, reply in (("a broken connection", Reply(LONG, drop_at=160)), ("a model that hangs", Reply(LONG, hang_at=160))):
        rig.signal(0)
        t = rig.turn(reply, Reply(SHORT))
        if reply.hang_at:
            time.sleep(8)  # what it wrote has been said by then
            s = rig.say(OTHER)
            turn = a.wait("turn", s, 12, text=OTHER)
            hung = [r for r in rig.model.requests if not r.side and r.at > t][0]
            rig.check(hung.hung_up and hung.hung_up < turn["at"] + 0.1, f"{what} is hung up on when he's talked over")
            a.quiet()
            answered(rig, turn["at"], "and that line is answered")
        else:
            a.quiet()
            rig.note(f"{what}: {len(a.all('line', t))} lines said, the last {a.all('line', t)[-1]['text'][:60]!r}")
            u = rig.turn(Reply(SHORT), ask=MORE)
            a.quiet()
            answered(rig, u, f"after {what} the next question is answered")


@scenario
def mic_gone(rig: Rig):
    """The ReSpeaker is unplugged in the middle of the owner's sentence, and comes back"""
    a = rig.appy
    before = rig.world.sinks()
    s = rig.say(OTHER)
    a.wait("speech", s, 5)
    rig.world.unplug("respeaker")
    time.sleep(4)
    rig.check(a.face() == "idle", "the overlay isn't left listening", a.face())
    rig.world.plug("respeaker")
    back = time.monotonic()
    rig.until_active(60)
    rig.note(f"cancelling again {time.monotonic() - back:.1f} s after it was back (2 s of it settling)")
    rig.check(rig.world.sinks()[SPEAKERS] == before[SPEAKERS] and len(rig.world.modules_of_appy()) == 3,
              "his output is there again, once", f"{len(rig.world.modules_of_appy())} modules")
    u = rig.turn(Reply(SHORT), ask=MORE)
    a.quiet()
    answered(rig, u, "the next question is answered")


@scenario
def mic_gone_over(rig: Rig):
    """The ReSpeaker goes while he's held by a line over him: he goes on"""
    a = rig.appy
    rig.signal(0)
    t = rig.turn(Reply(LONG))
    time.sleep(2.5)
    sound = rig.say(OTHER)
    a.wait("hold", sound, 5)
    rig.world.unplug("respeaker")  # before the line is over
    gone = time.monotonic()
    on = a.wait("carry_on", sound, 12)["at"]
    rig.note(f"he goes on {on - gone:.2f} s after it went")
    a.quiet()
    p = rig.played(t)
    rig.note(str(p))
    rig.check(p.lines == 4 and p.lost_ms <= 1500, "he says the rest", f"{p.lost_ms} ms lost at the change of outputs")
    rig.world.plug("respeaker")
    rig.until_active(60)
    u = rig.turn(Reply(SHORT), ask=MORE)
    a.quiet()
    answered(rig, u, "the next question is answered")


@scenario
def speakers_gone(rig: Rig):
    """The speakers go while he talks, and come back: he talks on, and they're used again"""
    a = rig.appy
    t = rig.turn(Reply(LONG))
    time.sleep(2)
    rig.world.unplug("speakers")
    time.sleep(3)
    rig.world.plug("speakers")
    a.quiet(60)
    rig.check(len(a.all("line", t)) == 4, "he says all of it, wherever it's heard")
    rig.note(f"at the speakers, gone for 3 s: {rig.played(t)}")
    rig.until_active(60)
    u = rig.turn(Reply(SHORT), ask=MORE)
    a.quiet()
    answered(rig, u, "the next answer is at the speakers again")
    rig.check(len(rig.world.modules_of_appy()) == 3, "his output is there, once", f"{len(rig.world.modules_of_appy())} modules")


@scenario(also=True)
def leak(rig: Rig):
    """The mic hears him a little, as a board that cancels badly: he doesn't answer or stop for himself"""
    a = rig.appy
    for signal_too in (False, True):
        rig.signal(0 if signal_too else None)
        rig.echo()
        try:
            t = rig.turn(Reply(LONG))
            a.quiet(150)  # stopped at every sentence of his own, it takes him a while
            time.sleep(1.5)
        finally:
            if rig.judge != "whose":
                rig.world.leak()
        a.quiet()
        p = rig.played(t)
        turns = [e for e in a.all("turn", t)][1:]
        if signal_too and rig.judge == "hook":  # nothing promises to survive a detector that's always wrong
            rig.note(f"if every sound of his own were taken for the owner's: held {len(p.holes)} times, "
                     f"{len(turns)} turns of his own voice, {p.lost_ms} ms of the answer unsaid")
            continue
        rig.check(not turns, "no turn comes of his own voice", "; ".join(repr(e["text"]) for e in turns))
        rig.check(p.lines == 4 and p.lost_ms == 0, "all of his answer is heard", str(p))
        if rig.judge == "whose":
            break


@scenario
def real_lines(rig: Rig):
    """Real recordings of the owner over him, and of noises (only counted, never shown)"""
    a, takes = rig.appy, rig.real_takes()
    if not takes:
        return rig.note("there are none on this machine")
    rig.private = True
    counts = collections.Counter()
    for kind, clip in takes:
        rig.signal(0)
        t = rig.turn(Reply(LONG), Reply(SHORT), Reply(SHORT))
        time.sleep(1.5)
        s = time.monotonic()
        rig.world.say(clip)
        a.quiet(90)
        held, turns = a.all("hold", s), a.all("turn", s)
        what = "answered" if turns else "went quiet" if a.all("cut", s) else "went on" if held else "never held"
        if what in ("went on", "never held"):
            p = rig.played(t)
            if p.lost_ms or p.clicks or p.lines != 4:
                what += ", with something lost"
        counts[f"{kind}: {what}"] += 1
    for what, n in sorted(counts.items()):
        rig.note(f"{what}: {n}")
    rig.check(not any("lost" in c for c in counts), "whenever he went on, nothing was lost")


def take_folders() -> list[Path]:
    return [f.parent for f in sorted(OVER_HIM.glob("*/events.json"))]


def takes_of(folder: Path) -> tuple[list[dict], list[dict]]:
    """His lines alone, and the ones with somebody or something over them; each with its two sounds: what
    was played (`played`, 24 kHz) and what the mic had (`mic`), from the same moment on."""
    data = json.loads((folder / "events.json").read_text())
    sound = {}
    for name in ("mic", "played"):
        with wave.open(str(folder / f"{name}.wav")) as w:
            sound[name] = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, w.getnchannels()) / 32768
    alone, over_him = [], []
    events = [e for e in data["events"] if not e["music"]]
    for e in (e for e in events if e["who"] == "appy"):
        other = next((o for o in events if o["who"] in ("tudor", "noise") and e["at"] < o["at"] < e["until"]), None)
        until = max(e["until"], other["until"] if other else 0)
        a, b = (int((x - data["played_t0"]) * data["rate"]) for x in (e["at"], e["until"]))
        played = sound["played"][a:b, 0]
        a, b = (int((x - data["mic_t0"]) * data["rate"]) for x in (e["at"], until))
        take = {"played": np.interp(np.arange(len(played) * 3 // 2) / 1.5, np.arange(len(played)), played),
                "mic": sound["mic"][a:b], "who": other and other["who"], "text": other and other["text"],
                "asked": other and other["at"] - e["at"], "said": re.sub(r"[.!?](?=\s)", ",", e["text"])}
        (over_him if other else alone).append(take)
    return alone, over_him


@scenario(judge="whose", fresh=True)
def takes(rig: Rig):
    """The real recordings played again through whose.py: the owner over him, noises, him alone"""
    from robots.router import stop_target
    from talked_over import is_hush
    folders = take_folders()
    if not folders:
        return rig.note("there are none on this machine")
    rig.private = True
    counts, late, off = collections.Counter(), [], []
    for folder in folders:
        a = rig.ready()
        alone, over_him = takes_of(folder)
        for n, take in enumerate([*alone, *over_him]):
            text, path = take["said"], RUN / f"take-{n}.f32"
            take["played"].astype("<f4").tofile(path)
            a.do("voiced", text=text, path=str(path))
            rig.model.script.clear()
            rig.model.script.extend([Reply(f"[neutral] {text}", first=0.05), Reply(SHORT), Reply(SHORT)])
            t = time.monotonic()
            a.type("Go on.")
            began = a.wait("line", t, 20)["at"]
            time.sleep(TAKE_WAIT_S)  # the speakers are as far behind the line's start, less what pw-cat takes
            rig.world.say(take["mic"])
            time.sleep(len(take["mic"]) / MIC_RATE + 0.5)
            a.quiet(60)
            spk, mic, zero = rig.world.tape.between(began - 0.2, began + 6)
            off.append(audio.lag(spk, take["played"], mic, take["mic"][:, 1]))
            held, turns, cuts = a.all("hold", t), a.all("turn", t)[1:], a.all("cut", t)
            what = "answered" if turns else "quiet" if cuts else "went on"
            if take["who"] == "tudor":
                line = take["text"]
                if turns and len(turns[0]["text"].split()) > len(line.split()) + 3:
                    counts["more than the owner's words in the line he answers (his own before them?)"] += 1
                kind, right = (("a hush", "quiet") if is_hush(line) else ("a robot's stop", "went on") if stop_target(line)
                               else ("a line for him", "answered"))
                counts[f"the owner, {kind}: {'as it should' if held and what == right else what if held else 'he never paused, ' + what}"] += 1
                if held:
                    late.append(held[0]["at"] - began - take["asked"])
            else:
                kind = "a noise" if take["who"] else "nobody"
                counts[f"{kind}: {what}{', after a pause' if held and what == 'went on' else '' if held else ', no pause'}"] += 1
            since = time.monotonic()
            a.do("judge")
            learned = a.wait("judge", since)["learned"]
            asked = "" if take["asked"] is None else f" at {take['asked']:.1f} s"
            pause = f"paused at {held[0]['at'] - began:.1f} s" if held else "no pause"
            rig.note(f"{n:2} {take['who'] or 'nobody'}{asked}: "
                     f"{pause}, {what}{'' if learned else ' (his voice not learned yet)'}")
            if what == "went on":
                p = rig.played(t)
                if p.lost_ms or p.clicks:
                    counts["SOMETHING LOST of a line he went on with"] += 1
                    rig.note(str(p))
        since = time.monotonic()
        a.do("judge")
        judge = a.wait("judge", since)
        rig.check(judge["there"] and judge["learned"], "whose.py still runs, and has learned", str(judge))
        a.stop()
    for what, n in sorted(counts.items()):
        rig.note(f"{n:3} {what}")
    if late:
        rig.note(f"paused {np.median(late):.2f} s (median) after the owner was asked to talk, reaction included; at most {max(late):.2f}")
    rig.note(f"the mic was {np.median(off):.0f} ms behind the speakers here ({min(off):.0f} to {max(off):.0f})")
    rig.check("SOMETHING LOST of a line he went on with" not in counts, "nothing is lost when he goes on")


def ending(rig: Rig, how: int, held: bool) -> None:
    a = rig.ready()
    if held:
        rig.signal(0)
    t = rig.turn(Reply(LONG))
    time.sleep(1.5)
    if held:
        s = rig.say("Which one is still open?")
        a.wait("hold", s, 5)
    asked = time.monotonic()
    took = a.stop(how)
    time.sleep(0.5)
    spk, _, zero = rig.world.tape.between(asked, asked + took + 0.5)
    quiet = audio.silent_from(spk, RATE, max(0.0, asked - zero))
    after = None if quiet is None else max(0.0, quiet + zero - asked)
    rig.check(after is not None and after < 0.4, "he's silent at once", f"{after and round(after, 2)} s after it")
    rig.check(a.proc.returncode in (0, 130, -how), "he didn't crash", f"exit code {a.proc.returncode}")
    rig.check(took < 5, "he's gone in under 5 s (the launcher waits that long)", f"{took:.1f} s")
    left = rig.world.modules_of_appy()
    rig.check(not left, "his output and loopbacks are gone", f"{len(left)} left")
    rig.check(subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True).stdout.strip() == SPEAKERS,
              "the speakers are the default again")
    kids = [p.name for p in Path("/proc").glob("[0-9]*") if (p / "cmdline").exists()
            and b"parec" in (p / "cmdline").read_bytes()]
    rig.check(not kids, "no parec stays behind", f"{len(kids)}")
    rig.check(not a.printed("Traceback", t), "no traceback on the way out")
    log = sorted((Path.home() / ".local/share/appy/logs").glob("*.jsonl"))[-1].read_text().splitlines()
    rig.check(json.loads(log[-1])["type"] == "session_end", "the session log is closed")


@scenario(fresh=True)
def ctrl_c(rig: Rig):
    """Ctrl+C while he talks"""
    ending(rig, signal.SIGINT, held=False)


@scenario(fresh=True)
def ctrl_c_held(rig: Rig):
    """Ctrl+C while he's held"""
    ending(rig, signal.SIGINT, held=True)


@scenario(fresh=True)
def sigterm(rig: Rig):
    """SIGTERM while he talks"""
    ending(rig, signal.SIGTERM, held=False)


@scenario(fresh=True)
def sigterm_held(rig: Rig):
    """SIGTERM while he's held"""
    ending(rig, signal.SIGTERM, held=True)


@scenario(fresh=True)
def killed(rig: Rig):
    """kill -9 while he talks, his output left behind; the next Appy clears up and works"""
    a = rig.ready()
    rig.turn(Reply(LONG))
    time.sleep(1.5)
    old = rig.world.appys_output()
    a.proc.kill()
    a.proc.wait()
    time.sleep(0.5)
    rig.check(len(rig.world.modules_of_appy()) == 3, "his output is left behind")
    a = rig.ready()
    now = rig.world.appys_output()
    rig.check(len(rig.world.modules_of_appy()) == 3 and len(now) == 1 and now != old,
              "the next one made it anew, once", f"output {', '.join(old)}, then {', '.join(now)}")
    t = rig.turn(Reply(LONG))
    a.quiet()
    rig.check(rig.played(t).whole(), "and is heard", str(rig.played(t)))
    a.stop()
    rig.check(not rig.world.modules_of_appy(), "nothing is left after it ends")


@scenario(fresh=True)
def soak(rig: Rig):
    """An hour's worth of mixed turns in a few minutes: nothing grows, nothing gets stuck"""
    a = rig.ready()
    rng = random.Random(7)
    kinds = collections.Counter()
    until = time.monotonic() + rig.minutes * 60

    def stats() -> dict:
        t = time.monotonic()
        a.do("stats")
        return a.wait("stats", t, 10)
    first, memory = None, []
    n = 0
    lines = [s for s in SAID if s not in (STOP, ROBOT_STOP, WEATHER)]
    text = LONG.split("] ")[1].split(". ")
    while time.monotonic() < until:
        n += 1
        kind = rng.choice(("answer", "answer", "line", "noise", "stop", "robot", "tool", "own", "typed", "error",
                           "drop", "refuse", "tool_over"))
        kinds[kind] += 1
        rig.model.script.clear()
        rig.signal(rng.choice((0, 0.15, 0.3)))
        a.do("tool", seconds=rng.choice((0, 0.5, 1.5)))
        long = Reply(f"[neutral] Number {n}. " + ". ".join(rng.sample(text, 2)) + ".", first=0.05, cps=rng.choice((60, 200)))
        brief = Reply(f"[happy] Fine, that was number {n}.", first=0.05)
        t = time.monotonic()
        try:
            if kind == "own":
                rig.model.script.append(brief)
                a.do("self", source="robot", text=f"[Dummy did number {n}. Tell him in a line.]")
                a.wait("turn", t, 20)
            elif kind == "typed":
                rig.model.script.append(brief)
                a.type(rng.choice(lines))
                a.wait("turn", t, 20)
            elif kind in ("tool", "tool_over"):
                rig.model.script.extend([Reply(tool=("get_weather", {"day": 0}), first=0.05), brief, brief])
                rig.say(WEATHER)
                a.wait("tool", t, 20)
                if kind == "tool_over":
                    rig.say(rng.choice(lines))
            elif kind in ("error", "drop", "refuse"):
                if kind == "error":
                    a.do("fail")
                rig.model.script.append({"drop": Reply(long.text, drop_at=40), "refuse": Reply(status=500)}.get(kind, brief))
                rig.say(rng.choice(lines))
                a.wait("turn", t, 20)
            else:
                rig.model.script.extend([long, brief, brief])
                rig.say(rng.choice(lines))
                a.wait("line", t, 20)
                if kind != "answer":
                    time.sleep(rng.uniform(0.2, 2.5))
                    {"line": lambda: rig.say(rng.choice(lines)), "stop": lambda: rig.say(STOP),
                     "robot": lambda: rig.say(ROBOT_STOP), "noise": rig.mumble}[kind]()
            a.quiet(45, lasting=0.5)
        except Failed as e:
            rig.check(False, f"turn {n} ({kind}) went through", str(e))
            if a.proc.poll() is not None:
                return
        rig.world.tape.forget(time.monotonic() - 60)
        if a.face() not in ("idle", "listening"):
            rig.check(False, f"idle after turn {n} ({kind})", a.face())
        if n % 5 == 0:
            now = stats()
            memory.append(now["rss_mb"])
            first = now if n == 15 else first
    time.sleep(3)
    last = stats()
    first = first or last
    rig.note(f"{n} turns: {dict(kinds)}")
    for key in ("threads", "fds", "children", "rss_mb", "objects", "messages", "starts"):
        rig.note(f"{key}: {first[key]} after 15 turns, {last[key]} at the end")
    rig.note(f"threads: {last['names']}")
    rig.check(last["threads"] <= first["threads"] + 3, "no threads pile up")
    rig.check(last["fds"] <= first["fds"] + 5, "no open files pile up", f"{first['kinds']} -> {last['kinds']}")
    rig.check(last["children"] <= first["children"], "no programs pile up")
    # Whisper's and the voice's own memory takes some dozen turns to reach its size
    later = memory[len(memory) // 2:] or [last["rss_mb"]]
    rig.check(last["rss_mb"] <= later[0] + 100, "memory stays, in the second half",
              f"every 5 turns: {', '.join(map(str, memory))} MB")
    rig.check(not any(last[q] for q in ("speech_queue", "audio_queue", "ear_queue", "turn_queue")), "the queues are empty")
    failed = [line for _, line in a.out if "Traceback" in line or "Error" in line]
    rig.note(f"errors printed: {collections.Counter(line.split(':')[0][:70] for line in failed).most_common(8)}")
    u = rig.turn(Reply(SHORT), ask=MORE)
    a.quiet()
    answered(rig, u, "and he still answers")
    a.stop()


TAKE_WAIT_S = 0.05  # so that the mic is about 40 ms behind the speakers, as in the room


def pressure() -> float:
    """Seconds, so far, in which something of the rig's own waited for a processor."""
    try:
        own = Path("/proc/self/cgroup").read_text().strip().split("::")[1]
        return int(Path(f"/sys/fs/cgroup{own}/cpu.pressure").read_text().split("total=")[1].split()[0]) / 1e6
    except (OSError, IndexError, ValueError):
        return 0.0


def wait_for_calm(rig: Rig, at_most: float = 60) -> None:
    """Other programs that take every processor make his voice stumble: times and slips mean nothing then."""
    began = time.monotonic()
    while time.monotonic() - began < at_most:
        a = pressure()
        time.sleep(2)
        if (pressure() - a) / 2 < 0.25:
            break
    if (waited := time.monotonic() - began) > 5:
        rig.note(f"(waited {waited:.0f} s for the computer to have time)")


def run_all(chosen: list[str], minutes: float, out: Path, judges: list[str]) -> int:
    if unknown := [n for n in chosen if n not in SCENARIOS]:
        print(f"[rig] no scenario {', '.join(unknown)}. There are:\n{names()}")
        return 2
    rig = Rig(out)
    rig.minutes = minutes
    picked = [SCENARIOS[n] for n in chosen or SCENARIOS]
    todo = ([(f, "hook") for f in picked if not f.fresh and "hook" in judges]
            + [(f, "whose") for f in picked if not f.fresh and "whose" in judges and (f.also or chosen)]
            + [(f, f.judge) for f in picked if f.fresh])
    try:
        rig.world.start()
        rig.model.start()
        rig.dummy = FakeDummy()
        rig.make_voice()
        shared = None
        for fn, judge in todo:
            if judge != rig.judge:
                rig.end_appy()
            rig.judge, rig.name = judge, fn.__name__ + (" (whose.py)" if judge == "whose" and not fn.fresh else "")
            print(f"\n{rig.name}: {fn.__doc__.splitlines()[0]}", flush=True)
            wait_for_calm(rig)
            t, waits = time.monotonic(), pressure()
            try:
                if fn.fresh:
                    rig.end_appy()
                    shared = None
                    rig.world.leak()  # whose.py's scenarios left his voice in the mic: he'd be held by himself
                elif shared is None or rig.appy.proc.poll() is not None:
                    shared = rig.ready()
                    if judge == "whose":
                        rig.learn()
                else:
                    rig.model.script.clear()
                    rig.appy.do("auto", after=None)
                fn(rig)
                if not fn.fresh:
                    rig.appy.quiet()
            except Failed as e:
                rig.check(False, "got to its end", str(e))
            except Exception:
                rig.check(False, "got to its end", traceback.format_exc())
            finally:
                rig.private = False
                rig.world.whole()  # also when it failed halfway
                if judge == "hook":
                    rig.world.leak()
            took = time.monotonic() - t
            busy = (pressure() - waits) / took
            rig.note(f"({took:.0f} s{f', THE COMPUTER WAS BUSY for {busy:.0%} of it: times and slips are doubtful' if busy > 0.25 else ''})")
        rig.end_appy()
    finally:
        rig.world.close()
    print(f"\n{len(rig.failed)} failed" + "".join(f"\n  {f}" for f in rig.failed) if rig.failed else "\nall passed", flush=True)
    return 1 if rig.failed else 0
