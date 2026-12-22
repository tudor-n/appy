"""The machines on the Lab Hub's Lab screen (lab_hub.py's `workstation`, `nas` and `mac` cards).

Each host is polled on its own background thread (`HostPoller`), so a host that's slow or gone
never holds up the hub's other sources or a snapshot: the hub's source only reads what the
poller last got. Read-only: nothing here changes anything on any machine.

- The workstation (the machine Appy runs on): read locally, no ssh: /proc (uptime, the CPU from
  /proc/stat between two reads, the memory), statvfs("/") and nvidia-smi (the GPU, a short
  timeout; never while the dGPU is runtime-suspended, which nvidia-smi would wake).
- The NAS (the workbench's database box, its Samba share The-Vault): PCP's pmproxy answers over
  Tailscale without ssh, GET NAS_URL/pmapi/fetch: the share's size and use, uptime, load, the
  CPU (its idle counters between two polls) and the memory.
- The Mac mini: LM Studio's REST (GET <BASE_URL's host>/api/v0/models, the same server Appy's
  model calls go to) says which model is loaded; one ssh call (BatchMode, a short timeout) reads
  what only the Mac knows: `lms ps --json` (is it generating), the GPU (ioreg's
  IOAccelerator PerformanceStatistics), the memory (hw.memsize, memory_pressure), its uptime
  (kern.boottime), its disk (df) and its CPU (top).

Config: NAS_URL (pmproxy, default http://workbench-database:44322, Tailscale's MagicDNS name;
empty turns the NAS card off), NAS_SHARE (the share's mount, default /mnt/vault), MAC_SSH (the
ssh host, default macmini; empty: LM Studio's REST only; a value starting with "-" is refused),
LMSTUDIO_URL (LM Studio's root; empty: no REST call; unset: BASE_URL's host when BASE_URL ends
in /v1, as LM Studio's OpenAI-style API does, else no REST call). APPY_LAB_HOSTS=0 turns all
three off."""
from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit, urlunsplit
from urllib.request import urlopen

NAS_URL = "http://workbench-database:44322"
NAS_SHARE = "/mnt/vault"
MAC_SSH = "macmini"
BASE_URL = "http://127.0.0.1:1234/v1"  # main.py's default for the model
NAS_EVERY_S = 60.0       # disk use and uptime barely move
MAC_EVERY_S = 30.0       # the model's state and the GPU move more
WORKSTATION_EVERY_S = 15.0  # local and cheap: /proc, statvfs and one nvidia-smi call
NVIDIA_SMI_TIMEOUT_S = 5.0
PCI_DEVICES = "/sys/bus/pci/devices"
MIB = 1024 * 1024
MISSES = 2               # failed polls in a row before a host is "down" (one blip doesn't flap)
RETRY_S = 10.0           # after a first miss the next poll comes sooner, so "down" isn't a minute
                         # late; once it's down, back to the host's own period (no hammering)
HTTP_TIMEOUT_S = 4.0
SSH_TIMEOUT_S = 15.0     # the whole ssh call, connect included (the script itself takes ~4.3 s)
NAS_METRICS = ("filesys.capacity,filesys.used,filesys.mountdir,kernel.all.uptime,kernel.all.load,"
               "kernel.all.cpu.idle,kernel.all.cpu.wait.total,hinv.ncpu,mem.physmem,mem.util.available")
LLM_TYPES = ("llm", "vlm")

# One ssh call to the Mac. zsh or bash: `lms ps --json` (LM Studio's own CLI: which model is
# loaded and whether it's generating), five GPU readings half a second apart (one reading is
# noise: ioreg's "Device Utilization %" jumps to 99 for a moment while the Mac is idle), the
# memory size and macOS's own free percentage, when it booted and its clock (uptime, on the
# Mac's own clock), the data volume's df line (the APFS container's size and what's free on it)
# and the CPU (top's second sample: the first counts from boot; one second apart). Each part
# after its @ line; a part that fails is just empty. Everything here only reads. memory_pressure
# in particular must keep its -Q (query: print the state and exit): its other modes apply or
# simulate memory pressure.
MAC_SCRIPT = (
    'echo @lms; "$HOME/.lmstudio/bin/lms" ps --json 2>/dev/null; echo; '
    'echo @gpu; for i in 1 2 3 4 5; do ioreg -r -d 1 -c IOAccelerator 2>/dev/null'
    ' | grep \'"PerformanceStatistics"\'; sleep 0.5; done; '
    'echo @mem; sysctl -n hw.memsize 2>/dev/null; memory_pressure -Q 2>/dev/null | grep -i "free percentage"; '
    'echo @up; sysctl -n kern.boottime 2>/dev/null; date +%s; '
    'echo @disk; df -Pk /System/Volumes/Data 2>/dev/null || df -Pk / 2>/dev/null; '
    'echo @cpu; top -l 2 -n 0 -s 1 2>/dev/null | grep "CPU usage" | tail -n 1'
)


def http_json(url: str, timeout: float = HTTP_TIMEOUT_S):
    with urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def ssh_run(host: str, script: str, timeout: float = SSH_TIMEOUT_S) -> str:
    """The script's output on `host`. Never asks for anything (BatchMode, no stdin); a host that
    doesn't answer fails in ConnectTimeout, and the whole call is killed after `timeout`. A host
    whose key isn't known, or has changed, is refused. A key that only runs the stats script (the
    lite Appy's: `restrict,command="..."`) ignores `script`: the Mac runs the one it was given."""
    out = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5",
         "-o", "ServerAliveCountMax=1", "-o", "LogLevel=ERROR", "--", host, script],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    if out.returncode != 0:
        raise ConnectionError(f"ssh {host}: exit {out.returncode}: {out.stderr.strip()[:200]}")
    return out.stdout


# -- the NAS -------------------------------------------------------------------------------------
def _metric(data: dict, name: str) -> dict:
    """pmproxy's instances of one metric: {instance: value}."""
    for v in data.get("values") or ():
        if v.get("name") == name:
            return {i.get("instance"): i.get("value") for i in v.get("instances") or ()}
    return {}


def _nas_cpu(data: dict) -> tuple[float, float, int] | None:
    """(uptime s, idle + iowait ms summed over the CPUs, CPUs) from one answer, or None."""
    one = lambda name: _metric(data, name).get(None)
    up, idle, wait, ncpu = (one("kernel.all.uptime"), one("kernel.all.cpu.idle"),
                            one("kernel.all.cpu.wait.total"), one("hinv.ncpu"))
    if not all(isinstance(v, (int, float)) for v in (up, idle, ncpu)) or ncpu < 1:
        return None
    return float(up), float(idle) + (float(wait) if isinstance(wait, (int, float)) else 0.0), int(ncpu)


def nas_cpu_percent(before: dict | None, data: dict) -> int | None:
    """How busy the NAS's CPUs were between two answers (0..100): the idle (and iowait) time
    pmproxy counts, in ms summed over the CPUs, against the uptime that went by. None without an
    earlier answer, or across a reboot."""
    a, b = (_nas_cpu(before) if isinstance(before, dict) else None), _nas_cpu(data)
    if a is None or b is None or b[0] <= a[0] or b[1] < a[1]:
        return None
    idle = (b[1] - a[1]) / ((b[0] - a[0]) * 1000.0 * b[2])
    return max(0, min(100, round(100 * (1 - idle))))


def nas_card(data: dict, share: str = NAS_SHARE, before: dict | None = None) -> dict:
    """From pmproxy's /pmapi/fetch of NAS_METRICS: `share` {mount, used, total} (bytes; null when
    that mount isn't there), `uptime_s`, `load` (the 1-minute load average), `cpu` {percent}
    (between `before`, the previous answer, and this one; null without it) and `memory`
    {used, total} (bytes: the RAM, used being what isn't available)."""
    if not isinstance(data, dict) or "values" not in data:
        raise ValueError("not a pmproxy answer")
    mounts = _metric(data, "filesys.mountdir")
    total, used = _metric(data, "filesys.capacity"), _metric(data, "filesys.used")
    inst = next((i for i, m in mounts.items() if m == share), None)
    card = {"share": None, "uptime_s": None, "load": None, "cpu": None, "memory": None}
    if inst is not None and isinstance(total.get(inst), (int, float)) and isinstance(used.get(inst), (int, float)):
        card["share"] = {"mount": share, "used": int(used[inst]) * 1024, "total": int(total[inst]) * 1024}
    uptime = _metric(data, "kernel.all.uptime").get(None)
    if isinstance(uptime, (int, float)):
        card["uptime_s"] = int(uptime)
    load = _metric(data, "kernel.all.load").get(1)
    if isinstance(load, (int, float)):
        card["load"] = round(float(load), 2)
    percent = nas_cpu_percent(before, data)
    if percent is not None:
        card["cpu"] = {"percent": percent}
    mem_total = _metric(data, "mem.physmem").get(None)
    available = _metric(data, "mem.util.available").get(None)
    if isinstance(mem_total, (int, float)) and isinstance(available, (int, float)) and mem_total > 0:
        card["memory"] = {"used": max(0, int(mem_total) - int(available)) * 1024,
                          "total": int(mem_total) * 1024}
    return card


def nas_reader(url: str, share: str = NAS_SHARE, fetch: Callable | None = None) -> Callable[[], dict]:
    """Each read asks pmproxy once; the CPU is the difference from the read before it."""
    url = url.rstrip("/") + "/pmapi/fetch?names=" + NAS_METRICS
    last: list = [None]

    def read() -> dict:
        data = (fetch or http_json)(url)
        card = nas_card(data, share, last[0])
        last[0] = data
        return card
    return read


# -- the Mac mini --------------------------------------------------------------------------------
def lmstudio_url(env) -> str | None:
    """Where LM Studio's REST is: LMSTUDIO_URL when it's set (empty: nowhere), else BASE_URL's
    host when BASE_URL looks like LM Studio's OpenAI-style API (an http(s) URL whose path is /v1),
    else None (another kind of server: its /api/v0/models would mean nothing)."""
    explicit = env.get("LMSTUDIO_URL")
    if explicit is not None:
        return explicit.strip().rstrip("/") or None
    u = urlsplit((env.get("BASE_URL") or "").strip() or BASE_URL)
    if u.scheme not in ("http", "https") or not u.netloc or u.path.rstrip("/") != "/v1":
        return None
    return urlunsplit((u.scheme, u.netloc, "", "", ""))


def _sections(out: str) -> dict[str, list[str]]:
    parts: dict[str, list[str]] = {}
    current = None
    for line in out.splitlines():
        if line.startswith("@") and line[1:].isalpha():
            current = parts.setdefault(line[1:], [])
        elif current is not None and line.strip():
            current.append(line.strip())
    return parts


def mac_stats(out: str) -> dict:
    """The ssh script's output -> {lms: [...] | None, gpu: {...} | None, memory: {...} | None}.
    `gpu.percent` is the median of the readings (a single one jumps to 99 now and then while
    idle); `gpu.memory` the bytes the GPU has in use (the model's weights, mostly)."""
    parts = _sections(out)
    lms = None
    try:
        got = json.loads(" ".join(parts.get("lms") or []) or "null")
        lms = got if isinstance(got, list) else None
    except ValueError:
        pass
    busy, in_use = [], None
    for line in parts.get("gpu") or ():
        m = re.search(r'"Device Utilization %"=(\d+)', line)
        if m:
            busy.append(int(m.group(1)))
        m = re.search(r'"In use system memory"=(\d+)', line)
        if m:
            in_use = int(m.group(1))
    gpu = {"percent": round(statistics.median(busy)), "memory": in_use} if busy else None
    memory = None
    mem = parts.get("mem") or []
    total = int(mem[0]) if mem and mem[0].isdigit() else None
    free = next((re.search(r"(\d+)\s*%", line) for line in mem[1:] if "%" in line), None)
    if total and free:
        memory = {"used": round(total * (100 - int(free.group(1))) / 100), "total": total}
    return {"lms": lms, "gpu": gpu, "memory": memory, "uptime_s": _mac_uptime(parts.get("up") or []),
            "disk": _mac_disk(parts.get("disk") or []), "cpu": _mac_cpu(parts.get("cpu") or [])}


def _mac_uptime(lines: list[str]) -> int | None:
    """kern.boottime ("{ sec = 1734567890, usec = 0 } Mon Dec ...") and `date +%s`, both the Mac's."""
    boot = next((re.search(r"\bsec\s*=\s*(\d+)", line) for line in lines if "sec" in line), None)
    now = next((int(line) for line in lines if line.isdigit()), None)
    if not boot or now is None or now < int(boot.group(1)):
        return None
    return now - int(boot.group(1))


def _mac_disk(lines: list[str]) -> dict | None:
    """`df -Pk`'s line for the data volume -> {mount: "/", used, total} (bytes). On APFS the
    volumes share one container: `total` is the container, `used` all that isn't available on it
    (every volume's use, not only the data volume's), which is how full the Mac's disk is."""
    for line in lines:
        cols = line.split()
        if len(cols) >= 6 and cols[1].isdigit() and cols[3].isdigit():
            total, avail = int(cols[1]) * 1024, int(cols[3]) * 1024
            if total > 0:
                return {"mount": "/", "used": max(0, total - avail), "total": total}
    return None


def _mac_cpu(lines: list[str]) -> dict | None:
    """top's "CPU usage: 5.12% user, 3.40% sys, 91.48% idle" -> {percent} (what isn't idle)."""
    for line in lines:
        m = re.search(r"([\d.]+)%\s*idle", line)
        if m:
            return {"percent": max(0, min(100, round(100 - float(m.group(1)))))}
    return None


def _loaded_model(models: list | None, lms: list | None) -> dict | None:
    """The loaded language model: `lms ps` when the ssh call worked (it says whether it's
    generating), else LM Studio's REST (loaded or not, nothing more)."""
    for m in lms or ():
        if isinstance(m, dict) and m.get("type", "llm") in LLM_TYPES:
            state = str(m.get("status") or "loaded").lower()
            return {"id": m.get("identifier") or m.get("modelKey") or "", "key": m.get("modelKey"),
                    "name": m.get("displayName") or m.get("identifier") or m.get("modelKey") or "",
                    "state": state, "queued": m.get("queued") if isinstance(m.get("queued"), int) else None,
                    "context": m.get("contextLength")}
    for m in models or ():
        if isinstance(m, dict) and m.get("state") == "loaded" and m.get("type") in LLM_TYPES:
            return {"id": m.get("id") or "", "key": None, "name": m.get("id") or "", "state": "loaded",
                    "queued": None, "context": m.get("loaded_context_length")}
    return None


def mac_card(models: list | None, stats: dict | None) -> dict:
    """`lmstudio` (LM Studio answered: its REST, or `lms ps` over ssh), `model` (null: nothing
    loaded, or nobody to ask), `gpu` {percent, memory}, `memory` {used, total} (bytes),
    `uptime_s`, `disk` {mount, used, total} (bytes) and `cpu` {percent}: all but the first two
    from the ssh call, each null without it (or when its part failed)."""
    stats = stats or {}
    lmstudio = models is not None or stats.get("lms") is not None
    return {"lmstudio": lmstudio, "model": _loaded_model(models, stats.get("lms")),
            "gpu": stats.get("gpu"), "memory": stats.get("memory"), "uptime_s": stats.get("uptime_s"),
            "disk": stats.get("disk"), "cpu": stats.get("cpu")}


def mac_reader(lmstudio: str | None, ssh_host: str | None, fetch: Callable | None = None,
               run: Callable | None = None) -> Callable[[], dict]:
    """Both parts each time (each only when it's configured); the Mac is up when either answers."""
    def read() -> dict:
        get, ssh = fetch or http_json, run or ssh_run
        models = stats = None
        errors = []
        if lmstudio:
            try:
                got = get(lmstudio.rstrip("/") + "/api/v0/models")
                models = got.get("data") if isinstance(got, dict) and isinstance(got.get("data"), list) else []
            except Exception as exc:
                errors.append(f"LM Studio: {type(exc).__name__}: {exc}")
        if ssh_host:
            try:
                stats = mac_stats(ssh(ssh_host, MAC_SCRIPT))
            except Exception as exc:
                errors.append(f"ssh: {type(exc).__name__}: {exc}")
        if models is None and stats is None:
            raise ConnectionError("; ".join(errors) or "nothing to ask")
        return mac_card(models, stats)
    return read


# -- the workstation (Appy's own machine) --------------------------------------------------------
def proc_cpu(stat: str) -> tuple[int, int] | None:
    """/proc/stat's "cpu" line -> (idle + iowait, all of it), in ticks since boot."""
    for line in stat.splitlines():
        cols = line.split()
        if cols and cols[0] == "cpu" and len(cols) >= 5:
            ticks = [int(c) for c in cols[1:9]]  # user nice system idle iowait irq softirq steal
            return ticks[3] + ticks[4], sum(ticks)
    return None


def cpu_percent(before: tuple[int, int] | None, now: tuple[int, int] | None) -> int | None:
    """How busy the CPUs were between two proc_cpu readings (0..100); None without both."""
    if before is None or now is None or now[1] <= before[1]:
        return None
    idle = (now[0] - before[0]) / (now[1] - before[1])
    return max(0, min(100, round(100 * (1 - idle))))


def proc_memory(meminfo: str) -> dict | None:
    """/proc/meminfo -> {used, total} (bytes; used is what isn't MemAvailable)."""
    kb = {}
    for line in meminfo.splitlines():
        name, _, rest = line.partition(":")
        if name in ("MemTotal", "MemAvailable") and rest.split():
            kb[name] = int(rest.split()[0])
    if not kb.get("MemTotal") or "MemAvailable" not in kb:
        return None
    return {"used": max(0, kb["MemTotal"] - kb["MemAvailable"]) * 1024, "total": kb["MemTotal"] * 1024}


def disk_usage(mount: str = "/", statvfs: Callable | None = None) -> dict:
    """{mount, used, total} (bytes; used is all that isn't available, root's reserve included)."""
    st = (statvfs or os.statvfs)(mount)
    total = st.f_blocks * st.f_frsize
    return {"mount": mount, "used": max(0, total - st.f_bavail * st.f_frsize), "total": total}


def nvidia_asleep(devices: str = PCI_DEVICES) -> bool:
    """True when every NVIDIA display device is runtime-suspended (a laptop's dGPU with nothing on
    it). nvidia-smi would wake it up, and asking every few seconds would keep it from sleeping.
    Untested on a really suspended GPU (the workstation's was active when this was written), and
    a guard only: if RTD3's idle delay is longer than WORKSTATION_EVERY_S, an nvidia-smi call
    while the GPU is merely idle (not yet suspended) may still keep it awake."""
    states = []
    for dev in Path(devices).glob("*"):
        try:
            if ((dev / "vendor").read_text().strip() == "0x10de"
                    and (dev / "class").read_text().strip().startswith("0x03")):
                states.append((dev / "power" / "runtime_status").read_text().strip())
        except OSError:
            continue
    return bool(states) and all(s == "suspended" for s in states)


def nvidia_gpu(run: Callable | None = None) -> dict | None:
    """nvidia-smi's first GPU -> {name, percent, memory: {used, total}} (bytes), or None (no
    nvidia-smi, no GPU, or it didn't answer in NVIDIA_SMI_TIMEOUT_S)."""
    try:
        out = (run or subprocess.run)(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                   "--format=csv,noheader,nounits"], stdin=subprocess.DEVNULL, capture_output=True,
                  text=True, timeout=NVIDIA_SMI_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    cols = [c.strip() for c in out.stdout.strip().splitlines()[0].rsplit(",", 3)]
    if len(cols) != 4:
        return None
    name, busy, used, total = cols
    try:
        memory = {"used": int(float(used)) * MIB, "total": int(float(total)) * MIB}
    except ValueError:
        memory = None
    return {"name": name, "percent": int(float(busy)) if busy.replace(".", "", 1).isdigit() else None,
            "memory": memory}


def workstation_reader(read: Callable[[str], str] | None = None, statvfs: Callable | None = None,
                       gpu: Callable[[], dict | None] | None = None,
                       asleep: Callable[[], bool] | None = None) -> Callable[[], dict]:
    """The machine Appy runs on, read locally (/proc, statvfs, nvidia-smi; no ssh): `uptime_s`,
    `cpu` {percent} (between this read and the one before it: null the first time), `memory`
    {used, total}, `gpu` {name, percent, memory: {used, total}} or null, `disk` {mount: "/",
    used, total}. A sleeping dGPU isn't woken: it's {name (from the last answer, or null),
    percent: 0, memory: null, asleep: true}. Only /proc/uptime failing fails the read; any
    other part is just null."""
    read = read or (lambda path: Path(path).read_text())
    gpu, asleep = gpu or nvidia_gpu, asleep or nvidia_asleep
    last: dict = {"cpu": None, "gpu_name": None}

    def part(fn):
        try:
            return fn()
        except (OSError, ValueError):
            return None

    def get() -> dict:
        uptime = int(float(read("/proc/uptime").split()[0]))
        now = part(lambda: proc_cpu(read("/proc/stat")))
        percent = cpu_percent(last["cpu"], now)
        last["cpu"] = now
        if part(asleep):
            card_gpu = {"name": last["gpu_name"], "percent": 0, "memory": None, "asleep": True}
        else:
            card_gpu = part(gpu)
            if card_gpu:
                last["gpu_name"] = card_gpu.get("name")
        return {"uptime_s": uptime, "cpu": {"percent": percent} if percent is not None else None,
                "memory": part(lambda: proc_memory(read("/proc/meminfo"))), "gpu": card_gpu,
                "disk": part(lambda: disk_usage("/", statvfs))}
    return get


# -- polling ---------------------------------------------------------------------------------------
class HostPoller:
    """Polls one host on its own thread every `every_s` (RETRY_S after a first miss). `read()` is
    the hub's source for its card and never waits on the host: the last answer, {**card, "up": true, "seen_at"}; after one failed
    poll it raises (the hub keeps the last card and lists it in `stale`); after MISSES in a row
    it's {"up": false, "seen_at": when it last answered, or null}. Before the first poll it
    raises too, so the card isn't there yet."""

    def __init__(self, name: str, fetch: Callable[[], dict], every_s: float, misses: int = MISSES,
                 clock: Callable[[], float] = time.time):
        self.name, self.fetch, self.every_s, self.misses, self.clock = name, fetch, every_s, misses, clock
        self._lock = threading.Lock()
        self._card: dict | None = None
        self._seen_at: int | None = None
        self._fails = 0
        self._polled = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def poll(self) -> None:
        try:
            card = self.fetch()
        except Exception as exc:
            with self._lock:
                if self._fails == 0:  # the first miss in a row, also before it ever answered
                    print(f"[hub] {self.name}: {type(exc).__name__}: {str(exc)[:200]}")
                self._fails += 1
                self._polled = True
            return
        with self._lock:
            if self._fails:
                print(f"[hub] {self.name}: answering again")
            self._card, self._seen_at, self._fails, self._polled = card, round(self.clock()), 0, True

    def read(self) -> dict:
        with self._lock:
            if not self._polled:
                raise LookupError(f"{self.name}: not asked yet")
            if self._fails == 0:
                return {**self._card, "up": True, "seen_at": self._seen_at}
            if self._fails < self.misses:
                raise ConnectionError(f"{self.name} didn't answer")
            return {"up": False, "seen_at": self._seen_at}

    def start(self) -> None:
        if self._thread:
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"hub-{self.name}")
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            self.poll()
            with self._lock:
                fails = self._fails
            # one quick retry after a first miss (a blip, or is it down?); down: the usual period
            self._stop.wait(min(self.every_s, RETRY_S) if 0 < fails < self.misses else self.every_s)

    def stop(self) -> None:
        self._stop.set()


def from_env(env) -> list[HostPoller]:
    """The pollers main.py hands lab_hub.build(): the workstation, and the NAS and the Mac as
    configured."""
    if env.get("APPY_LAB_HOSTS", "1").strip() == "0":
        return []
    pollers = [HostPoller("workstation", workstation_reader(), WORKSTATION_EVERY_S)]
    nas = env.get("NAS_URL", NAS_URL).strip()
    if nas:
        share = env.get("NAS_SHARE", "").strip() or NAS_SHARE
        pollers.append(HostPoller("nas", nas_reader(nas, share), NAS_EVERY_S))
    ssh_host = env.get("MAC_SSH", MAC_SSH).strip() or None
    if ssh_host and ssh_host.startswith("-"):  # it would read as an ssh option
        print("[hub] MAC_SSH can't start with '-': the Mac's card goes without ssh")
        ssh_host = None
    lmstudio = lmstudio_url(env)
    if lmstudio or ssh_host:
        pollers.append(HostPoller("mac", mac_reader(lmstudio, ssh_host), MAC_EVERY_S))
    return pollers


def main(argv: list[str]) -> None:
    """`python lab_hosts.py --mac-script` prints MAC_SCRIPT: lab-hub's lite-stats.sh puts it in the
    Mac's authorized_keys as all the lite Appy's key can run, so it's never a copy kept by hand."""
    if argv != ["--mac-script"]:
        raise SystemExit("usage: python lab_hosts.py --mac-script")
    print(MAC_SCRIPT)


if __name__ == "__main__":
    main(sys.argv[1:])
