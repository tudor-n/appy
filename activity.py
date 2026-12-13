"""What Tudor is doing on the laptop (4.5 piece 2b), from window information, never pixels.

A KWin script (kwin_scripts/activity.js) sends window events to Appy's D-Bus service
(kwin.ActivityService); `Activity` keeps the current app (and the Claude Code project in it),
the open windows, today's time per app and project (saved to
~/.local/share/appy/activity/<date>.json), recent switches and newly opened apps, and gives the
model a one-line hint on Tudor's turns. PR 3 asks it whether he's looking at a Claude Code
session (`is_looking_at`); PR 5's screen remarks read `stretch`, `recent_opened`, `days_away`.

Privacy: browsers, messengers and mail are kept by app name only (their titles are dropped as
they arrive);
password managers, private browser windows and anything in APPY_ACTIVITY_PRIVATE are dropped
entirely. Captions never reach the disk or the hint.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import deque
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

DATA = Path.home() / ".local/share/appy/activity"
DAY_STARTS_AT = 5  # a late night's work counts for the day before (as tools.effective_today)
TICK_S = 30.0
MAX_GAP_S = 2 * TICK_S  # longer between ticks: the laptop slept; that time isn't counted
STRETCH_GRACE_S = 120.0  # back to the same place within this long: the stretch goes on
SWITCHES_KEPT = 20

# Resource class or .desktop id (lowercase) -> what Appy calls it
FRIENDLY = {
    "org.kde.konsole": "the terminal", "konsole": "the terminal",
    "code": "VS Code", "code-oss": "VS Code", "com.visualstudio.code": "VS Code",
    "bambu-studio": "Bambu Studio", "bambustudio": "Bambu Studio", "com.bambulab.bambustudio": "Bambu Studio",
    "firefox": "Firefox", "org.mozilla.firefox": "Firefox",
    "google-chrome": "Chrome", "chromium": "Chromium",
    "org.kde.dolphin": "the file manager", "dolphin": "the file manager",
    "dev.dummy.desktop": "Dummy's app", "dev.atlas.desktop": "ATLAS",
    "kicad": "KiCad", "org.kicad.kicad": "KiCad",
    # its editors and tools, opened from the project window or on their own: still KiCad
    **{name: "KiCad" for tool in ("pcbnew", "eeschema", "gerbview", "pcb_calculator",
                                  "pcbcalculator", "pl_editor", "pleditor", "bitmap2component")
       for name in (tool, f"org.kicad.{tool}")},
    "systemsettings": "System Settings", "org.kde.kate": "Kate",
    "discord": "Discord", "com.discordapp.discord": "Discord",
    "com.rtosta.zapzap": "WhatsApp", "zapzap": "WhatsApp",
    "dev.diegovsky.riff": "Riff", "riff": "Riff", "spotify": "Spotify",
    "jetbrains-idea": "IntelliJ", "cc.arduino.ide2": "the Arduino IDE", "arduino ide": "the Arduino IDE",
    "com.anthropic.claude": "the Claude app", "claude": "the Claude app",
    "org.kde.okular": "Okular", "org.kde.gwenview": "Gwenview", "obsidian": "Obsidian",
    "io.dbeaver.dbeavercommunity": "DBeaver", "com.github.wwmm.easyeffects": "EasyEffects",
}
BROWSERS = frozenset({
    "firefox", "org.mozilla.firefox", "firefox-esr", "librewolf", "zen", "google-chrome",
    "chromium", "chromium-browser", "brave-browser", "com.brave.browser", "microsoft-edge",
    "vivaldi-stable", "opera", "org.kde.falkon", "falkon", "epiphany", "org.gnome.epiphany",
})
# Messengers and mail: their titles name people and chats, so they're dropped like a browser's
MESSENGERS = frozenset({
    "discord", "com.discordapp.discord", "com.rtosta.zapzap", "zapzap", "org.telegram.desktop",
    "telegramdesktop", "signal", "org.signal.signal", "slack", "com.slack.slack", "element",
    "im.riot.riot", "thunderbird", "org.mozilla.thunderbird", "thunderbird_thunderbird",
    "org.kde.kmail2", "kmail", "evolution", "org.gnome.evolution",
})
PASSWORD_MANAGERS = frozenset({
    "keepassxc", "org.keepassxc.keepassxc", "bitwarden", "com.bitwarden.desktop", "1password",
    "org.kde.kwalletmanager", "kwalletmanager5", "org.kde.kwalletmanager5", "seahorse",
    "org.gnome.seahorse.application", "enpass", "proton-pass", "proton pass", "org.kde.keysmith",
})
PRIVATE_MARKERS = re.compile(r"private\s+browsing|incognito|inprivate|private\s+window", re.I)
OVERLAY_CLASSES = frozenset({"dev.appy.overlay", "appy-ui"})  # Appy's own overlay


def effective_day(ts: float) -> date:
    """The day a moment counts for: before 05:00 it's still the day before."""
    return (datetime.fromtimestamp(ts) - timedelta(hours=DAY_STARTS_AT)).date()


def span(seconds: float) -> str:
    """"40 min", "1 h 20 min", "" under a minute."""
    minutes = int(seconds // 60)
    if minutes < 1:
        return ""
    hours, minutes = divmod(minutes, 60)
    return " ".join(p for p in (f"{hours} h" if hours else "", f"{minutes} min" if minutes else "") if p)


def read_procs() -> dict[int, tuple[int, str]]:
    """pid -> (parent pid, command name) for every process, from /proc."""
    out = {}
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            with open(f"/proc/{entry.name}/stat", encoding="utf-8", errors="replace") as f:
                stat = f.read()
        except OSError:
            continue
        head, _, rest = stat.rpartition(")")
        comm = head.partition("(")[2]
        fields = rest.split()
        if len(fields) >= 2:
            out[int(entry.name)] = (int(fields[1]), comm)
    return out


def read_cwd(pid: int) -> str | None:
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return None


def _is_claude(pid: int, comm: str) -> bool:
    if comm == "claude":
        return True
    if comm != "node":  # an npm install runs as node .../bin/claude
        return False
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            args = f.read().split(b"\0")[:2]
    except OSError:
        return False
    return any(os.path.basename(a.decode(errors="replace")) == "claude" for a in args)


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


class Activity:
    def __init__(self, root: Path = DATA, *, entries: Callable[[str], str | None] = lambda df: None,
                 private: str = "", counting: Callable[[], bool] = lambda: True,
                 clock: Callable[[], float] = time.time,
                 procs: Callable[[], dict[int, tuple[int, str]]] = read_procs,
                 cwd_of: Callable[[int], str | None] = read_cwd,
                 project_of: Callable[[str], str | None] | None = None,
                 is_claude: Callable[[int, str], bool] | None = None):
        if project_of is None:
            from tablet.notes import project_of
        self.root = Path(root)
        self._entries, self._counting, self._clock = entries, counting, clock
        self._procs, self._cwd_of, self._project_of = procs, cwd_of, project_of
        # a faked process table has no /proc/<pid>/cmdline to read for `node .../claude`
        self._is_claude = is_claude or (_is_claude if procs is read_procs
                                        else (lambda pid, comm: comm == "claude"))
        self._private = [p.strip().lower() for p in private.split(",") if p.strip()]
        self._lock = threading.RLock()
        self._windows: dict[str, dict] = {}
        self._screens: list[dict] = []
        self._current: dict | None = None
        self._output: str | None = None
        self._stretch: tuple[str, float] | None = None  # (place, start)
        self._left: dict[str, tuple[float, float]] = {}  # place -> (its stretch's start, left at)
        self._gone: tuple[str | None, float] | None = None  # (place, when) nothing came to the front
        self._away_since: float | None = None  # first tick that found him away (counting False)
        self._switches: deque = deque(maxlen=SWITCHES_KEPT)
        self._opened: deque = deque(maxlen=SWITCHES_KEPT)
        self._listeners: list[Callable[[str, dict], None]] = []
        self._last = clock()
        self._dirty = False
        self._day: dict = self._load(effective_day(self._last))
        self._done = threading.Condition(self._lock)
        self._done_events: list[dict] = []
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._service = self._scripts = None

    # -- names and privacy ------------------------------------------------------------------------
    def friendly(self, cls: str, df: str = "") -> str:
        for key in (cls.lower(), df.lower()):
            if key in FRIENDLY:
                return FRIENDLY[key]
        if df and (name := self._entries(df)):
            return name
        return cls.rsplit(".", 1)[-1] or df or "an app"

    def is_private(self, w: dict) -> bool:
        cls, df = str(w.get("cls", "")).lower(), str(w.get("df", "")).lower()
        if cls in PASSWORD_MANAGERS or df in PASSWORD_MANAGERS:
            return True
        if PRIVATE_MARKERS.search(str(w.get("caption", ""))):
            return True
        name = self.friendly(str(w.get("cls", "")), str(w.get("df", ""))).lower()
        return any(p in (cls, df, name) or p in cls or p in df for p in self._private)

    def _clean(self, w: dict) -> dict:
        cls, df = str(w.get("cls", "")), str(w.get("df", ""))
        hidden = BROWSERS | MESSENGERS
        caption = "" if cls.lower() in hidden or df.lower() in hidden else str(w.get("caption", ""))
        return {"id": str(w.get("id", "")), "cls": cls, "df": df, "caption": caption,
                "pid": int(w.get("pid") or 0), "output": str(w.get("output", "")),
                "closeable": bool(w.get("closeable", True)), "app": self.friendly(cls, df)}

    @staticmethod
    def _counts(w: dict | None) -> bool:
        return bool(w) and bool(w.get("normal", True)) and \
            str(w.get("cls", "")).lower() not in OVERLAY_CLASSES

    # -- events -----------------------------------------------------------------------------------
    def event(self, e: dict) -> None:
        kind = e.get("kind")
        with self._lock:
            now = self._clock()
            if kind == "hello":
                self._accrue(now)
                self._windows.clear()
                self._screens = list(e.get("screens") or [])
                for w in e.get("windows") or ():
                    self._upsert(w)
                if self._counts(e.get("active")):
                    self._activate(e["active"], now)
            elif kind == "activated":
                w = e.get("window")
                if self._counts(w):
                    self._accrue(now)
                    self._activate(w, now)
                elif not w or w.get("desktop"):  # nothing active, or the bare desktop
                    self._leave(now)
                # the overlay, panels and popups: he's still in what he was in
            elif kind in ("caption", "output"):
                w = e.get("window")
                if self._counts(w):
                    self._upsert(w)
                    if self._current and self._current["window"]["id"] == str(w.get("id")):
                        if self.is_private(w):
                            self._accrue(now)
                            self._current = None
                        else:
                            self._current["window"] = self._windows[str(w["id"])]
                            self._output = self._current["window"]["output"] or self._output
            elif kind == "added":
                w = e.get("window")
                if self._counts(w) and not self.is_private(w):
                    new_app = self.friendly(str(w.get("cls", "")), str(w.get("df", "")))
                    already = any(x["app"] == new_app for x in self._windows.values())
                    self._upsert(w)
                    if not already:
                        self._opened.append((now, new_app))
                        self._day["opened"].setdefault(new_app, datetime.fromtimestamp(now).strftime("%H:%M"))
                        self._tell("opened", {"app": new_app})
            elif kind == "removed":
                wid = str((e.get("window") or {}).get("id"))
                self._windows.pop(wid, None)
                if self._current and self._current["window"]["id"] == wid:
                    self._leave(now)
            elif kind == "screens":
                self._screens = list(e.get("screens") or [])
            elif kind == "done":
                self._done_events.append(e)
                self._done.notify_all()

    def _upsert(self, w: dict) -> None:
        if not self._counts(w) or self.is_private(w):
            self._windows.pop(str(w.get("id")), None)
            return
        self._windows[str(w.get("id"))] = self._clean(w)

    def _leave(self, now: float) -> None:
        """Nothing is in front now (its window closed, the bare desktop): count its time, keep
        where he was for a moment (back within STRETCH_GRACE_S: the stretch goes on)."""
        self._accrue(now)
        if self._current is not None:
            self._gone = (self.place(), now)
            self._current = None

    def _activate(self, w: dict, now: float) -> None:
        before = self.place()
        if before is None and self._gone and now - self._gone[1] <= STRETCH_GRACE_S:
            before = self._gone[0]
        self._gone = None
        if self.is_private(w):
            self._windows.pop(str(w.get("id")), None)
            self._current = None
            return
        self._upsert(w)
        rec = self._windows[str(w.get("id"))]
        same = self._current is not None and self._current["window"]["id"] == rec["id"]
        self._output = rec["output"] or self._output
        if same:
            self._current["window"] = rec
            return
        self._current = {"window": rec, "app": rec["app"], "since": now, "claude": False, "project": None}
        self._scan_claude()
        place = self.place()
        if before is not None and place != before:
            self._day["switches"] = int(self._day.get("switches", 0)) + 1
            self._switches.append((now, place))
            self._move_stretch(before, place, now)
            self._tell("switch", {"place": place, "from": before})
        elif before is None:
            self._move_stretch(None, place, now)

    def _move_stretch(self, before: str | None, place: str, now: float) -> None:
        if self._stretch and before is not None:
            self._left[self._stretch[0]] = (self._stretch[1], now)
        back = self._left.get(place)
        if back and now - back[1] <= STRETCH_GRACE_S:
            self._stretch = (place, back[0])
        else:
            self._stretch = (place, now)
        self._left = {p: v for p, v in self._left.items() if now - v[1] <= STRETCH_GRACE_S}

    def _tell(self, kind: str, data: dict) -> None:
        for fn in list(self._listeners):
            try:
                fn(kind, data)
            except Exception as exc:
                print(f"[activity] a listener failed on {kind}: {type(exc).__name__}: {exc}")

    # -- Claude Code ------------------------------------------------------------------------------
    def _claudes(self, w: dict) -> list[tuple[int, str | None]]:
        """The Claude Code processes under window `w`, (pid, cwd), narrowed by the caption when
        a terminal with several tabs names the front one's folder ("appy : claude — Konsole")."""
        try:
            procs = self._procs()
        except Exception:
            return []
        kids: dict[int, list[int]] = {}
        for pid, (ppid, _) in procs.items():
            kids.setdefault(ppid, []).append(pid)
        found, todo = [], list(kids.get(w["pid"], ())) if w.get("pid") else []
        while todo:
            pid = todo.pop()
            if self._is_claude(pid, procs[pid][1]):
                found.append((pid, self._cwd_of(pid)))
            todo.extend(kids.get(pid, ()))
        if len(found) > 1:
            caption = w.get("caption", "")
            named = [c for c in found if c[1] and caption.startswith(os.path.basename(c[1].rstrip("/")) + " :")]
            if named:
                found = named
        return found

    def _descendants(self, root: int) -> set[int]:
        try:
            procs = self._procs()
        except Exception:
            return set()
        kids: dict[int, list[int]] = {}
        for pid, (ppid, _) in procs.items():
            kids.setdefault(ppid, []).append(pid)
        seen, todo = set(), [root]
        while todo:
            pid = todo.pop()
            for kid in kids.get(pid, ()):
                if kid not in seen:
                    seen.add(kid)
                    todo.append(kid)
        return seen

    def _scan_claude(self) -> None:
        cur = self._current
        if cur is None:
            return
        claudes = self._claudes(cur["window"])
        projects = {self._project_of(cwd) for _, cwd in claudes if cwd}
        projects.discard(None)
        cur["claude"] = bool(claudes)
        cur["project"] = projects.pop() if len(projects) == 1 else None

    def is_looking_at(self, cwd: str | None = None, pid: int | None = None) -> bool:
        """Whether the active window is the terminal or editor a Claude Code session runs in.
        `pid` (the session's claude process) is exact; `cwd` alone matches every window with a
        Claude on that folder. Presence's "at the desk" is the caller's to add."""
        with self._lock:
            cur = self._current
            if cur is None or (cwd is None and pid is None):
                return False
            w = dict(cur["window"])
        if pid is not None:
            return pid == w["pid"] or pid in self._descendants(w["pid"])
        want = os.path.realpath(cwd)
        for _, theirs in self._claudes(w):
            if theirs:
                theirs = os.path.realpath(theirs)
                if _inside(want, theirs) or _inside(theirs, want):
                    return True
        return False

    # -- time -------------------------------------------------------------------------------------
    def _restart_stretch(self, now: float) -> None:
        """He wasn't at the laptop for longer than STRETCH_GRACE_S (away, or it slept): what's
        in front now starts a fresh stretch, and no detour carries an old one on (4.5 PR 5
        review: "1 h 30 min straight" after an hour out of the room, "10 h" after a night)."""
        self._left, self._gone = {}, None
        self._stretch = (self.place(), now) if self._current is not None else None

    def _accrue(self, now: float) -> None:
        gap, self._last = now - self._last, now
        if gap > STRETCH_GRACE_S:  # the laptop slept (no ticks)
            self._restart_stretch(now)
        if gap <= 0 or gap > MAX_GAP_S:
            return
        day = effective_day(now)
        if self._day["date"] != day.isoformat():
            self.save()
            self._day = self._load(day)
        cur = self._current
        if cur is None:
            return
        try:
            counting = self._counting()
        except Exception:
            counting = True
        if not counting:
            if self._away_since is None:
                self._away_since = now
            return
        if self._away_since is not None:
            if now - self._away_since > STRETCH_GRACE_S:
                self._restart_stretch(now)
            self._away_since = None
        apps = self._day["apps"]
        apps[cur["app"]] = round(apps.get(cur["app"], 0) + gap, 1)
        if cur["project"]:
            projects = self._day["projects"]
            projects[cur["project"]] = round(projects.get(cur["project"], 0) + gap, 1)
        self._dirty = True

    def tick(self) -> None:
        """Every TICK_S: count the time, and look for a Claude started (or another project, a
        terminal tab switch) since the switch. The time so far is the old place's; a new place
        moves the stretch, as a switch of window does (4.5 PR 5 review)."""
        with self._lock:
            now = self._clock()
            self._accrue(now)
            before = self.place()
            self._scan_claude()
            place = self.place()
            if before is not None and place is not None and place != before:
                self._move_stretch(before, place, now)

    def _load(self, day: date) -> dict:
        blank = {"date": day.isoformat(), "apps": {}, "projects": {}, "switches": 0, "opened": {}}
        try:
            data = json.loads((self.root / f"{day.isoformat()}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return blank
        if not isinstance(data, dict):
            return blank
        for key in ("apps", "projects", "opened"):
            if isinstance(data.get(key), dict):
                blank[key] = data[key]
        blank["switches"] = int(data.get("switches") or 0)
        return blank

    def save(self) -> None:
        with self._lock:
            data = json.dumps(self._day, indent=1, sort_keys=True)
            path = self.root / f"{self._day['date']}.json"
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(data, encoding="utf-8")
            os.replace(tmp, path)
            self._dirty = False
        except OSError as exc:
            print(f"[activity] couldn't save {path}: {exc}")

    # -- reading ----------------------------------------------------------------------------------
    def place(self) -> str | None:
        """"Claude Code on appy", "Bambu Studio", None when nothing (or something private)."""
        cur = self._current
        if cur is None:
            return None
        if cur["claude"]:
            return f"Claude Code on {cur['project']}" if cur["project"] else "Claude Code"
        return cur["app"]

    def current(self) -> dict | None:
        with self._lock:
            if self._current is None:
                return None
            return {**self._current, "window": dict(self._current["window"])}

    def stretch(self) -> tuple[str, float] | None:
        """(place, seconds) in the same place, a detour shorter than STRETCH_GRACE_S kept. Away
        from the laptop (presence, `counting`) or asleep longer than that starts it over."""
        with self._lock:
            if self._current is None or self._stretch is None:
                return None
            return self._stretch[0], self._clock() - self._stretch[1]

    def on_screen(self) -> dict | None:
        """What's in front, read at once (4.5 PR 5 review: the place, the stretch and the totals
        read apart could be two different windows): {"place", "seconds" (its stretch),
        "since" (when the stretch started: the same stretch, the same number), "current" (as current()), "total" (today's time for that place: the project's for
        Claude Code on one, the app's otherwise, None for Claude Code on no one project)}."""
        with self._lock:
            got = self.stretch()
            cur = self.current()
            if got is None or cur is None:
                return None
            place = self.place()
            same = got[0] == place
            seconds = got[1] if same else 0.0
            since = self._stretch[1] if same else self._clock()
            if cur["claude"]:
                total = self._day["projects"].get(cur["project"], 0) if cur["project"] else None
            else:
                total = self._day["apps"].get(cur["app"], 0)
            return {"place": place, "seconds": seconds, "since": since, "current": cur,
                    "total": total}

    def hint(self) -> str:
        """The line on Tudor's turns, or "" when nothing's known."""
        with self._lock:
            got = self.stretch()
        if got is None:
            return ""
        place, seconds = got
        held = span(seconds)
        return (f"[On his screen now: {place}{', ' + held if held else ''}. "
                f"Background only: don't recite it.]")

    def windows(self) -> list[dict]:
        """The open windows (private ones left out), each with `active`."""
        with self._lock:
            active = self._current["window"]["id"] if self._current else None
            return [{**w, "active": w["id"] == active} for w in self._windows.values()]

    def active_output(self) -> str | None:
        with self._lock:
            return self._output

    def screens(self) -> list[dict]:
        with self._lock:
            return [dict(s) for s in self._screens]

    def recent_switches(self) -> list[tuple[float, str]]:
        with self._lock:
            return list(self._switches)

    def recent_opened(self, within_s: float = 600) -> list[tuple[float, str]]:
        with self._lock:
            now = self._clock()
            return [(t, n) for t, n in self._opened if now - t <= within_s]

    def today(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self._day))

    def days_away(self, project: str, today: date | None = None) -> int | None:
        """Days since `project` last had time before today (None: never seen)."""
        today = today or effective_day(self._clock())
        best = None
        for path in self.root.glob("*.json"):
            try:
                day = date.fromisoformat(path.stem)
            except ValueError:
                continue
            if day >= today or (best and day <= best):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (data.get("projects") or {}).get(project, 0) > 0:
                best = day
        return (today - best).days if best else None

    def subscribe(self, fn: Callable[[str, dict], None]) -> None:
        """`fn(kind, data)` on "switch" ({place, from}) and "opened" ({app}); on the D-Bus thread."""
        self._listeners.append(fn)

    def wait_done(self, action: str, timeout: float = 2.0) -> int | None:
        """How many windows a one-shot script (apps.py) acted on, or None if it didn't say."""
        deadline = time.monotonic() + timeout
        with self._lock:
            while True:
                for i, e in enumerate(self._done_events):
                    if e.get("action") == action:
                        del self._done_events[i]
                        return int(e.get("found") or 0)
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._done.wait(left)

    def forget_done(self) -> None:
        with self._lock:
            self._done_events.clear()

    # -- running ----------------------------------------------------------------------------------
    def start(self, scripts=None, service=None) -> bool:
        """Own org.appy.Activity, load the KWin script, and tick. False (and no watcher) if
        either fails; Appy runs on without it."""
        import kwin
        self._service = service or kwin.ActivityService(self.event)
        if not self._service.start():
            self._service = None
            return False
        self._scripts = scripts or kwin.KWinScripts()
        try:
            self._scripts.run(self._scripts.load(kwin.SCRIPTS / "activity.js", kwin.ACTIVITY_SCRIPT))
        except Exception as exc:
            print(f"[activity] couldn't load the KWin script: {type(exc).__name__}: {exc}")
            try:  # loaded but not run: don't leave it in KWin
                self._scripts.unload(kwin.ACTIVITY_SCRIPT)
            except Exception:
                pass
            self._service.stop()
            self._service = self._scripts = None
            return False
        self._thread = threading.Thread(target=self._ticker, name="activity-tick", daemon=True)
        self._thread.start()
        return True

    def _ticker(self) -> None:
        while not self._stop.wait(TICK_S):
            try:
                self.tick()
                self.save()
            except Exception as exc:
                print(f"[activity] tick failed: {type(exc).__name__}: {exc}")

    def stop(self) -> None:
        import kwin
        self._stop.set()
        if self._service is None and not self._dirty:
            return  # never watched: nothing to unload or save
        if self._scripts is not None:
            try:
                self._scripts.unload(kwin.ACTIVITY_SCRIPT)
            except Exception as exc:
                print(f"[activity] couldn't unload the KWin script: {type(exc).__name__}: {exc}")
        if self._service is not None:
            self._service.stop()
        with self._lock:
            self._accrue(self._clock())
        self.save()

    @property
    def watching(self) -> bool:
        return self._service is not None


def build(env=os.environ, root: Path = DATA, **kwargs) -> Activity | None:
    """The activity model, or None when APPY_ACTIVITY=0. main.py starts it."""
    if env.get("APPY_ACTIVITY", "1").strip() == "0":
        print("[activity] off (APPY_ACTIVITY=0)")
        return None
    return Activity(root, private=env.get("APPY_ACTIVITY_PRIVATE", ""), **kwargs)
