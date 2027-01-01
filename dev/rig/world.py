"""The sound the rig runs on: a PipeWire of its own with a virtual ReSpeaker (mic and output) and
virtual speakers, and one recording of both what the speakers play and what the mic hears."""
import fcntl
import os
import subprocess
import threading
import time
import wave
from pathlib import Path

import numpy as np

RUN = Path(os.environ.get("XDG_RUNTIME_DIR", "/run/rig"))
RATE = 48000  # the recording's
MIC_RATE = 16000
SPEAKERS = "alsa_output.pci-rig.analog-stereo"
# names mic.py and echo.py take for the ReSpeaker
BOARD = "alsa_output.usb-rig_reSpeaker_XVF3800-00.analog-stereo"
MIC = "alsa_input.usb-rig_reSpeaker_XVF3800-00.analog-stereo"
OTHER = "alsa_output.pci-rig.hdmi-stereo"  # where the sound goes without the speakers
LAPTOP_MIC = "alsa_input.pci-rig.analog-stereo"  # what's left without the ReSpeaker: it hears nothing
ROOM = "rig_room"  # what is played into this is what the mic hears
REC = "rig-recorder"

BUS = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>session</type><listen>unix:path={path}</listen><auth>EXTERNAL</auth>
<apparmor mode="disabled"/><policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/>
</policy></busconfig>"""  # no service folders: nothing can be started through it


def run(*cmd: str, check: bool = True) -> str:
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    if check and done.returncode:
        raise RuntimeError(f"{' '.join(cmd[:4])}: {done.stderr.strip()}")
    return done.stdout


def wait_for(what, seconds: float, why: str):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if found := what():
            return found
        time.sleep(0.02)
    raise RuntimeError(f"not within {seconds:.0f} s: {why}")


class World:
    def __init__(self, out: Path):
        self.out = out
        self._procs: list[subprocess.Popen] = []
        self.modules: dict[str, str] = {}  # device -> its module
        self.tape: Tape | None = None

    def start(self) -> None:
        bus = RUN / "bus.conf"
        bus.write_text(BUS.format(path=RUN / "bus"))
        self._spawn("dbus", "dbus-daemon", f"--config-file={bus}", "--nofork")
        wait_for((RUN / "bus").exists, 5, "the private D-Bus")
        self._spawn("pipewire", "pipewire")
        wait_for((RUN / "pipewire-0").exists, 5, "the private PipeWire")
        self._spawn("wireplumber", "wireplumber", "-p", "policy")  # that profile looks for no hardware
        self._spawn("pipewire-pulse", "pipewire-pulse")
        wait_for(lambda: "PipeWire" in run("pactl", "info", check=False), 10, "the private pactl")
        found = [name for name in self.sinks() if name != "auto_null"]
        if found:
            raise RuntimeError(f"the private PipeWire has real outputs: {found}")
        self._load("room", f"sink_name={ROOM}", f"rate={MIC_RATE}", "sink_properties=priority.session=1")
        self._load("other", f"sink_name={OTHER}", "rate=48000", "sink_properties=priority.session=500")
        self._load("laptop mic", "media.class=Audio/Source/Virtual", f"sink_name={LAPTOP_MIC}", "rate=48000",
                   "sink_properties=priority.session=1500")
        self.plug("speakers")
        self.plug("respeaker")
        run("pactl", "set-default-sink", SPEAKERS)
        run("pactl", "set-default-source", MIC)
        self.tape = Tape(self)

    def _spawn(self, name: str, *cmd: str) -> subprocess.Popen:
        proc = subprocess.Popen(cmd, stdout=(self.out / f"{name}.log").open("a"), stderr=subprocess.STDOUT)
        self._procs.append(proc)
        return proc

    def close(self) -> None:
        if self.tape:
            self.tape.close()
        for proc in reversed(self._procs):
            proc.terminate()

    # ---------- devices ----------
    def _load(self, device: str, *args: str) -> None:
        self.modules[device] = run("pactl", "load-module", "module-null-sink", *args, "channels=2").strip()

    def plug(self, what: str) -> None:
        """`speakers`, or `respeaker`: its mic and its output."""
        if what == "speakers":
            self._load("speakers", f"sink_name={SPEAKERS}", "rate=48000", "sink_properties=priority.session=1000")
        else:
            self._load("board", f"sink_name={BOARD}", f"rate={MIC_RATE}", "sink_properties=priority.session=900")
            self._load("mic", "media.class=Audio/Source/Virtual", f"sink_name={MIC}", f"rate={MIC_RATE}",
                       "sink_properties=priority.session=2000")
            for side in ("FL", "FR"):
                self.link(f"{ROOM}:monitor_{side}", f"{MIC}:input_{side}")
        if self.tape:
            self.tape.connect()

    def unplug(self, what: str) -> None:
        for device in ("speakers",) if what == "speakers" else ("mic", "board"):
            run("pactl", "unload-module", self.modules.pop(device))

    def whole(self) -> None:
        """Everything plugged in."""
        for what, device in (("speakers", "speakers"), ("respeaker", "mic")):
            if device not in self.modules:
                self.plug(what)

    def leak(self, *db: float) -> None:
        """What the speakers play into the mic as well, so much quieter on the left and on the right;
        nothing given: no more."""
        if old := self.modules.pop("leak", None):
            run("pactl", "unload-module", old)
        if db:
            self.modules["leak"] = run("pactl", "load-module", "module-loopback", f"source={SPEAKERS}.monitor",
                                       f"sink={ROOM}", "latency_msec=40", "sink_input_properties=node.name=rig-leak").strip()

            def quieter():
                inputs = run("pactl", "list", "sink-inputs").split("Sink Input #")
                if mine := next((i.split()[0] for i in inputs if "rig-leak" in i), None):
                    run("pactl", "set-sink-input-volume", mine, *(f"{d}dB" for d in db))
                return mine
            wait_for(quieter, 5, "the leak")

    @staticmethod
    def link(a: str, b: str) -> None:
        """A port to another, once both are there."""
        def there():
            done = subprocess.run(["pw-link", a, b], capture_output=True, text=True, timeout=5)
            return done.returncode == 0 or "exists" in done.stderr
        wait_for(there, 5, f"{a} -> {b}")

    @staticmethod
    def sinks() -> dict[str, str]:
        return {f[1]: f[0] for line in run("pactl", "list", "short", "sinks").splitlines() if len(f := line.split("\t")) > 1}

    @staticmethod
    def modules_of_appy() -> list[str]:
        """What echo.py has loaded, as it says itself (its output and the two loopbacks)."""
        return [line for line in run("pactl", "list", "short", "modules").splitlines()
                if "appy_speakers" in line or "appy-echo" in line]

    @staticmethod
    def appys_output() -> list[str]:
        """The number of his output: a new one each time it's made (a module's is used again)."""
        return [line.split()[0] for line in run("pactl", "list", "short", "sinks").splitlines()
                if "appy_speakers" in line]

    # ---------- the mic ----------
    def say(self, audio: np.ndarray, wait: bool = False) -> subprocess.Popen:
        """Play `audio` (16 kHz, mono or two channels) into the mic."""
        audio = audio if audio.ndim == 2 else np.stack([audio, audio], 1)
        path = f"/tmp/say-{time.monotonic_ns()}.wav"
        with wave.open(path, "wb") as w:
            w.setnchannels(2), w.setsampwidth(2), w.setframerate(MIC_RATE)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
        proc = subprocess.Popen(["pw-cat", "-p", "--target", ROOM, path], stderr=subprocess.DEVNULL)

        def tidy():
            proc.wait()
            os.unlink(path)
        threading.Thread(target=tidy, daemon=True).start()
        if wait:
            proc.wait()
        return proc


class Tape:
    """One recording from start to end, two channels in step: the speakers and the mic's right one."""

    def __init__(self, world: World):
        self.world = world
        self._proc = subprocess.Popen(
            ["pw-cat", "-r", "--raw", "--format", "s16", "--rate", str(RATE), "--channels", "2", "-P",
             f"{{ node.name={REC} node.autoconnect=false node.always-process=true node.want-driver=true }}", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        fcntl.fcntl(self._proc.stdout, fcntl.F_SETPIPE_SZ, 1 << 20)
        self._lock = threading.Lock()
        self._chunks: list[np.ndarray] = []
        self._ends: list[tuple[int, float]] = []  # samples so far, and when they were in
        self._count = 0
        self.connect()
        threading.Thread(target=self._pull, daemon=True).start()
        wait_for(lambda: self._count > RATE // 10, 5, "the recording")

    def connect(self) -> None:
        """Its two wires, again after a device was replugged."""
        have = self.world.modules
        if "speakers" in have:
            World.link(f"{SPEAKERS}:monitor_FL", f"{REC}:input_FL")
        if "mic" in have:
            World.link(f"{MIC}:capture_FR", f"{REC}:input_FR")

    def _pull(self) -> None:
        while raw := self._proc.stdout.read1(1 << 16):
            now, piece = time.monotonic(), np.frombuffer(raw[:len(raw) // 4 * 4], "<i2").reshape(-1, 2)
            with self._lock:
                self._chunks.append(piece)
                self._count += len(piece)
                self._ends.append((self._count, now))

    def between(self, t0: float, t1: float) -> tuple[np.ndarray, np.ndarray, float]:
        """(speakers, mic, when the first sample was) from `t0` to `t1` on time.monotonic. The times are
        good to about 20 ms; the two channels are in step with each other to the sample."""
        with self._lock:
            ends, chunks = list(self._ends), list(self._chunks)
        # a chunk can only come late, so the earliest ones say when the samples were; over a few
        # seconds around, as the two clocks drift
        near = [now - n / RATE for n, now in ends if t0 - 5 <= now <= t1 + 5]
        if not near:
            raise RuntimeError("nothing was recorded then")
        zero = min(near)
        a, b = max(0, int((t0 - zero) * RATE)), max(0, int((t1 - zero) * RATE))
        got, at = [], 0
        for piece in chunks:
            if at + len(piece) > a and at < b:
                got.append(piece[max(0, a - at):b - at])
            at += len(piece)
        both = np.concatenate(got).astype(np.float32) / 32768 if got else np.zeros((0, 2), np.float32)
        return both[:, 0], both[:, 1], zero + a / RATE

    def forget(self, before: float) -> None:
        """Drop what's older, for a long run: silence of the same length takes its place."""
        with self._lock:
            for i, (_, now) in enumerate(self._ends):
                if now >= before:
                    break
                if len(self._chunks[i]) and self._chunks[i].base is not _SILENT:
                    self._chunks[i] = np.broadcast_to(_SILENT, (len(self._chunks[i]), 2))

    def close(self) -> None:
        self._proc.terminate()


_SILENT = np.zeros((1, 2), "<i2")
