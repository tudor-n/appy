"""The 3D printer (a Bambu Lab A1), over the local network.

The printer reports its status over MQTT (TLS, port 8883, user `bblp`, its LAN access code as the
password): `device/<serial>/report`. Its updates are partial, so they're merged into the last full
status (`merge`); `summarize` turns that into the small dict the rest of Appy reads, and
`PrintEvents` into print events (started, paused, finished, failed). What was already said about
a print is kept in `printer_told.json` (`Told`), so a restart doesn't bring old news back.

Read-only, except the light (`ledctrl` on `chamber_light`, Tudor 2026-12-05). No Bambu cloud.
See docs/superpowers/specs/2026-12-05-printer-design.md.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path

STATES = {"IDLE": "idle", "PREPARE": "preparing", "SLICING": "preparing", "RUNNING": "printing",
          "PAUSE": "paused", "FINISH": "finished", "FAILED": "failed"}
BUSY = ("preparing", "printing")
# A FAILED with one of these is a print he stopped himself (the printer's screen or Bambu
# Studio): said nowhere, and the printer counts as idle (Tudor). 0x0300400C = "task canceled"
# (from Bambu's public list; confirm on his A1 in the live check)
CANCEL_CODES = {0x0300400C}
# The common reasons, in plain words (Bambu's public error list); others are a generic line
_ERRORS = {
    **{code: "out of filament" for code in (0x07FF8011, 0x07008011, 0x07018011, 0x07028011,
                                            0x07038011)},
}
GENERIC_ERROR = "the printer reports an error"
TOLD_JOBS = 30


def merge(fields: dict, update: dict) -> dict:
    """The report's `print` object merged into the kept fields (an update has only what changed)."""
    out = dict(fields)
    out.update(update)
    return out


def error_words(code: int, hms: list) -> str | None:
    """Why the printer stopped, in plain words; None for no error."""
    try:
        code = int(code or 0)
    except (TypeError, ValueError):
        code = 0
    if not code:
        return None
    return _ERRORS.get(code, GENERIC_ERROR)


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _light(fields: dict) -> bool | None:
    for node in fields.get("lights_report") or []:
        if isinstance(node, dict) and node.get("node") == "chamber_light":
            return node.get("mode") == "on"
    return None


def summarize(fields: dict | None, told: "Told | None" = None) -> dict:
    """What the rest of Appy reads: state, file, percent, minutes left, layers, error, light, the
    job id, and whether a finish/failure is still news or "what's it for?" was asked."""
    if fields is None:
        return {"state": "off", "file": "", "percent": 0, "minutes_left": 0, "layer": 0,
                "layers": 0, "error": None, "light": None, "job": "", "news": False,
                "asked": False}
    code = _int(fields.get("print_error"))
    state = STATES.get(str(fields.get("gcode_state") or "").upper(), "idle")
    if state == "failed" and code in CANCEL_CODES:
        state = "cancelled"
    job = str(fields.get("task_id") or fields.get("subtask_id") or fields.get("subtask_name") or "")
    error = None if state == "cancelled" else error_words(code, fields.get("hms") or [])
    news = state in ("finished", "failed") and not (told and told.has(job, state))
    return {"state": state, "file": str(fields.get("subtask_name") or ""),
            "percent": _int(fields.get("mc_percent")),
            "minutes_left": _int(fields.get("mc_remaining_time")),
            "layer": _int(fields.get("layer_num")), "layers": _int(fields.get("total_layer_num")),
            "error": error, "light": _light(fields), "job": job, "news": news,
            "asked": bool(told and told.has(job, "asked"))}


class Told:
    """What was already said about each print (started, finished, failed, asked), saved at once,
    for the last TOLD_JOBS prints. An unreadable file is an empty one."""

    def __init__(self, path: Path):
        self._path = Path(path)
        self._lock = threading.Lock()
        try:
            data = json.loads(self._path.read_text())
            self._jobs = {str(k): list(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError, AttributeError):
            self._jobs = {}

    def has(self, job: str, kind: str) -> bool:
        with self._lock:
            return kind in self._jobs.get(job, ())

    def add(self, job: str, kind: str) -> None:
        with self._lock:
            kinds = self._jobs.pop(job, [])  # re-inserted last: the newest job
            if kind not in kinds:
                kinds.append(kind)
            self._jobs[job] = kinds
            while len(self._jobs) > TOLD_JOBS:
                del self._jobs[next(iter(self._jobs))]
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self._jobs))
                os.replace(tmp, self._path)
            except OSError as exc:
                print(f"[printer] couldn't save what was said: {type(exc).__name__}")


@dataclass(frozen=True)
class Event:
    kind: str            # started, paused, finished, failed
    job: str
    file: str
    minutes_left: int
    reason: str | None


class PrintEvents:
    """Print events from successive summaries. The first summary is a baseline (Appy just
    started or reconnected): only a finish or failure nobody was told about is news then. Going
    off (power cut, Wi-Fi) makes no event and doesn't forget the job, so a reconnect to the same
    running print is no new start. A cancel says nothing."""

    def __init__(self, told: Told):
        self._told = told
        self._state: str | None = None
        self._job: str | None = None

    def update(self, summary: dict) -> list[Event]:
        state, job = summary["state"], summary["job"]
        if state == "off":
            return []
        first, prev_state, prev_job = self._state is None, self._state, self._job
        self._state, self._job = state, job

        def event(kind: str) -> Event:
            reason = summary["error"] if kind in ("paused", "failed") else None
            return Event(kind, job, summary["file"], summary["minutes_left"], reason)

        if state in ("finished", "failed"):
            same = not first and prev_state == state and prev_job == job
            return [] if same or self._told.has(job, state) else [event(state)]
        if first:
            return []
        if state in BUSY:
            running_before = prev_job == job and prev_state in (*BUSY, "paused")
            if running_before or self._told.has(job, "started"):
                return []
            return [event("started")]
        if state == "paused" and not (prev_state == "paused" and prev_job == job):
            return [event("paused")]
        return []
