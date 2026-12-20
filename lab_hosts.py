"""The NAS and the Mac mini on the Lab Hub's Lab screen (lab_hub.py's `nas` and `mac` cards).

Each host is polled on its own background thread (`HostPoller`), so a host that's slow or gone
never holds up the hub's other sources or a snapshot: the hub's source only reads what the
poller last got. Read-only: nothing here changes anything on either machine.

- The NAS (the workbench's database box, its Samba share The-Vault): PCP's pmproxy answers over
  Tailscale without ssh, GET NAS_URL/pmapi/fetch: the share's size and use, uptime, load.
- The Mac mini: LM Studio's REST (GET <BASE_URL's host>/api/v0/models, the same server Appy's
  model calls go to) says which model is loaded; one ssh call (BatchMode, a short timeout) reads
  what only the Mac knows: `lms ps --json` (is it generating), the GPU (ioreg's
  IOAccelerator PerformanceStatistics) and the memory (hw.memsize, memory_pressure).

Config: NAS_URL (pmproxy, default http://workbench-database:44322, Tailscale's MagicDNS name;
empty turns the NAS card off), NAS_SHARE (the share's mount, default /mnt/vault), MAC_SSH (the
ssh host, default macmini; empty: LM Studio's REST only; a value starting with "-" is refused),
LMSTUDIO_URL (LM Studio's root; empty: no REST call; unset: BASE_URL's host when BASE_URL ends
in /v1, as LM Studio's OpenAI-style API does, else no REST call). APPY_LAB_HOSTS=0 turns both off."""
from __future__ import annotations

import json
import re
import statistics
import subprocess
import threading
import time
from typing import Callable
from urllib.parse import urlsplit, urlunsplit
from urllib.request import urlopen

NAS_URL = "http://workbench-database:44322"
NAS_SHARE = "/mnt/vault"
MAC_SSH = "macmini"
BASE_URL = "http://127.0.0.1:1234/v1"  # main.py's default for the model
NAS_EVERY_S = 60.0       # disk use and uptime barely move
MAC_EVERY_S = 30.0       # the model's state and the GPU move more
MISSES = 2               # failed polls in a row before a host is "down" (one blip doesn't flap)
RETRY_S = 10.0           # after a first miss the next poll comes sooner, so "down" isn't a minute
                         # late; once it's down, back to the host's own period (no hammering)
HTTP_TIMEOUT_S = 4.0
SSH_TIMEOUT_S = 15.0     # the whole ssh call, connect included (the script itself takes ~3 s)
NAS_METRICS = "filesys.capacity,filesys.used,filesys.mountdir,kernel.all.uptime,kernel.all.load"
LLM_TYPES = ("llm", "vlm")

# One ssh call to the Mac. zsh or bash: `lms ps --json` (LM Studio's own CLI: which model is
# loaded and whether it's generating), five GPU readings half a second apart (one reading is
# noise: ioreg's "Device Utilization %" jumps to 99 for a moment while the Mac is idle), the
# memory size and macOS's own free percentage. Each part after its @ line; a part that fails
# is just empty. Everything here only reads. memory_pressure in particular must keep its -Q
# (query: print the state and exit): its other modes apply or simulate memory pressure.
MAC_SCRIPT = (
    'echo @lms; "$HOME/.lmstudio/bin/lms" ps --json 2>/dev/null; echo; '
    'echo @gpu; for i in 1 2 3 4 5; do ioreg -r -d 1 -c IOAccelerator 2>/dev/null'
    ' | grep \'"PerformanceStatistics"\'; sleep 0.5; done; '
    'echo @mem; sysctl -n hw.memsize 2>/dev/null; memory_pressure -Q 2>/dev/null | grep -i "free percentage"'
)


def http_json(url: str, timeout: float = HTTP_TIMEOUT_S):
    with urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def ssh_run(host: str, script: str, timeout: float = SSH_TIMEOUT_S) -> str:
    """The script's output on `host`. Never asks for anything (BatchMode, no stdin); a host that
    doesn't answer fails in ConnectTimeout, and the whole call is killed after `timeout`."""
    out = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5",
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


def nas_card(data: dict, share: str = NAS_SHARE) -> dict:
    """From pmproxy's /pmapi/fetch of NAS_METRICS: `share` {mount, used, total} (bytes; null when
    that mount isn't there), `uptime_s`, `load` (the 1-minute load average)."""
    if not isinstance(data, dict) or "values" not in data:
        raise ValueError("not a pmproxy answer")
    mounts = _metric(data, "filesys.mountdir")
    total, used = _metric(data, "filesys.capacity"), _metric(data, "filesys.used")
    inst = next((i for i, m in mounts.items() if m == share), None)
    card = {"share": None, "uptime_s": None, "load": None}
    if inst is not None and isinstance(total.get(inst), (int, float)) and isinstance(used.get(inst), (int, float)):
        card["share"] = {"mount": share, "used": int(used[inst]) * 1024, "total": int(total[inst]) * 1024}
    uptime = _metric(data, "kernel.all.uptime").get(None)
    if isinstance(uptime, (int, float)):
        card["uptime_s"] = int(uptime)
    load = _metric(data, "kernel.all.load").get(1)
    if isinstance(load, (int, float)):
        card["load"] = round(float(load), 2)
    return card


def nas_reader(url: str, share: str = NAS_SHARE, fetch: Callable | None = None) -> Callable[[], dict]:
    url = url.rstrip("/") + "/pmapi/fetch?names=" + NAS_METRICS
    return lambda: nas_card((fetch or http_json)(url), share)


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
    return {"lms": lms, "gpu": gpu, "memory": memory}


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
    loaded, or nobody to ask), `gpu` {percent, memory} and `memory` {used, total} (bytes; null
    without the ssh call)."""
    stats = stats or {}
    lmstudio = models is not None or stats.get("lms") is not None
    return {"lmstudio": lmstudio, "model": _loaded_model(models, stats.get("lms")),
            "gpu": stats.get("gpu"), "memory": stats.get("memory")}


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
    """The pollers main.py hands lab_hub.build(): the NAS and the Mac, as configured."""
    if env.get("APPY_LAB_HOSTS", "1").strip() == "0":
        return []
    pollers = []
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
