"""Starts the real main.main() with a few hooks around it, for the rig only: nothing here is in Appy.

- his ear can be told "that's Tudor, over you" (Ear.on_over_him), as the detector will: on request, or
  by itself for every line that begins while he talks;
- what his voice made, line by line, is kept to compare with what the speakers played;
- an error can be thrown into a turn, a turn of his own queued, a slow tool stood in for;
- what happens inside is written down with its time, for the scenarios to wait on.

Commands come as JSON datagrams on /run/rig/appy.sock, events go to /run/rig/events.jsonl.
"""
import collections
import faulthandler
import gc
import json
import os
import queue
import signal
import socket
import sys
import threading
import time
from pathlib import Path

RUN = Path("/run/rig")
if os.environ.get("RIG") != "1" or not RUN.is_dir():
    sys.exit("only inside the rig's sandbox (dev/rig/run.py)")
ROOT = Path(__file__).resolve().parent.parent.parent
sys.path[0] = str(ROOT)

faulthandler.register(signal.SIGUSR1)  # where every thread is, when he doesn't end
_events = (RUN / "events.jsonl").open("a", buffering=1)
_lock = threading.Lock()


def tell(event: str, **more) -> None:
    with _lock:
        _events.write(json.dumps({"at": time.monotonic(), "event": event, **more}) + "\n")


import main as appy  # noqa: E402  (loads everything, as `python main.py` does)
import agent  # noqa: E402
import echo  # noqa: E402
import hearing  # noqa: E402
import numpy  # noqa: E402
import tools  # noqa: E402
import voice  # noqa: E402

box: dict = {"ear": None, "speaker": None, "queue": None, "say": None, "auto": None, "fail": 0,
             "tool": (0.0, None), "made": 0, "agent": None, "voiced": {}}
if settle := os.environ.get("RIG_SETTLE_S"):
    echo.SETTLE_S = float(settle)


def around(owner, name: str, before=None, after=None) -> None:
    """`before(self, *args)` and `after(self, result, *args)` around a method."""
    real = getattr(owner, name)

    def call(self, *args, **kwargs):
        if before:
            before(self, *args)
        result = real(self, *args, **kwargs)
        if after:
            after(self, result, *args)
        return result
    setattr(owner, name, call)


# ---------- the ear ----------
def ear_made(self, _result, *args):
    box["ear"] = self
    began = self.on_speech_start

    def on_speech_start():
        began()
        utterance, open_ = self.utterance, self.left_open
        tell("speech", utterance=utterance, over=open_)
        if box["auto"] is not None and open_:
            if box["auto"] == 0:
                over(utterance)
            else:
                timer = threading.Timer(box["auto"], over, (utterance,))
                timer.daemon = True
                timer.start()
    self.on_speech_start = on_speech_start


def over(utterance: int) -> None:
    ear = box["ear"]
    tell("over", utterance=utterance, wired=ear.on_over_him is not None)
    if ear.on_over_him:
        ear.on_over_him(utterance)


around(hearing.Ear, "__init__", after=ear_made)
around(hearing.Ear, "_nothing", before=lambda self, u: tell("nothing", utterance=u))
around(hearing.Ear, "pause", after=lambda self, _r: tell("ear_paused", open=self.left_open))
around(hearing.Ear, "resume", after=lambda self, *_: tell("ear_resumed"))


# ---------- the voice ----------
class Kept:
    """A Kokoro that keeps what it made."""

    def __init__(self, real):
        self.real, self.sess = real, real.sess

    def create(self, text, **kwargs):
        if text in box["voiced"]:  # a recording in place of his voice
            samples, rate = numpy.fromfile(box["voiced"][text], "float32"), 24000
        else:
            samples, rate = self.real.create(text, **kwargs)
        with _lock:
            box["made"] += 1
            n = box["made"]
        samples.astype("float32").tofile(RUN / f"voice-{n}.f32")
        tell("made", n=n, text=text)
        return samples, rate


load = voice.Speaker._load
voice.Speaker._load = staticmethod(lambda: Kept(load()))
make_speaker = voice.Speaker.__init__


def speaker_init(self, on_audio=None, on_text=None, on_part=None, **more):
    box["speaker"] = self

    def audio(state):
        tell("audio", state=state)
        on_audio(state)

    def text(line):
        tell("line", text=line)
        on_text(line)

    def part(line):
        tell("part", text=line)
        on_part(line)
    make_speaker(self, on_audio=audio, on_text=text, on_part=part, **more)


voice.Speaker.__init__ = speaker_init
for name in ("hold", "carry_on", "cut"):
    around(voice.Speaker, name, before=lambda self, name=name: tell(name))


# ---------- the turns ----------
def turn_begins(self, text, *args):
    box["agent"] = self
    tell("turn", text=text)
    if box["fail"] == 1:
        box["fail"] = 0
        raise RuntimeError("the rig threw this")


around(agent.Agent, "run_turn", before=turn_begins, after=lambda self, *_: tell("turn_written"))
who_for = appy.who_for


def judged(line, *args):
    verdict = who_for(line, *args)
    tell("verdict", verdict=verdict)
    return verdict


appy.who_for = judged
build = appy.presence_pkg.build


def presence_build(queue_self_started, *args, **kwargs):
    box["say"] = queue_self_started
    box["queue"] = next(c.cell_contents for c in queue_self_started.__closure__
                        if isinstance(c.cell_contents, queue.Queue))
    return build(queue_self_started, *args, **kwargs)


appy.presence_pkg.build = presence_build


def slow_tool(day=0):
    seconds, error = box["tool"]
    tell("tool")
    time.sleep(seconds)
    tell("tool_done")
    if error:
        raise RuntimeError(error)
    return json.dumps({"city": "Nowhere", "day": 0, "current": {
        "temp_c": 11.0, "feels_like_c": 10.0, "condition": "clear", "wind_kmh": 5.0, "is_day": True, "code": 0}})


tools.TOOL_MAP["get_weather"] = slow_tool


# ---------- how he's doing ----------
def stats() -> dict:
    fds = collections.Counter()
    for fd in Path("/proc/self/fd").iterdir():
        try:
            fds[os.readlink(fd).split(":")[0].split("/")[1 if os.readlink(fd).startswith("/") else 0]] += 1
        except OSError:
            pass
    status = Path("/proc/self/status").read_text()
    children = [p for t in Path("/proc/self/task").iterdir() for p in (t / "children").read_text().split()]
    names = collections.Counter(t.name.split("-")[0] if t.name.startswith(("Thread-", "Timer")) and "(" not in t.name
                                else t.name.split("(")[-1].rstrip(")") for t in threading.enumerate())
    speaker, ear = box["speaker"], box["ear"]
    gc.collect()
    return {"threads": threading.active_count(), "names": dict(names), "fds": sum(fds.values()), "kinds": dict(fds),
            "children": len(children), "rss_mb": int(status.split("VmRSS:")[1].split()[0]) // 1024,
            "speech_queue": speaker.speech_queue.qsize(), "audio_queue": speaker.audio_queue.qsize(),
            "ear_queue": ear.queue.qsize(), "turn_queue": box["queue"].qsize(), "starts": len(ear._starts),
            "messages": len(box["agent"].messages) if box["agent"] else 0, "objects": len(gc.get_objects())}


def listen() -> None:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    path = RUN / "appy.sock"
    path.unlink(missing_ok=True)
    sock.bind(str(path))
    while True:
        order = json.loads(sock.recv(65536))
        what = order.pop("do")
        try:
            if what == "over":  # the utterance that's being said, or the next one if none is
                over(box["ear"].utterance)
            elif what == "over_unheard":  # an utterance the ear never settles
                over(10 ** 6 + order.get("n", 0))
            elif what == "nothing":
                box["ear"].on_nothing(10 ** 6 + order["n"])
            elif what == "auto":
                box["auto"] = order["after"]
            elif what == "fail":
                box["fail"] = 1
            elif what == "tool":
                box["tool"] = (order["seconds"], order.get("error"))
            elif what == "self":
                box["say"](order["source"], order["text"])
            elif what == "voiced":
                box["voiced"][voice.speakable(order["text"])] = order["path"]
            elif what == "judge":  # whose.py, as it is now
                whose = getattr(box["ear"], "whose", None)
                tell("judge", there=whose is not None, learned=bool(whose and whose.learned),
                     lag_ms=whose.lag_ms if whose else None, aligned=bool(whose and whose.aligned))
            elif what == "stats":
                tell("stats", **stats())
            elif what == "active":
                ear = box["ear"]
                tell("active", active=bool(ear and ear.open_while()), mic=bool(ear and ear.on_respeaker()))
        except Exception as exc:
            tell("hook_failed", what=what, error=f"{type(exc).__name__}: {exc}")


threading.Thread(target=listen, name="rig", daemon=True).start()
if __name__ == "__main__":
    appy.main()
