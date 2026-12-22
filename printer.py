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
import re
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


# Objects in the report merged key by key rather than replaced: an update that only moves
# `ams.tray_now` keeps the trays. Everything else (vt_tray included: an id-only vt_tray after a
# spool was loaded means it's gone) is replaced whole, lists too.
MERGED = ("ams",)


def merge(fields: dict, update: dict) -> dict:
    """The report's `print` object merged into the kept fields (an update has only what changed)."""
    out = dict(fields)
    for key, value in update.items():
        if key in MERGED and isinstance(value, dict) and isinstance(out.get(key), dict):
            value = {**out[key], **value}
        out[key] = value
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


def _job(fields: dict) -> str:
    """The print's id. A print started on the printer itself (SD card, its screen) has task_id
    "0" (final review): then its file and when it started, so two prints of one file are two."""
    for key in ("task_id", "subtask_id"):
        value = str(fields.get(key) or "").strip()
        if value and value != "0":
            return value
    name, start = str(fields.get("subtask_name") or ""), str(fields.get("gcode_start_time") or "")
    return f"{name}@{start}" if name and start.strip("0") else name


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
    job = _job(fields)
    error = None if state == "cancelled" else error_words(code, fields.get("hms") or [])
    news = state in ("finished", "failed") and not (told and told.has(job, state))
    return {"state": state, "file": str(fields.get("subtask_name") or ""),
            "percent": _int(fields.get("mc_percent")),
            "minutes_left": _int(fields.get("mc_remaining_time")),
            "layer": _int(fields.get("layer_num")), "layers": _int(fields.get("total_layer_num")),
            "error": error, "light": _light(fields), "job": job, "news": news,
            "asked": bool(told and told.has(job, "asked"))}


SPEEDS = {1: "silent", 2: "standard", 3: "sport", 4: "ludicrous"}
_PLATE = re.compile(r"(?:^|/)plate_(\d+)\.gcode$", re.IGNORECASE)  # the file's own name
EXTERNAL_TRAY = 254  # ams.tray_now for the spool on the A1's side holder (vt_tray)
# Above it (the example reports show 255) is taken to mean nothing is loaded: an assumption, the
# report's documentation doesn't say
HOT = ("preparing", "printing", "paused")  # the temperatures go on the card only then
TEMP_STEP = 5  # the live readings to the nearest 5 °C: a jitter doesn't change the card


def _num(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None  # not NaN


def _tray(fields: dict) -> tuple[dict | None, bool]:
    """The spool the printer is feeding from, and whether it's the external one: the AMS tray
    `ams.tray_now` names (AMS unit tray_now // 4, slot tray_now % 4), the external spool for 254,
    or with no AMS at all the external spool when it has filament set. None when it isn't known."""
    ams = fields.get("ams") if isinstance(fields.get("ams"), dict) else {}
    external = fields.get("vt_tray") if isinstance(fields.get("vt_tray"), dict) else None
    try:
        now = int(ams.get("tray_now"))
    except (TypeError, ValueError):
        now = None
    units = [u for u in ams.get("ams") or [] if isinstance(u, dict)]
    if now == EXTERNAL_TRAY or (now is None and not units):
        return external, True
    if now is None or not 0 <= now < EXTERNAL_TRAY:
        return None, False
    unit = next((u for u in units if str(u.get("id")) == str(now // 4)), None)
    trays = unit.get("tray") if unit else None
    return next((t for t in trays or [] if isinstance(t, dict) and str(t.get("id")) == str(now % 4)),
                None), False


def _filament(tray: dict | None, external: bool = False) -> dict | None:
    """{type, name, color, remain} of a spool; None for an empty or unknown one. `color` is the
    report's RRGGBBAA as #rrggbb (no colour names: the report has none); `remain` is the
    percent left the AMS reads off a Bambu spool's tag. Assumed, not documented: -1 (or anything
    outside 0-100) means it couldn't; and the external spool never has one (the side holder
    reads no tag, and its report says 0), so it's None there."""
    if not tray or not str(tray.get("tray_type") or "").strip():
        return None
    color = str(tray.get("tray_color") or "")
    color = f"#{color[:6].lower()}" if re.fullmatch(r"[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?", color) else None
    remain = _num(tray.get("remain"))
    return {"type": str(tray["tray_type"]).strip(),
            "name": str(tray.get("tray_sub_brands") or "").strip() or None,
            "color": color, "remain": (int(remain) if remain is not None and 0 <= remain <= 100
                                       and not external else None)}


def detail(fields: dict | None) -> dict:
    """What else the report says, for the Lab Hub's Model screen: the plate (only when the gcode
    file's name has it, as Bambu Studio's Metadata/plate_N.gcode does), the nozzle's diameter,
    the filament it's feeding, the temperatures (only while a print is on: the targets as set,
    the readings to the nearest TEMP_STEP, so the card doesn't change every few seconds while
    it heats or cools), the speed level, and when the print started (`gcode_start_time`, taken
    as epoch seconds; it stays after the print ends). The slicer's settings (layer height,
    walls, infill, supports, weight, the total estimate) and the head's position aren't in the
    report: they're in the sliced 3MF."""
    keys = ("plate", "nozzle_mm", "filament", "temps", "speed", "started_at")
    if not fields:
        return dict.fromkeys(keys)
    plate = _PLATE.search(str(fields.get("gcode_file") or ""))
    nozzle = _num(fields.get("nozzle_diameter"))
    temps = {k: round(v / step) * step if (v := _num(fields.get(raw))) is not None else None
             for k, raw, step in (("nozzle", "nozzle_temper", TEMP_STEP),
                                  ("nozzle_target", "nozzle_target_temper", 1),
                                  ("bed", "bed_temper", TEMP_STEP),
                                  ("bed_target", "bed_target_temper", 1))}
    hot = STATES.get(str(fields.get("gcode_state") or "").upper()) in HOT
    started = _int(fields.get("gcode_start_time"))
    return {"plate": int(plate.group(1)) if plate else None,
            "nozzle_mm": nozzle if nozzle and nozzle > 0 else None,
            "filament": _filament(*_tray(fields)),
            "temps": temps if hot and any(v is not None for v in temps.values()) else None,
            "speed": SPEEDS.get(_int(fields.get("spd_lvl"))),
            "started_at": started if started > 0 else None}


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
            self._save()

    def _save(self) -> None:  # call with self._lock held
        while len(self._jobs) > TOLD_JOBS:
            del self._jobs[next(iter(self._jobs))]
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._jobs))
            os.replace(tmp, self._path)
        except OSError as exc:
            print(f"[printer] couldn't save what was said: {type(exc).__name__}")

    def export(self) -> dict[str, list[str]]:
        """For the other Appy (handover.py)."""
        with self._lock:
            return {job: list(kinds) for job, kinds in self._jobs.items()}

    def merge(self, jobs: dict) -> list[tuple[str, str]]:
        """What the other Appy told is told here too; the (job, kind) pairs that were new."""
        new = []
        with self._lock:
            for job, kinds in jobs.items():
                for kind in kinds:
                    if isinstance(kind, str) and kind not in self._jobs.get(job, ()):
                        self._jobs.setdefault(job, []).append(kind)
                        new.append((job, kind))
            if new:
                self._save()
        return new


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
    running print is no new start. A cancel says nothing.

    A new job while the printer still shows the last print's finish or failure is the next print
    starting (the A1 sends the new id before the new state; 2026-12-19): no event, and no news
    (`carried`), or the real finish would count as told and go unsaid. The cost: a print that
    starts and ends entirely while Appy is off the network isn't said."""

    def __init__(self, told: Told):
        self._told = told
        self._state: str | None = None
        self._job: str | None = None
        self.carried = False  # the finish/failure shown is the last print's, under the next id

    def update(self, summary: dict) -> list[Event]:
        state, job = summary["state"], summary["job"]
        if state == "off":
            return []
        first, prev_state, prev_job = self._state is None, self._state, self._job
        self._state, self._job = state, job
        ended = ("finished", "failed", "cancelled")
        if state not in ended:
            self.carried = False
        elif not first and prev_state in ended and prev_job != job:
            self.carried = True
        if self.carried:
            return []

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


PORT = 8883
KEEPALIVE_S = 30
RETRY_S = 30          # paho retries the connection, backing off up to this


def _topic(serial: str, kind: str) -> str:
    return f"device/{serial}/{kind}"


class Printer:
    """One MQTT connection to the printer, in paho's background thread. Reading the summary
    never waits on the network; a broken connection only makes the printer "off"."""

    def __init__(self, ip: str, serial: str, code: str, told: Told, client_factory=None,
                 wait_s: float = 5.0, client_id: str = "appy"):
        self.ip, self.serial, self.told = ip, serial, told
        self._code = code                    # never printed, never in a schema or a summary
        self._factory, self._wait_s = client_factory, wait_s
        self._client_id = client_id          # two clients with one id throw each other off
        self._client = None
        self._fields: dict | None = None     # None: off (not connected yet, or gone)
        self._events = PrintEvents(told)
        self._changed = threading.Condition()
        self._gone_said = True               # "gone" is said once per drop (not before the first)
        self.on_event = None                 # main.py: PrinterNews.event, called from paho's thread

    @classmethod
    def from_env(cls, env=os.environ, data: Path | None = None,
                 client_id: str = "appy") -> "Printer | None":
        ip, serial, code = (env.get(k, "").strip() for k in
                            ("PRINTER_IP", "PRINTER_SERIAL", "PRINTER_ACCESS_CODE"))
        if not (ip and serial and code):
            print("[printer] off (PRINTER_IP / PRINTER_SERIAL / PRINTER_ACCESS_CODE not set)")
            return None
        data = data or Path.home() / ".local/share/appy"
        return cls(ip, serial, code, Told(data / "printer_told.json"), client_id=client_id)

    # the connection

    def start(self) -> None:
        try:
            self._client = (self._factory or self._paho)()
            self._client.connect_async(self.ip, PORT, keepalive=KEEPALIVE_S)
            self._client.loop_start()
        except Exception as exc:  # only the type: a message could carry the access code
            print(f"[printer] can't connect: {type(exc).__name__}")
            self._client = None

    def stop(self) -> None:
        if self._client is not None:
            try:
                self._client.disconnect()
                self._client.loop_stop()
            except Exception:
                pass

    def _paho(self):
        import ssl

        import paho.mqtt.client as mqtt
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self._client_id)
        client.username_pw_set("bblp", self._code)
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # the printer's own cert
        client.tls_set_context(ctx)
        client.reconnect_delay_set(1, RETRY_S)
        client.on_connect = lambda c, u, flags, rc, props=None: self._on_connect(not rc.is_failure)
        client.on_disconnect = lambda *args: self._on_disconnect()
        client.on_message = lambda c, u, msg: self._on_message(msg.payload)
        return client

    def _on_connect(self, ok: bool) -> None:
        if not ok:
            print("[printer] the printer refused the connection (access code?)")
            return
        print(f"[printer] connected ({self.ip})")
        self._gone_said = False
        self._client.subscribe(_topic(self.serial, "report"))
        self._send({"pushing": {"sequence_id": "0", "command": "pushall"}})

    def _on_disconnect(self) -> None:
        with self._changed:
            self._fields = None
            self._changed.notify_all()
        if not self._gone_said:
            self._gone_said = True
            print(f"[printer] gone (retrying, up to every {RETRY_S} s)")

    def _on_message(self, payload: bytes) -> None:
        try:
            data = json.loads(payload)
        except (ValueError, TypeError):
            return
        if isinstance(data, dict):
            self._on_report(data)

    def _on_report(self, data: dict) -> None:
        update = data.get("print")
        if not isinstance(update, dict):
            return
        with self._changed:
            self._fields = merge(self._fields or {}, update)
            # only once the full status is in: a partial update first would be a false baseline
            ready = "gcode_state" in self._fields
            summary = summarize(self._fields, self.told) if ready else None
            events = self._events.update(summary) if ready else []
            self._changed.notify_all()
        for event in events:
            if self.on_event is not None:
                try:
                    self.on_event(event)
                except Exception as exc:
                    print(f"[printer] event: {type(exc).__name__}: {exc}")

    def _send(self, message: dict) -> None:
        self._client.publish(_topic(self.serial, "request"), json.dumps(message))

    # what the rest of Appy reads

    def summary(self) -> dict:
        with self._changed:
            ready = self._fields is not None and "gcode_state" in self._fields
            summary = summarize(self._fields if ready else None, self.told)
            if ready and self._events.carried:  # the next print starting: no finish to tell
                summary["news"] = False
            return summary

    def detail(self) -> dict:
        """detail() of the last full status (all None while the printer is off)."""
        with self._changed:
            ready = self._fields is not None and "gcode_state" in self._fields
            return detail(self._fields if ready else None)

    def status_json(self) -> str:
        status = {k: v for k, v in self.summary().items() if k not in ("job", "news", "asked")}
        if status["state"] == "off":
            status = {"state": "off", "note": "the printer is off or unreachable"}
        return json.dumps(status, separators=(",", ":"))

    def light(self, on) -> str:
        if isinstance(on, str):
            on = on.strip().lower() in ("true", "on", "1", "yes")
        on = bool(on)
        if self.summary()["state"] == "off" or self._client is None:
            return json.dumps({"error": "the printer is off or unreachable"})
        self._send({"system": {"sequence_id": "1", "command": "ledctrl",
                               "led_node": "chamber_light", "led_mode": "on" if on else "off",
                               "led_on_time": 500, "led_off_time": 500, "loop_times": 0,
                               "interval_time": 0}})
        self._send({"pushing": {"sequence_id": "0", "command": "pushall"}})  # report it back
        with self._changed:
            confirmed = self._changed.wait_for(
                lambda: self._fields is not None and _light(self._fields) is on, self._wait_s)
        if not confirmed:
            return json.dumps({"error": "the printer didn't confirm the light"})
        return json.dumps({"light": "on" if on else "off"})

    def schemas(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "printer_status",
                    "description": (
                        "Check the 3D printer (the Bambu A1): idle, printing, paused, finished, "
                        "failed or off; the file it's printing, percent done, minutes left, "
                        "layer, any error, and its light. Call it every time you're asked about "
                        "the printer or a print, since earlier readings are out of date."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "printer_light",
                    "description": (
                        "Turn the 3D printer's own light (on its print head) on or off. It's "
                        "not the lamp (a power strip outlet) and not the LED strip. Nothing "
                        "changes unless you call this, so never say the printer's light changed "
                        "without calling it. Returns the light's new state."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {"on": {"type": "boolean",
                                              "description": "true = on, false = off"}},
                        "required": ["on"],
                    },
                },
            },
        ]
