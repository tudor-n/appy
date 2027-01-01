"""Opening, closing and listing apps (4.5 piece 2d), for the `apps` tool.

Open: the name is matched against the .desktop entries (Name, GenericName, Keywords, the id,
and a small alias map: "the slicer" is Bambu Studio), then started with `kstart --application`
(`gtk-launch` if kstart is missing) in a session of its own, so Ctrl+C in Appy's terminal
doesn't take it down. Already open: its window is brought to the front instead.

Close: the matching window gets a one-shot KWin script calling `closeWindow()`, which is the same
as clicking its X, so an app with unsaved work still asks first. Never a kill. The app is matched
by its identity (name, alias, id, WM class), never by a window title: "close dummy" isn't the
terminal titled "dummy : claude". With several windows of that app, the active one if it's among
them, otherwise Tudor is asked which, and the title he picks from that answer closes that one.
Appy's own terminal (his process's ancestry) and his overlay are never closed.

List: from the activity watcher.
"""
from __future__ import annotations

import configparser
import difflib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable

import activity as activity_mod
from kwin import script_text

HOME = Path.home()
DESKTOP_DIRS = [HOME / ".local/share/applications", HOME / ".local/share/flatpak/exports/share/applications",
                Path("/var/lib/flatpak/exports/share/applications"), Path("/usr/local/share/applications"),
                Path("/usr/share/applications"), Path("/var/lib/snapd/desktop/applications")]
MATCH = 0.75  # below this a name isn't that app
CONFIDENT = 0.85  # acted on only this sure: a whole name, alias, desktop id or WM class
MISHEARD = 0.85  # so like the whole name that opening it needs no question ("Bamboo Studio")
PART = 0.8  # a word of the name ("spec", "editor"): offered as "did you mean", never acted on
# Desktop ids or id tails that are plain words, not the app's name (org.kde.kdeconnect.app,
# dev.dummy.desktop, TeXInfo's "info")
GENERIC_TAILS = frozenset({"app", "apps", "application", "desktop", "gui", "client", "launcher", "main", "info"})
LAUNCH_WAIT_S = 3.0

# Said name (normalised: see _norm) -> .desktop id
ALIASES = {
    "slicer": "com.bambulab.BambuStudio", "bambu": "com.bambulab.BambuStudio",
    "printer slicer": "com.bambulab.BambuStudio", "3d printer software": "com.bambulab.BambuStudio",
    "terminal": "org.kde.konsole", "console": "org.kde.konsole",
    "browser": "firefox", "web browser": "firefox", "internet": "firefox",
    "files": "org.kde.dolphin", "file manager": "org.kde.dolphin", "file explorer": "org.kde.dolphin",
    "settings": "systemsettings", "system settings": "systemsettings",
    "dummy": "dev.dummy.desktop", "arm": "dev.dummy.desktop", "robot arm": "dev.dummy.desktop",
    "whatsapp": "com.rtosta.zapzap", "calculator": "org.kde.kcalc",
    "vs code": "code", "vscode": "code", "claude": "com.anthropic.Claude", "arduino": "cc.arduino.IDE2",
    "spotify": "dev.diegovsky.Riff", "riff": "dev.diegovsky.Riff", "atlas": "dev.atlas.desktop",
}

_LEAD = re.compile(r"^(?:(?:the|my|a|an|up)\s+)+")
_TRAIL = re.compile(r"(?:\s+(?:app|apps|application|program|window|windows|please|for\s+me))+$")


def _norm(name: str) -> str:
    """"The Slicer app" -> "slicer", "Dummy's app" -> "dummy"."""
    text = name.lower().replace("’", "'")
    text = re.sub(r"'s\b", "", text)
    text = re.sub(r"[^\w\s+.-]", " ", text)
    text = " ".join(text.split())
    text = _LEAD.sub("", text)
    return _TRAIL.sub("", text).strip()


def _compact(text: str) -> str:
    return re.sub(r"[\s._-]+", "", text)


def parse_desktop(text: str, app_id: str) -> dict | None:
    """The [Desktop Entry] of a .desktop file: {id, name, generic, keywords}, or None for one that
    isn't a visible application."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    try:
        parser.read_string(text)
    except configparser.Error:
        return None
    if not parser.has_section("Desktop Entry"):
        return None
    sec = parser["Desktop Entry"]
    if sec.get("Type", "Application") != "Application":
        return None
    if sec.get("NoDisplay", "").lower() == "true" or sec.get("Hidden", "").lower() == "true":
        return None
    name = sec.get("Name", "").strip()
    if not name:
        return None
    return {"id": app_id, "name": name, "generic": sec.get("GenericName", "").strip(),
            "keywords": [k.strip().lower() for k in sec.get("Keywords", "").split(";") if k.strip()],
            "wmclass": sec.get("StartupWMClass", "").strip()}


class AppIndex:
    def __init__(self, dirs: list[Path] | None = None):
        self.entries: dict[str, dict] = {}
        for folder in dirs if dirs is not None else DESKTOP_DIRS:
            try:
                files = sorted(Path(folder).glob("*.desktop"))
            except OSError:
                continue
            for path in files:
                app_id = path.stem
                if app_id in self.entries:  # the first folder wins (the user's over the system's)
                    continue
                try:
                    entry = parse_desktop(path.read_text(encoding="utf-8", errors="replace"), app_id)
                except OSError:
                    continue
                if entry:
                    self.entries[app_id] = entry

    def _lower_ids(self) -> dict[str, str]:
        return {i.lower(): i for i in self.entries}

    def by_id(self, app_id: str) -> dict | None:
        if not app_id:
            return None
        return self.entries.get(app_id) or self.entries.get(self._lower_ids().get(app_id.lower(), ""))

    def name_for(self, app_id: str) -> str | None:
        entry = self.by_id(app_id)
        return entry["name"] if entry else None

    @staticmethod
    def score(q: str, entry: dict, strong: bool = False) -> float:
        """How well normalised name `q` names `entry` (0-1). `strong`: whole names only, no parts
        of one, keywords or generic names ("start a timer" mustn't open KTimer, "open the spec"
        mustn't open Spectacle)."""
        if not q:
            return 0.0
        qc = _compact(q)
        alias = ALIASES.get(q)
        if alias and alias.lower() == entry["id"].lower():
            return 1.0
        name = _norm(entry["name"]) or entry["name"].lower()
        nc = _compact(name)
        if q == name or qc == nc:
            return 1.0
        app_id = entry["id"].lower()
        tail = _compact(app_id.rsplit(".", 1)[-1])
        if (q == app_id and q not in GENERIC_TAILS) or (qc == tail and tail not in GENERIC_TAILS) or qc == _compact(entry.get("wmclass", "").lower()):
            return 0.95
        best = 0.0
        if not strong and (set(q.split()) <= set(name.split()) or (len(qc) >= 4 and nc.startswith(qc))):
            best = PART
        ratio = difflib.SequenceMatcher(None, qc, nc).ratio()
        if ratio >= 0.8:
            best = max(best, ratio * 0.9)
        if not strong:
            if q == entry["generic"].lower():
                best = max(best, 0.8)
            if q in entry["keywords"]:
                best = max(best, 0.76)
        return best

    def find(self, name: str, strong: bool = False) -> tuple[dict | None, float, list[str]]:
        """The best entry for `name` (None below MATCH), its score, and the closest names."""
        q = _norm(name)
        ranked = sorted(self.entries.values(),
                        key=lambda e: (-self.score(q, e, strong), not e["id"].startswith("org.kde."),
                                       len(e["name"])))
        if not ranked:
            return None, 0.0, []
        top = self.score(q, ranked[0], strong)
        if top >= MATCH:
            return ranked[0], top, []
        close = difflib.get_close_matches(q, [e["name"].lower() for e in self.entries.values()], n=2, cutoff=0.5)
        names = {e["name"].lower(): e["name"] for e in self.entries.values()}
        return None, top, [names[c] for c in close]

    def misheard(self, name: str) -> bool:
        """Whether `name` is one app's whole name, misspelled, and like no other app's."""
        qc = _compact(_norm(name))
        like = sorted((difflib.SequenceMatcher(None, qc, _compact(_norm(e["name"]) or "")).ratio()
                       for e in self.entries.values()), reverse=True)
        return len(qc) >= 6 and bool(like) and like[0] >= MISHEARD and (len(like) == 1 or like[1] < like[0] - 0.1)

    def confident(self, name: str) -> bool:
        entry, score, _ = self.find(name, strong=True)
        return entry is not None and score >= CONFIDENT


def launch(app_id: str) -> bool:
    """Start the app from its .desktop id, in a session of its own."""
    for cmd in (["kstart", "--application", app_id], ["gtk-launch", app_id]):
        if not shutil.which(cmd[0]):
            continue
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            continue
        try:
            if proc.wait(timeout=LAUNCH_WAIT_S) == 0:
                return True
        except subprocess.TimeoutExpired:
            return True  # still starting it
    return False


def own_pids() -> set[int]:
    """Appy's process ancestry (the terminal he runs in) and his launcher's other children
    (bin/appy starts the overlay beside him)."""
    procs = activity_mod.read_procs()
    me, parent = os.getpid(), os.getppid()
    out, pid = set(), me
    while pid > 1 and pid not in out:
        out.add(pid)
        pid = procs.get(pid, (0, ""))[0]
    out |= {p for p, (pp, _) in procs.items() if pp == parent and p != me}
    return out


class Apps:
    def __init__(self, index: AppIndex, activity=None, kwin=None,
                 launch: Callable[[str], bool] = launch,
                 own_pids: Callable[[], set[int]] = own_pids):
        self.index, self.activity, self.kwin = index, activity, kwin
        self._launch, self._own_pids = launch, own_pids
        self._which: set[str] = set()  # the windows of the last "which one?" answer

    def run(self, action: str = "", name: str = "") -> str:
        action = (action or "").strip().lower()
        name = (name or "").strip()
        if action == "list":
            return json.dumps(self._list())
        if action not in ("open", "close"):
            return json.dumps({"error": "action must be open, close or list"})
        if not name:
            return json.dumps({"error": f"Which app should I {action}?"})
        return json.dumps(self._open(name) if action == "open" else self._close(name))

    def _watching(self) -> bool:
        return self.activity is not None and getattr(self.activity, "watching", True)

    @property
    def watching(self) -> bool:
        """Whether the windows are known (closing and listing need the activity watcher)."""
        return self._watching()

    # -- open ---------------------------------------------------------------------------------
    def _open(self, name: str) -> dict:
        entry, score, close = self.index.find(name)
        if entry is None:
            result = {"error": f"I don't have an app called {name!r}."}
            if close:
                result["closest"] = close
            return result
        if score < CONFIDENT and not self.index.misheard(name):
            return {"did_you_mean": entry["name"],
                    "note": f"Not sure {name!r} means {entry['name']}: ask Tudor before opening it."}
        if self._watching() and self.kwin is not None:
            mine = [w for w in self.activity.windows() if self._is_entry(w, entry)]
            if mine:
                w = next((w for w in mine if w.get("active")), mine[0])
                try:
                    self.kwin.run_once(script_text("raise", ID=w["id"]), "appy-raise", wait_s=0.5)
                except Exception as exc:
                    print(f"[apps] couldn't bring it up: {type(exc).__name__}: {exc}")
                return {"already_open": entry["name"], "note": "It was already open: it's in front now."}
        print(f"[apps] opening {entry['id']}")
        if not self._launch(entry["id"]):
            return {"error": f"Couldn't start {entry['name']}."}
        return {"opening": entry["name"], "note": "It's starting; that can take a few seconds."}

    @staticmethod
    def _is_entry(w: dict, entry: dict) -> bool:
        ids = {entry["id"].lower(), entry.get("wmclass", "").lower()} - {""}
        return w.get("df", "").lower() in ids or w.get("cls", "").lower() in ids

    # -- close --------------------------------------------------------------------------------
    def _entry_of(self, w: dict) -> dict | None:
        """The .desktop entry of a window: by its desktop file, else by its WM class."""
        entry = self.index.by_id(w.get("df", "")) or self.index.by_id(w.get("cls", ""))
        cls = w.get("cls", "").lower()
        return entry or next((e for e in self.index.entries.values()
                              if cls and e.get("wmclass", "").lower() == cls), None)

    def _window_score(self, q: str, w: dict, strong: bool = False) -> float:
        if q and q == _norm(w.get("app", "")):
            return 1.0
        entry = self._entry_of(w)
        alias = ALIASES.get(q)
        if alias and alias.lower() in (w.get("df", "").lower(), w.get("cls", "").lower(),
                                       entry["id"].lower() if entry else ""):
            return 1.0
        cls = w.get("cls", "").lower()
        tail = _compact(cls.rsplit(".", 1)[-1])
        if q and (q == cls or (q == tail and tail not in GENERIC_TAILS)):
            return 0.95
        return self.index.score(q, entry, strong) if entry else 0.0

    def is_open(self, name: str, strong: bool = False) -> bool:
        """Whether a window of that app is open; `strong`: named surely (for the forced route)."""
        if not self._watching():
            return False
        q = _norm(name)
        floor = CONFIDENT if strong else MATCH
        return any(self._window_score(q, w, strong) >= floor for w in self.activity.windows())

    def _close(self, name: str) -> dict:
        if not self._watching() or self.kwin is None:
            return {"error": "I can't see the windows: the activity watcher is off."}
        windows = self.activity.windows()
        which, self._which = self._which, set()
        q = _norm(name)
        said = name.lower().strip()
        # The app first, by its identity (name, alias, id, WM class): a caption isn't the app,
        # "close dummy" mustn't close the terminal titled "dummy : claude"
        scored = [(self._window_score(q, w), w) for w in windows]
        top = max((s for s, _ in scored), default=0.0)
        matched = [w for s, w in scored if s >= MATCH and s == top]
        if len(matched) > 1 and len(said) >= 4:  # the title narrows among that app's windows
            titled = [w for w in matched if said in w.get("caption", "").lower()]
            matched = titled or matched
        # a title: the whole of one, or one picked from the "which" answer
        titled = [w for w in windows if said and (said == w.get("caption", "").lower().strip() or (
            w["id"] in which and len(said) >= 3 and said in w.get("caption", "").lower()))]
        if titled and (not matched or top < CONFIDENT):
            matched = titled
        elif matched and top < CONFIDENT:  # "the system": only a part of System Settings' name
            return {"did_you_mean": matched[0]["app"],
                    "note": f"Not sure {name!r} means {matched[0]['app']}: ask Tudor before closing it."}
        if not matched:
            open_now = sorted({w["app"] for w in windows})
            return {"error": f"Nothing called {name!r} is open.", "open": open_now}
        own = self._own_pids()
        mine = [w for w in matched if w.get("pid") in own
                or w.get("cls", "").lower() in activity_mod.OVERLAY_CLASSES]
        matched = [w for w in matched if w not in mine]
        if not matched:
            overlay = any(w.get("cls", "").lower() in activity_mod.OVERLAY_CLASSES for w in mine)
            return {"error": "That's my own overlay; I won't close it." if overlay else
                    "That's the terminal I'm running in; I won't close it."}
        if len(matched) > 1:
            active = [w for w in matched if w.get("active")]
            if not active:
                self._which = {w["id"] for w in matched}
                return {"which": [w.get("caption") or w["app"] for w in matched],
                        "note": f"{len(matched)} of those are open. Ask Tudor which one (by its title)."}
            matched = active
        target = matched[0]
        try:
            self.activity.forget_done()
            self.kwin.run_once(script_text("close", IDS=[target["id"]]), "appy-close", wait_s=0.3)
            found = self.activity.wait_done("close", timeout=2.0)
        except Exception as exc:
            return {"error": f"Couldn't ask it to close: {type(exc).__name__}."}
        if found == 0:
            return {"error": "That window's gone already."}
        print(f"[apps] closing {target['app']}")
        return {"closing": target["app"],
                "note": "Asked it to close, like clicking its X: if it has unsaved work it asks him first. "
                        "It isn't reopened: to restart it, call apps open next, and don't say it's back "
                        "until that says so."}

    # -- list ---------------------------------------------------------------------------------
    def _list(self) -> dict:
        if not self._watching():
            return {"error": "I can't see the windows: the activity watcher is off."}
        counts: dict[str, int] = {}
        front = None
        for w in self.activity.windows():
            counts[w["app"]] = counts.get(w["app"], 0) + 1
            if w.get("active"):
                front = w["app"]
        names = sorted(counts, key=lambda a: (a != front, a.lower().removeprefix("the ")))
        listed = [a if counts[a] == 1 else f"{a} ({counts[a]} windows)" for a in names]
        return {"open": listed, "in_front": front} if front else {"open": listed}
