"""Standalone mock backend for UI work: no audio stack or LLM needed.

Serves the same WebSocket on :8001 as main.py. Replies come from APPY_LLM_URL (any
OpenAI-compatible chat endpoint) if set, otherwise from canned keyword responses.
Run: .venv/bin/python dev/mock_backend.py [--memory] [--busy]
`--memory` also sends three sample memory proposals and the auto-approve setting, and
answers the review panel's buttons and the pill's auto-approve toggle.
`--busy` holds the "thinking" status, which keeps the chat (and the memory panel) open.
`--demo` replays a short made-up conversation on connect (bubbles, status pills, a
weather card, a now-playing card, a memory pill and a part-filled compact ring), for
looking at the UI. MOCK_MUSIC=paused shows the now-playing card paused.
`--desk` plays the desk card on connect: the to-do list (with a weather card beside it),
the projects, a project's spec and tasks, a few desk pills, then closes it and opens the to-do list again to click
around in. It answers the card's clicks (tick, un-tick, open a project or tab, a pill's
Undo) and prints every desk_* event the overlay sends.
`--shots` opens the screenshots card on connect: 7 sample images made in a temp dir (one
per source, one 4000x1200) and their thumbnails, plus one whose file is deleted. Typed
"open" / "close" send `screenshots` / `screenshots_close`, "new" puts a new one on top;
6 s after connect (MOCK_SHOTS_REFRESH) the list comes again with a new one on top (a
refresh mid-drag). It
prints every screenshot_* event and answers `screenshot_send` with `screenshot_sent`.
MOCK_SHOTS=120 sends 120 items (the 7 images cycled); MOCK_SHOTS_FAIL=1 answers with an
error; MOCK_SHOTS_SILENT=1 doesn't answer (the card says "Appy didn't answer").
`--light` says the desktop behind him is light, so his colours turn over (theme.rs).
MOCK_PORT picks the port (default 8001); pair it with the overlay's APPY_WS_URL.
"""
import asyncio
import atexit
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.request
from typing import List, Dict

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
import uvicorn

app = FastAPI()

EXPRESSIONS = [
    "neutral",
    "happy",
    "excited",
    "curious",
    "surprised",
    "focused",
    "skeptical",
    "irritated",
]

SYSTEM_PROMPT = f"""You are Appy, a minimalist, witty desktop companion living on the user's screen.
Keep replies concise, conversational, and natural (1-3 short sentences unless asked for detail).

You MUST respond with valid JSON ONLY in this exact format:
{{"text": "your reply here", "expression": "one_of_the_choices"}}

Choose the single best expression for your reply from:
- "neutral": calm, matter-of-fact, everyday answers
- "happy": warm, friendly, helpful, reassuring
- "excited": enthusiastic, celebratory, great news
- "curious": asking a question, wondering, exploring an idea
- "surprised": unexpected info, sudden realization, playful shock
- "focused": technical, analytical, debugging, serious work
- "skeptical": teasing doubt, questioning a claim, dry humor
- "irritated": mildly annoyed, unimpressed, "really? again?"
"""

LLM_URL = os.getenv("APPY_LLM_URL", "")  # e.g. http://localhost:11434/v1/chat/completions
LLM_MODEL = os.getenv("APPY_LLM_MODEL", "llama3.2")
LLM_API_KEY = os.getenv("APPY_LLM_API_KEY", "")


def call_llm_sync(history: List[Dict[str, str]]) -> Dict[str, str]:
    """Calls an OpenAI-compatible endpoint (Ollama, vLLM, OpenAI) if configured."""
    payload = {
        "model": LLM_MODEL,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *history],
        "response_format": {"type": "json_object"},
        "temperature": 0.7,
    }
    headers = {"Content-Type": "application/json"}
    if LLM_API_KEY:
        headers["Authorization"] = f"Bearer {LLM_API_KEY}"

    req = urllib.request.Request(
        LLM_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        raw = json.loads(resp.read().decode("utf-8"))

    content = raw["choices"][0]["message"]["content"]
    parsed = json.loads(content)
    expr = parsed.get("expression", "neutral")
    if expr not in EXPRESSIONS:
        expr = "neutral"
    return {"text": str(parsed.get("text", "")).strip(), "expression": expr}


def fallback_reply(user_text: str) -> Dict[str, str]:
    """Built-in local responder when no external LLM URL is configured."""
    low = user_text.lower()
    if any(w in low for w in ["awesome", "woohoo", "yay", "excited", "win", "finally"]):
        return {"text": "That's huge! Ready whenever you want to keep rolling.", "expression": "excited"}
    if any(w in low for w in ["what", "whoa", "really", "wait", "no way", "!"]):
        return {"text": "Wait, seriously? Tell me more about that.", "expression": "surprised"}
    if "?" in low or any(w in low for w in ["why", "how", "wonder"]):
        return {"text": "Good question — want me to dig into it with you?", "expression": "curious"}
    if any(w in low for w in ["bug", "code", "rust", "fix", "error", "compile"]):
        return {"text": "Locked in. Drop the error or file and we'll trace it.", "expression": "focused"}
    if any(w in low for w in ["sure", "trust me", "maybe", "doubt", "hmm"]):
        return {"text": "Hmm... I'm gonna need to see that to believe it.", "expression": "skeptical"}
    if any(w in low for w in ["hi", "hello", "hey", "thanks", "nice", "good"]):
        return {"text": "Hey! Good to see you — what are we working on?", "expression": "happy"}
    return {"text": f"Got it: \"{user_text}\". Backend is live and listening.", "expression": "neutral"}


MEMORY_DEMO = "--memory" in sys.argv
SAMPLE_PROPOSALS = [
    {"slug": "mark-i-suit", "title": "Mark I suit", "summary": "Added the helmet HUD hardware.",
     "before": "# Mark I suit\n> Iron Man style arm exoskeleton\n- BLDC motors with 50:1 harmonic drives.\n"
               "- An STM32 runs the joint loops at 1 kHz.\n",
     "after": "# Mark I suit\n> Iron Man style arm exoskeleton\n- BLDC motors with 50:1 harmonic drives.\n"
              "- An STM32 runs the joint loops at 1 kHz.\n- The helmet HUD runs on a Raspberry Pi Zero 2 W.\n"},
    {"slug": "bench", "title": "Bench", "summary": "Replaced the Riden PSU with a Korad.",
     "before": "# Bench\n> Lab bench gear\n- The PSU is a Riden RD6024.\n- The scope is a Rigol DS1054Z.\n",
     "after": "# Bench\n> Lab bench gear\n- The PSU is a Korad KA3005P.\n- The scope is a Rigol DS1054Z.\n"},
    {"slug": "watering-bot", "title": "Watering bot",
     "summary": "New note: Tudor's plant watering robot.",
     "before": "",
     "after": "# Watering bot\n> Tudor's automatic plant watering robot\n"
              "- An ESP32 runs the watering bot.\n"
              "- Capacitive soil moisture sensors read each pot.\n"
              "- A 12 V peristaltic pump waters a pot when its moisture drops below 30%.\n"
              "- Readings are logged over MQTT to the Mac mini.\n"
              "- The pump is driven through a logic-level MOSFET with a flyback diode.\n"
              "- Each pot has its own solenoid valve on a shared manifold.\n"
              "- The tank holds 5 litres and has a float switch for low water.\n"
              "- Firmware updates go over the air.\n"
              "- A small OLED shows the last watering time per pot.\n"},
]
AUTO_APPROVE = [False]


def facts(item: dict) -> dict:
    """What a change added and removed, as the real backend sends it."""
    old = [l[2:] for l in item["before"].splitlines() if l.startswith("- ")]
    new = [l[2:] for l in item["after"].splitlines() if l.startswith("- ")]
    return {"facts": [l for l in new if l not in old], "dropped": [l for l in old if l not in new]}


async def memory_demo(ws: WebSocket, data: dict, items: list) -> None:
    """Answer the review card like the real backend would (without a memory service)."""
    if data.get("type") == "memory_auto_approve":
        AUTO_APPROVE[0] = bool(data.get("on"))
        await ws.send_json({"type": "memory_settings", "auto_approve": AUTO_APPROVE[0]})
        if AUTO_APPROVE[0]:  # like the Mac: what's waiting is approved too
            for item in list(items):
                items.remove(item)
                await ws.send_json({"type": "memory_committed", "kind": "auto",
                                    "summary": item["summary"], **facts(item)})
            await ws.send_json({"type": "memory_proposals", "items": items})
        return
    if data.get("type") == "memory_undo":
        await ws.send_json({"type": "memory_committed", "kind": "undo", "summary": "memory: the last change"})
        return
    slug, decision = data.get("slug"), data.get("decision")
    item = next((i for i in items if i["slug"] == slug), None)
    if not item:
        return
    if decision == "edit" and not str(data.get("text", "")).startswith("# "):
        item["error"] = "edit rejected: lost the title line"
    else:
        items.remove(item)
        if decision in ("accept", "edit"):
            kind = "approved" if decision == "accept" else "edited"
            await ws.send_json({"type": "memory_committed", "kind": kind,
                                "summary": item["summary"], **facts(item)})
    await ws.send_json({"type": "memory_proposals", "items": items})


# --shots: a made-up screenshots library, answered like screenshots/panel.py would
SHOTS_DEMO = "--shots" in sys.argv
SHOT_LABELS = {"mine": "Screenshot", "look": "Appy", "whiteboard": "Whiteboard",
               "smartboard": "Smartboard"}


class MockShots:
    """Sample images in a temp dir; `items()` is the panel's list, newest first."""

    # (source, title, width, height, colour BGR)
    SAMPLES = [
        ("mine", "bracket-v3 CAD", 1920, 1080, (200, 120, 40)),
        ("look", "the soldering station", 1280, 720, (60, 160, 60)),
        ("whiteboard", "Whiteboard photo", 1600, 1200, (240, 240, 240)),
        ("smartboard", "Smartboard page", 1920, 1080, (40, 40, 40)),
        ("mine", "panorama of the bench", 4000, 1200, (30, 90, 200)),
        ("mine", "gear ratios", 800, 1400, (150, 60, 150)),
        ("look", "the arm's gripper", 1024, 768, (20, 180, 200)),
    ]

    def __init__(self):
        import cv2  # only --shots needs OpenCV
        import numpy as np

        self.cv2, self.np = cv2, np
        # one temp dir for the whole process (every connection shares it), gone at exit
        self.dir = tempfile.mkdtemp(prefix="appy-mock-shots-")
        # (uvicorn ends a SIGTERM by re-raising it, which skips atexit: clean up at the
        # server's shutdown too)
        atexit.register(shutil.rmtree, self.dir, ignore_errors=True)
        app.router.on_shutdown.append(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.images = [self._make(i, *sample) for i, sample in enumerate(self.SAMPLES)]
        # one whose file (and thumbnail) were deleted since the list was made
        gone = self._make(99, "mine", "deleted since", 640, 480, (0, 0, 255))
        os.remove(gone["path"])
        os.remove(gone["thumb"])
        self.gone = gone
        self.extra = 0
        self.selected = None
        print(f"[shots] sample images in {self.dir}")

    def _make(self, n: int, source: str, title: str, w: int, h: int, colour) -> dict:
        cv2, np = self.cv2, self.np
        img = np.full((h, w, 3), colour, np.uint8)
        cv2.circle(img, (w // 3, h // 2), min(w, h) // 4, (255 - colour[0], 200, colour[2]), -1)
        cv2.rectangle(img, (w // 2, h // 5), (w - w // 8, h - h // 5), (255, 255, 255), max(4, w // 200))
        cv2.putText(img, f"{n}", (w // 2 + 20, h // 2), cv2.FONT_HERSHEY_SIMPLEX, min(w, h) / 200,
                    (0, 0, 0), max(2, w // 300))
        path = os.path.join(self.dir, f"shot-{n}.png")
        cv2.imwrite(path, img)
        scale = 256 / max(w, h)
        thumb = os.path.join(self.dir, f"shot-{n}.thumb.jpg")
        cv2.imwrite(thumb, cv2.resize(img, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA))
        return {"source": source, "title": title, "path": path, "thumb": thumb}

    def items(self) -> list:
        count = int(os.getenv("MOCK_SHOTS", "8"))
        now = int(time.time())
        base = [*self.images, self.gone]
        out = []
        for i in range(self.extra):  # the newest ones on top
            image = base[i % len(self.images)]
            out.append({**image, "title": f"new one {self.extra - i}", "source": "smartboard"})
        for i in range(max(count, 0)):
            out.append(dict(base[i % len(base)]))
        listed = []
        for i, item in enumerate(out):
            listed.append({
                "id": f"m-{len(out) - i:04d}",
                "source": item["source"],
                "label": SHOT_LABELS[item["source"]],
                "title": item["title"],
                "at": now - i * 7 * 3600,  # today, then the days before
                "path": item["path"],
                "thumb": item["thumb"],
            })
        return listed

    async def show(self, ws: WebSocket) -> None:
        await ws.send_json({"type": "screenshots", "items": self.items(), "selected": self.selected})

    async def refresh_later(self, ws: WebSocket) -> None:
        await asyncio.sleep(float(os.getenv("MOCK_SHOTS_REFRESH", "6")))
        self.extra += 1
        print("[shots] -> a new one on top")
        await self.show(ws)

    async def received(self, ws: WebSocket, data: dict) -> None:
        kind = data.get("type")
        if kind == "screenshot_select":
            self.selected = data.get("id")
        elif kind == "screenshots_closed":
            self.selected = None
        elif kind == "screenshot_send":
            if os.getenv("MOCK_SHOTS_SILENT"):
                return
            await asyncio.sleep(0.4)
            error = "The tablet isn't set up." if os.getenv("MOCK_SHOTS_FAIL") else None
            await ws.send_json({"type": "screenshot_sent", "id": data.get("id"),
                                "to": data.get("to"), "error": error})


_SHOTS: list = []


def mock_shots() -> MockShots:
    """The process's one sample library (made on the first connection)."""
    if not _SHOTS:
        _SHOTS.append(MockShots())
    return _SHOTS[0]


# --desk: a made-up desk, answered like desk_view.py would
DESK_DEMO = "--desk" in sys.argv
DESK_ITEMS = [
    {"id": "r-1a2b", "text": "Call the dentist", "kind": "reminder", "label": "10:00", "prio": "normal", "overdue": False, "project": None},
    {"id": "t-3c4d", "text": "Order 2 servos", "kind": "task", "label": "Fri", "prio": "high", "overdue": False, "project": "dummy"},
    {"id": "t-5e6f", "text": "Reprint wrist sleeve", "kind": "task", "label": "", "prio": "normal", "overdue": False, "project": "dummy"},
    {"id": "t-7a8b", "text": "Networks homework", "kind": "task", "label": "Mon", "prio": "normal", "overdue": True, "project": None},
    {"id": "t-9c0d", "text": "Try bigger wheels on the rover chassis", "kind": "task", "label": "", "prio": "low", "overdue": False, "project": "fifi"},
    {"id": "t-1e2f", "text": "Flash the new ESP32 firmware", "kind": "task", "label": "Dec 9", "prio": "normal", "overdue": False, "project": "dummy"},
    {"id": "t-3a4b", "text": "Buy kapton tape", "kind": "task", "label": "", "prio": "normal", "overdue": False, "project": None},
    {"id": "t-5c6d", "text": "Back up the NAS", "kind": "task", "label": "", "prio": "low", "overdue": False, "project": "workbench"},
    {"id": "t-7e8f", "text": "Tighten the gripper's finger screws", "kind": "task", "label": "", "prio": "normal", "overdue": False, "project": "dummy"},
    {"id": "t-9a0b", "text": "Label the drawer of resistors", "kind": "task", "label": "", "prio": "low", "overdue": False, "project": "workbench"},
    {"id": "r-1c2d", "text": "Pick up the parcel", "kind": "reminder", "label": "Sat", "prio": "normal", "overdue": False, "project": None},
    {"id": "t-3e4f", "text": "Calibrate the bed again", "kind": "task", "label": "", "prio": "normal", "overdue": False, "project": "workbench"},
]
DESK_ABOUT = {"dummy": "A desk robot arm that hands me tools and holds parts while I solder. "
                       "Voice-driven, ESP32 brain, printed in PETG."}
DESK_TITLES = {"dummy": "Dummy", "fifi": "Fifi", "workbench": "Workbench", "appy": "Appy"}
DESK_SPEC = [
    {"name": "Hardware", "lines": [{"key": "Wrist servo", "value": "MG996R"},
                                   {"key": "Controller", "value": "ESP32-S3"},
                                   {"key": "Power", "value": "6 V 5 A buck from a 3S pack, with a "
                                                            "separate 5 V rail for the logic"},
                                   {"key": "", "value": "Gripper printed in PETG"}]},
    {"name": "Software", "lines": [{"key": "Version", "value": "v0.9"},
                                   {"key": "Wake word", "value": "Dummy"}]},
]
DESK_JOURNAL = [{"date": "2026-12-03", "entries": ["Wired the wrist servo; it jitters under load.",
                                                   "Tried a 470 uF cap on the servo rail: better."]},
                {"date": "2026-12-01", "entries": ["Printed the new gripper fingers."]}]
DESK_NOTES = [{"date": "2026-12-02", "text": "The MG996R stalls at about 2.5 A."},
              {"date": "2026-11-28", "text": "Order spare horns with the next servos."}]


class MockDesk:
    def __init__(self):
        self.open = {i["id"]: dict(i) for i in DESK_ITEMS}
        self.done: dict = {}
        self.commits = 0
        self.view: dict = {}

    def _commit(self) -> str:
        self.commits += 1
        return f"d{self.commits:03d}"

    def _items(self, project=None) -> list:
        items = [i for i in self.open.values() if project is None or i["project"] == project]
        mixed = len({i["project"] for i in items}) > 1
        return [{**i, "project": DESK_TITLES.get(i["project"]) if mixed and i["project"] else None}
                for i in items]

    def added(self, id: str, text: str, slug: str) -> dict:
        self.open[id] = {"id": id, "text": text, "kind": "task", "label": "", "prio": "normal",
                         "overdue": False, "project": slug}
        return self.project(slug, "tasks")

    def removed(self, id: str, slug: str) -> dict:
        self.open.pop(id, None)
        return self.project(slug, "tasks")

    def agenda(self) -> dict:
        items = self._items()
        return {"type": "widget", "widget": "desk", "view": "agenda", "title": "TO DO",
                "items": items[:100], "more": max(0, len(items) - 100)}

    def projects(self) -> dict:
        today = ["2026-12-03", "2026-12-01", "2026-11-26", "2026-11-12"]
        return {"type": "widget", "widget": "desk", "view": "projects", "projects": [
            {"slug": slug, "title": title, "open": len(self._items(slug)), "changed": day}
            for (slug, title), day in zip(DESK_TITLES.items(), today)]}

    def project(self, slug: str, part: str = "overview") -> dict:
        card = {"type": "widget", "widget": "desk", "view": "project", "slug": slug,
                "title": DESK_TITLES.get(slug, slug), "part": part}
        if part == "overview":  # as desk_view.py makes it
            items = self._items(slug)
            facts = [l for s in (DESK_SPEC if slug == "dummy" else []) for l in s["lines"]][:4]
            days = DESK_JOURNAL[:1] if slug == "dummy" else []
            card.update(about=DESK_ABOUT.get(slug, ""),
                        sections=[{"name": "", "lines": facts}] if facts else [],
                        items=items[:3], more=max(0, len(items) - 3), open=len(items),
                        changed="2026-12-03" if slug == "dummy" else "",
                        days=[{"date": d["date"], "entries": d["entries"][-2:]} for d in days])
        elif part == "tasks":
            card.update(items=self._items(slug), more=0)
        elif part == "journal":
            card["days"] = DESK_JOURNAL if slug == "dummy" else []
        elif part == "notes":
            card["lines"] = DESK_NOTES if slug == "dummy" else []
        else:
            card["sections"] = DESK_SPEC if slug == "dummy" else []
        return card

    async def show(self, ws: WebSocket, card: dict) -> None:
        self.view = card
        await ws.send_json(card)

    async def resend(self, ws: WebSocket) -> None:
        if not self.view:
            return
        if self.view["view"] == "agenda":
            await self.show(ws, self.agenda())
        elif self.view["view"] == "projects":
            await self.show(ws, self.projects())
        elif self.view["view"] == "project":
            await self.show(ws, self.project(self.view["slug"], self.view["part"]))

    async def clicked(self, ws: WebSocket, data: dict) -> None:
        kind = data["type"]
        if kind == "desk_open":
            await self.show(ws, self.project(data["slug"], data.get("part") or "overview"))
            return
        if kind == "desk_projects":
            await self.show(ws, self.projects())
            return
        if kind == "desk_undo":
            await ws.send_json({"type": "desk_committed", "kind": "undo",
                                "summary": "Undid: the last change", "commit": self._commit()})
            return
        id = data.get("id", "")
        if kind == "desk_done" and id in self.open:
            item = self.open.pop(id)
            self.done[id] = item
            summary = f"Done: {item['text']}"
        elif kind == "desk_undone" and id in self.done:
            item = self.done.pop(id)
            self.open[id] = item
            summary = f"Not done: {item['text']}"
        else:
            await ws.send_json({"type": "desk_error", "text": f"No item {id}"})
            return
        await ws.send_json({"type": "desk_committed", "kind": kind.removeprefix("desk_"),
                            "summary": summary, "commit": self._commit(), "what": "task",
                            "detail": item["text"]})
        # like the real backend, which re-sends the card after the Mac answers (in the
        # background, so clicks in the meantime still arrive)
        asyncio.create_task(self.resend_later(ws))

    async def resend_later(self, ws: WebSocket) -> None:
        await asyncio.sleep(float(os.getenv("MOCK_DESK_DELAY", "0.4")))
        await self.resend(ws)


async def play_desk(ws: WebSocket, desk: MockDesk) -> None:
    await asyncio.sleep(0.8)
    steps = [
        (desk.agenda(), 1.5),
        # a weather card beside it: the desk card moves a column further out
        ({"type": "widget", "widget": "weather", "city": "Sibiu", "temp_c": 4.0,
          "condition": "cloudy", "icon": "cloudy"}, 2.5),
        (desk.projects(), 3.5),
        (desk.project("dummy"), 3.5),
        (desk.project("dummy", "tasks"), 3.0),
        # refreshes of the same view: a task filed (it unfolds in), one gone (folds away)
        (lambda: desk.added("t-9e9e", "Order more PETG", "dummy"), 2.0),
        (lambda: desk.removed("t-5e6f", "dummy"), 2.5),
        ({"type": "desk_committed", "kind": "add", "summary": "Filed under General",
          "commit": desk._commit(), "what": "task", "detail": "buy kapton tape"}, 1.0),
        ({"type": "desk_committed", "kind": "change", "summary": "Changed: order 2 servos (due Fri)",
          "commit": desk._commit(), "what": "task", "detail": "order 2 servos · due Fri"}, 5.0),
        # past the burst window: a pill of its own, that made a project
        ({"type": "desk_committed", "kind": "add", "summary": "Noted in Lumen",
          "commit": desk._commit(), "what": "note", "detail": "Lumen: try a warmer LED",
          "new_project": "Lumen"}, 2.5),
        ({"type": "desk_card_close"}, 2.0),
        (desk.agenda(), 0.0),
    ]
    if os.getenv("MOCK_DESK_SCENARIO") == "views":  # the to-do list, overviews, projects
        steps = [(desk.agenda(), 6.0), (desk.project("dummy"), 6.0),
                 (desk.project("fifi"), 4.0), (desk.projects(), 4.0)]
    if os.getenv("MOCK_DESK_SCENARIO") == "rows":  # just rows coming and going
        steps = [(desk.project("dummy", "tasks"), 4.0),
                 (lambda: desk.added("t-9e9e", "Order more PETG", "dummy"), 4.0),
                 (lambda: desk.removed("t-5e6f", "dummy"), 4.0)]
    for event, pause in steps:
        if callable(event):
            event = event()
        print(f"[desk] -> {event.get('view') or event.get('widget') or event['type']}")
        if event.get("widget") == "desk":
            await desk.show(ws, event)
        else:
            await ws.send_json(event)
        await asyncio.sleep(pause)


# The compact ring: a made-up conversation size that grows with the history, against
# the room the real backend's defaults leave it before auto-compacting (COMPACT_AT minus
# the system prompt + tools)
MOCK_CONTEXT_LIMIT = 11000


def context_event(history: List[Dict[str, str]]) -> dict:
    tokens = sum(450 + len(m["content"]) for m in history)
    return {"type": "context", "tokens": tokens, "limit": MOCK_CONTEXT_LIMIT}


# --demo: (user text, events Appy answers with, reply text, expression)
DEMO_TURNS = [
    ("hey appy, what's the weather like in Sibiu tomorrow?",
     [{"type": "widget", "widget": "weather", "city": "Sibiu", "temp_c": 9.0, "low_c": 2.0,
       "when": "Sat", "condition": "light rain", "icon": "rain"}],
     "Rainy and cold tomorrow: 9 degrees at best, 2 overnight. Bring the good jacket.",
     "focused"),
    ("play Karma Police",
     [{"type": "widget", "widget": "music", "title": os.getenv("MOCK_TITLE", "Karma Police"), "artist": "Radiohead",
       "state": os.getenv("MOCK_MUSIC", "playing"), "context": os.getenv("MOCK_CONTEXT") or None}],
     "Karma Police, coming up.", "happy"),
    ("ugh. ok, remind me what PSU I have on the bench?", [],
     "A Riden RD6024: 60 volts, 24 amps, the one you control over USB.", "happy"),
    ("I swapped it for a Korad KA3005P last week",
     [{"type": "memory_committed", "kind": "remember",
       "summary": "- The bench PSU is a Korad KA3005P.",
       "facts": ["The bench PSU is a Korad KA3005P."],
       "dropped": ["The PSU is a Riden RD6024."]}],
     "Nice upgrade! Noted: the bench PSU is now the Korad KA3005P.", "excited"),
    ("also, do you think the watering bot pump can run straight off the ESP32 if I use a "
     "small MOSFET, or should I just put a proper motor driver in there and stop worrying?", [],
     "A logic-level MOSFET with a flyback diode is plenty for a 12 V peristaltic pump, "
     "and you already have that in the design. A motor driver only earns its place if you "
     "want to reverse the pump. Do you?", "curious"),
]
DEMO_STEP = 0.25  # seconds between events, so every entrance animation plays


async def play_demo(ws: WebSocket, history: List[Dict[str, str]]) -> None:
    async def send(event: dict, pause: float = DEMO_STEP) -> None:
        await ws.send_json(event)
        await asyncio.sleep(pause)

    await asyncio.sleep(0.6)  # let the overlay finish popping out
    for user, extras, reply, expression in DEMO_TURNS:
        await send({"type": "transcript", "text": user, "is_final": True})
        await send({"type": "status", "state": "thinking", "label": "thinking"}, 1.2)
        for extra in extras:
            await send(extra)
        await send({"type": "response", "text": reply, "expression": expression})
        await send({"type": "status", "state": "idle", "label": "idle"})
        history += [{"role": "user", "content": user}, {"role": "assistant", "content": reply}]
        await send(context_event(history))


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    # The overlay starts out showing "booting"; tell it the (instant) mock is ready
    await ws.send_json({"type": "status", "state": "idle", "label": "idle"})
    history: List[Dict[str, str]] = []
    await ws.send_json(context_event(history))
    if "--light" in sys.argv:
        await ws.send_json({"type": "backdrop", "light": True})
    if "--demo" in sys.argv:
        await play_demo(ws, history)
    desk = MockDesk()
    if DESK_DEMO:
        asyncio.create_task(play_desk(ws, desk))
    shots = mock_shots() if SHOTS_DEMO else None
    if shots:
        await shots.show(ws)
        asyncio.create_task(shots.refresh_later(ws))
    proposals = [dict(p) for p in SAMPLE_PROPOSALS] if MEMORY_DEMO else []
    if "--busy" in sys.argv:
        await ws.send_json({"type": "status", "state": "thinking", "label": "thinking"})
    if MEMORY_DEMO:
        await ws.send_json({"type": "memory_settings", "auto_approve": AUTO_APPROVE[0]})
        await ws.send_json({"type": "memory_proposals", "items": proposals})
        await ws.send_json({"type": "memory_committed", "kind": "remember",
                            "summary": "- Tudor's bench PSU is a Riden RD6024.",
                            "facts": ["Tudor's bench PSU is a Riden RD6024."]})

    try:
        while True:
            raw_msg = await ws.receive_text()
            data = json.loads(raw_msg)

            if str(data.get("type", "")).startswith("desk_"):
                print(f"[desk] <- {raw_msg}")
                if DESK_DEMO:
                    await desk.clicked(ws, data)
                continue

            if str(data.get("type", "")).startswith("screenshot"):
                print(f"[shots] <- {raw_msg}", flush=True)
                if shots:
                    await shots.received(ws, data)
                continue

            if shots and data.get("type") == "user_text" and data.get("text", "").strip() in (
                    "open", "close", "new"):
                word = data["text"].strip()
                if word == "close":
                    shots.selected = None
                    await ws.send_json({"type": "screenshots_close"})
                else:
                    shots.extra += word == "new"
                    await shots.show(ws)
                await ws.send_json({"type": "status", "state": "idle", "label": "idle"})
                continue

            if MEMORY_DEMO and data.get("type") in ("memory_decision", "memory_undo",
                                                    "memory_auto_approve"):
                await memory_demo(ws, data, proposals)
                continue

            if data.get("type") == "compact":  # the input pill's circle button
                await ws.send_json({"type": "status", "state": "compacting", "label": "compacting"})
                await asyncio.sleep(3.0)
                history = history[-2:]
                await ws.send_json(context_event(history))
                await ws.send_json({"type": "status", "state": "idle", "label": "idle"})
                continue

            if data.get("type") == "user_text":
                user_text = data.get("text", "").strip()
                if not user_text:
                    continue

                history.append({"role": "user", "content": user_text})

                # Optional compaction demo / real context trimming
                if len(history) > 16 or "compact" in user_text.lower():
                    await ws.send_json({"type": "status", "state": "compacting", "label": "compacting"})
                    await asyncio.sleep(1.8)
                    history = history[-8:]
                    await ws.send_json(context_event(history))

                await ws.send_json({"type": "status", "state": "thinking", "label": "thinking"})

                if LLM_URL:
                    try:
                        result = await asyncio.to_thread(call_llm_sync, history)
                    except Exception as exc:
                        result = {
                            "text": f"Couldn't reach the LLM endpoint ({exc}).",
                            "expression": "skeptical",
                        }
                else:
                    await asyncio.sleep(1.1)
                    result = fallback_reply(user_text)

                history.append({"role": "assistant", "content": result["text"]})
                await ws.send_json(context_event(history))
                await ws.send_json(
                    {
                        "type": "response",
                        "text": result["text"],
                        "expression": result["expression"],
                    }
                )
    except WebSocketDisconnect:
        pass


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("MOCK_PORT", "8001")))