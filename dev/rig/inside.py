"""The first program in the sandbox (run.py starts it). Before anything else it makes sure that it is in
one: with any way out it stops."""
import argparse
import os
import signal
import socket
import stat
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent


def ways_out() -> list[str]:
    """What's reachable from here and mustn't be."""
    found = []
    if os.environ.get("RIG") != "1":
        return ["this isn't the rig's sandbox: start dev/rig/run.py"]
    nets = [line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]]
    if nets != ["lo"]:
        found.append(f"the network: {', '.join(nets)}")
    for host, port in (("1.1.1.1", 53), ("192.168.1.1", 80), ("2606:4700:4700::1111", 53)):
        try:
            socket.create_connection((host, port), timeout=1).close()
            found.append(f"a connection to {host}")
        except OSError:
            pass
    for path in ("/run/user", "/dev/snd", "/dev/bus/usb", "/run/dbus", "/tmp/.X11-unix"):
        if os.path.exists(path):
            found.append(path)
    found += [str(p) for p in Path("/dev").glob("video*")]
    found += [str(p) for p in Path("/run").rglob("*") if stat.S_ISSOCK(p.lstat().st_mode)]
    if (ROOT / ".env").exists() and (ROOT / ".env").read_bytes():
        found.append(".env")
    if os.listdir(Path.home()) not in ([], [".cache"]):
        found.append(f"a home with things in it: {Path.home()}")
    if len([p for p in os.listdir("/proc") if p.isdigit()]) > 3:
        found.append("other programs")
    try:
        (ROOT / "rig-was-here").touch()
        found.append("the repo can be written")
    except OSError:
        pass
    return found


def fake_board() -> None:
    """echo.py finds the ReSpeaker's sound card in /proc/asound and raises its hidden volume with amixer."""
    card = Path("/proc/asound/card7")
    card.mkdir(parents=True)
    (card / "stream0").write_text("rig reSpeaker XVF3800 at nowhere : USB Audio\n")
    amixer = Path.home() / "bin/amixer"
    amixer.parent.mkdir()
    amixer.write_text("""#!/bin/sh
[ "$3" = cset ] && echo "$5" > /run/rig/volume
echo "  ; type=INTEGER,access=rw---R--,values=1,min=0,max=60,step=0"
echo "  : values=$(cat /run/rig/volume 2>/dev/null || echo 40)"
""")
    amixer.chmod(0o755)


def main() -> int:
    if found := ways_out():
        print("[rig] NOT SHUT IN, nothing was started. Reachable:\n  " + "\n  ".join(found))
        return 2
    print("[rig] shut in: no network but lo, no real sound, D-Bus, devices, home or .env", flush=True)
    signal.signal(signal.SIGINT, signal.default_int_handler)  # started with "&" it's ignored, and Appy inherits that
    sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT)]
    import scenarios
    ap = argparse.ArgumentParser()
    ap.add_argument("scenarios", nargs="*")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--minutes", type=float, default=6)
    ap.add_argument("--judge", choices=("hook", "whose"))
    args = ap.parse_args()
    if args.list:
        print(scenarios.names())
        return 0
    fake_board()
    Path(os.environ["PROMPT_FILE"]).write_text("You are Appy, a voice assistant on a workbench. Answer briefly.\n")
    began = time.monotonic()
    code = scenarios.run_all(args.scenarios, args.minutes, Path("/rig/out"),
                             [args.judge] if args.judge else ["hook", "whose"])
    print(f"[rig] {time.monotonic() - began:.0f} s", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
