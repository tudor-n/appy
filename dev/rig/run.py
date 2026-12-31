"""Runs the real main.py from start to end, in a sandbox with its own sound, home and network, and
tries on it what no unit test can: talked over, cut off, devices gone, the model failing, killed.

    .venv/bin/python dev/rig/run.py                 # every scenario, about 15 minutes
    .venv/bin/python dev/rig/run.py noise stop      # some of them (--list names them)
    .venv/bin/python dev/rig/run.py soak --minutes 10
    .venv/bin/python dev/rig/run.py --out DIR       # keep the recordings and logs there

It prints a line per check and ends with 1 if any failed. Needs bwrap, PipeWire, WirePlumber and the
models Appy uses (already downloaded); a graphics card if there is one (--cpu does without).

Nothing real is reached. Everything runs in a bubblewrap sandbox with a network namespace of its own
(only "lo"), process and mount namespaces of its own, no /run/user (the real sound server and D-Bus),
no /dev/snd, USB or cameras, an empty home, and the repo read-only without its .env (every name in it
is set here to something harmless; only the names are read). When this process ends, however it ends,
all of it is gone. The real sound settings are read (never changed) before and after, and compared.

    run.py        this: the sandbox, from outside
    inside.py     the first program in it: checks that it's shut in, starts the rest
    world.py      the private PipeWire, the virtual ReSpeaker and speakers, the recorder
    model.py      the fake model server, with scripted replies
    appy.py       starts main.py with a few hooks, which exist only here
    drift.py      not in the sandbox: whose.py with the mic and the speakers an hour on clocks that drift
    audio.py      compares what the speakers played with what the voice had made
    scenarios.py  what is tried
"""
import argparse
import os
import re
import resource
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
DATASET = Path.home() / ".local/share/appy/datasets/over-him"
HOME = "/home/rig"
# What the names in .env are in here; the ones not listed are blank
SETTINGS = {
    "BASE_URL": "http://127.0.0.1:1234/v1", "API_KEY": "rig", "MODEL": "rig-model", "TEMPERATURE": "0.6",
    "VOICE": "am_puck", "SPEED": "1.08", "KOKORO_MODEL": "kokoro-v1.0.onnx", "KOKORO_VOICES": "voices-v1.0.bin",
    "ONNX_PROVIDER": "CUDAExecutionProvider", "PROMPT_FILE": "/run/rig/prompt.txt",
    "WHISPER_MODEL": "turbo", "WHISPER_DEVICE": "cuda", "WHISPER_COMPUTE": "float16",
    "WEATHER_CITY": "Nowhere", "WEATHER_LAT": "0", "WEATHER_LON": "0",
    "APPY_MIC_HEARS_MUSIC": "1",
    # not in .env, or not always
    "APPY_ECHO_CANCEL": "copy", "APPY_OWN_STARTS": "0", "DUMMY_URL": "http://127.0.0.1:8080",
    "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
}
CPU = {"ONNX_PROVIDER": "CPUExecutionProvider", "WHISPER_MODEL": "small.en", "WHISPER_DEVICE": "cpu",
       "WHISPER_COMPUTE": "int8"}


def env_names(path: Path) -> list[str]:
    """The names in .env, and never what they're set to."""
    try:
        with path.open(encoding="utf-8") as f:
            return [m[1] for line in f if (m := re.match(r"\s*(?:export\s+)?([A-Za-z_]\w*)\s*=", line))]
    except OSError:
        return []


def real_sound() -> dict[str, str]:
    """The desktop's own sound settings, to show they're the same afterwards. {} without any."""
    def ask(*args: str) -> str:
        try:
            return subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=5,
                                  env={**os.environ, "LC_ALL": "C"}).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""
    out = {"default output": ask("get-default-sink"), "default mic": ask("get-default-source"),
           "modules": "\n".join(line.split("\t")[0] + " " + (line.split("\t") + [""])[1]
                                for line in ask("list", "short", "modules").splitlines() if line[:1].isdigit())}
    for kind in ("sinks", "sources"):
        out[f"{kind}: names, volumes, mutes"] = "\n".join(
            line.strip() for line in ask("list", kind).splitlines()
            if line.strip().startswith(("Name:", "Mute:", "Volume:")))
    return out if out["default output"] else {}


def sandbox(out: Path, cpu: bool, args: list[str]) -> list[str]:
    settings = {**dict.fromkeys(env_names(ROOT / ".env"), ""), **SETTINGS, **(CPU if cpu else {})}
    hidden = [n for n in (".env",) if (ROOT / n).exists() and not (ROOT / n).is_symlink()]
    venv = Path(os.path.realpath(ROOT / ".venv"))
    models = {os.path.realpath(ROOT / n) for n in ("kokoro-v1.0.onnx", "kokoro-v1.0.int8.onnx", "voices-v1.0.bin")}
    cmd = ["bwrap", "--die-with-parent", "--new-session", "--unshare-user", "--unshare-net", "--unshare-pid",
           "--unshare-ipc", "--unshare-uts", "--hostname", "rig", "--clearenv",
           "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
           "--symlink", "usr/bin", "/bin", "--symlink", "usr/sbin", "/sbin", "--ro-bind", "/etc", "/etc",
           "--ro-bind", "/sys", "/sys", "--tmpfs", "/sys/bus/usb", "--tmpfs", "/sys/class/video4linux",
           "--proc", "/proc", "--tmpfs", "/proc/asound", "--dev", "/dev",
           "--tmpfs", "/tmp", "--tmpfs", "/run", "--tmpfs", "/home", "--dir", HOME, "--perms", "0700",
           "--dir", "/run/rig", "--ro-bind", str(ROOT), str(ROOT), "--ro-bind", str(venv), str(venv)]
    if not cpu:
        for dev in sorted(Path("/dev").glob("nvidia*")):
            if dev.is_char_device():
                cmd += ["--dev-bind", str(dev), str(dev)]
    for model in sorted(models):
        if os.path.exists(model) and not model.startswith(str(ROOT) + "/"):
            cmd += ["--ro-bind", model, model]
    for name in hidden:  # a real file in this checkout: an empty one over it
        cmd += ["--ro-bind", "/dev/null", str(ROOT / name)]
    hub = Path(os.getenv("HF_HOME") or Path.home() / ".cache/huggingface") / "hub"
    if hub.is_dir():
        cmd += ["--ro-bind", str(hub), f"{HOME}/.cache/huggingface/hub"]
    if DATASET.is_dir():  # his real recordings, to play into the virtual mic; never copied out
        cmd += ["--ro-bind", str(DATASET), "/rig/over-him"]
    cmd += ["--bind", str(out), "/rig/out", "--chdir", str(ROOT)]
    env = {"PATH": f"{HOME}/bin:/usr/bin:/bin", "HOME": HOME, "XDG_RUNTIME_DIR": "/run/rig", "LANG": "C.UTF-8",
           "USER": "rig", "TZ": "UTC", "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1", "RIG": "1",
           "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/rig/bus", "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/run/rig/none",
           "PIPEWIRE_RUNTIME_DIR": "/run/rig", "PULSE_SERVER": "unix:/run/rig/pulse/native", **settings}
    for name, value in env.items():
        cmd += ["--setenv", name, value]
    return [*cmd, "--", str(ROOT / ".venv/bin/python"), str(HERE / "inside.py"), *args]


def own_share() -> list[str]:
    """A slice of the processors of its own, so that whatever else runs doesn't make his voice stumble."""
    cmd = ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--slice=appyrig.slice"]
    try:
        if subprocess.run([*cmd, "true"], capture_output=True, timeout=10).returncode == 0:
            return cmd
    except (OSError, subprocess.TimeoutExpired):
        pass
    print("[rig] no slice of its own (systemd-run --user): times are only good on a quiet computer")
    return []


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("scenarios", nargs="*")
    ap.add_argument("--list", action="store_true", help="name the scenarios")
    ap.add_argument("--out", type=Path, help="keep recordings and logs here (never in the repo)")
    ap.add_argument("--minutes", type=float, default=6, help="how long the soak goes on")
    ap.add_argument("--judge", choices=("hook", "whose"), help="who tells the owner's voice from his in the "
                    "scenarios that try both: the rig, or whose.py (default: one after the other)")
    ap.add_argument("--cpu", action="store_true", help="no graphics card")
    args = ap.parse_args()
    if not shutil.which("bwrap"):
        print("[rig] bwrap isn't installed: nothing here runs without the sandbox")
        return 2
    kept = args.out is not None
    out = (args.out or Path(tempfile.mkdtemp(prefix="appy-rig-"))).resolve()
    if out.is_relative_to(ROOT):
        print("[rig] --out can't be in the repo")
        return 2
    out.mkdir(parents=True, exist_ok=True)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))  # a crash is reported, not kept (a core is 700 MB)
    before = real_sound()
    inner = [*args.scenarios, *(["--list"] if args.list else []), "--minutes", str(args.minutes),
             *(["--judge", args.judge] if args.judge else [])]
    code = 130
    try:
        code = subprocess.run([*own_share(), *sandbox(out, args.cpu, inner)], stdin=subprocess.DEVNULL).returncode
    except KeyboardInterrupt:
        pass  # --die-with-parent and the PID namespace take everything in it down
    finally:
        after = real_sound()
        changed = [name for name in before if before[name] != after.get(name)]
        if changed:
            print(f"[rig] THE DESKTOP'S OWN SOUND CHANGED meanwhile: {', '.join(changed)}. Nothing in here can "
                  "reach it, so look at what else was running")
            code = code or 3
        elif before:
            print("[rig] the desktop's own sound: the same as before")
        if not kept:
            shutil.rmtree(out, ignore_errors=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
