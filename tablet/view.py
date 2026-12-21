"""What the tablet shows (`GET /api/tablet/state`), as ready-made strings (after ATLAS's
tablet_view). The tablet runs ES5 on old WebKit at 1024x600, so times, labels and URLs are made
here and its page only places text. Pure: tested without a server."""
from __future__ import annotations

from datetime import datetime
from urllib.parse import quote, urlsplit, urlunsplit

_LOOPBACK = ("127.0.0.1", "localhost", "::1")
NOTES_SHOWN = 10
NOTE_CHARS = 600
UNITS = ["mm", "cm", "m", "°", "g", "kg", "V", "A", "mA", "Ω"]
STATE_LABEL = {"idle": "idle", "listening": "listening", "thinking": "thinking",
               "speaking": "talking", "booting": "starting up", "compacting": "tidying up"}
KIND_LABEL = {"look": "screen", "whiteboard": "whiteboard", "text": "from Appy",
              "screenshot": "screenshot", "smartboard": "smartboard"}


def when(value: str | None, now: datetime) -> str:
    """'14:00' today, '12-10 14:00' another day."""
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return value
    return f"{dt:%H:%M}" if dt.date() == now.date() else f"{dt:%m-%d %H:%M}"


def home_url(host: str) -> str:
    """Appy's tablet page as the tablet reaches it (host = the request's Host header)."""
    return f"http://{host}/tablet"


def dummy_link(arm_url: str, host: str) -> str:
    """Dummy's arm UI for the DUMMY tile, with `?home=` back here (the arm UI only accepts an
    http(s) address ending in /tablet). An arm URL on loopback is reached at the tablet's host
    name instead."""
    parts = urlsplit(arm_url)
    hostname = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    netloc = parts.netloc
    if (parts.hostname or "") in _LOOPBACK:
        netloc = f"{hostname}:{parts.port}" if parts.port else hostname
    query = (parts.query + "&" if parts.query else "") + "home=" + quote(home_url(host), safe="")
    return urlunsplit((parts.scheme or "http", netloc, parts.path or "/", query, ""))


def _file_url(name: str) -> str:
    return "/api/tablet/shown/" + quote(name)


def item_view(item: dict, now: datetime) -> dict:
    out = {"id": item["id"], "kind": item["kind"], "type": item["type"],
           "caption": item.get("caption") or "", "label": KIND_LABEL.get(item["kind"], item["kind"]),
           "when": when(item.get("shown_at") or item.get("created"), now),
           "shown_seq": item.get("shown_seq")}  # the page's stable "newest" key, not "when"
    if item["type"] == "image":
        out.update(url=_file_url(item["file"]), w=item.get("w"), h=item.get("h"))
    else:
        blocks = []
        for b in item.get("blocks") or ():
            if b["t"] == "img":
                blocks.append({"t": "img", "url": _file_url(b["file"]), "w": b.get("w"), "h": b.get("h")})
            else:
                blocks.append(b)
        out["blocks"] = blocks
    return out


def note_view(note: dict, now: datetime) -> dict:
    text = note["text"]
    if len(text) > NOTE_CHARS:
        text = text[:NOTE_CHARS - 1] + "…"
    return {"id": note["id"], "when": when(note.get("at"), now), "text": text,
            "answer_to": note.get("answer_to")}


def request_view(req: dict, now: datetime) -> dict:
    return {"id": req["id"], "title": req["title"], "project": req.get("project") or "",
            "when": when(req.get("created"), now), "items": list(req["items"])}


def build_state(*, version: int, now: datetime, device: dict | None, appy_state: str,
                badges: list[dict], shown: list[dict], notes: list[dict], requests: list[dict],
                dummy_ok: bool, arm_url: str, host: str) -> dict:
    reqs = [request_view(r, now) for r in requests]
    badges = list(badges)
    if reqs:
        n = len(reqs)
        badges.insert(0, {"text": f"{n} request{'s' if n != 1 else ''} in NOTES", "attention": True})
    return {
        "version": version,
        "clock": f"{now:%H:%M}",
        "device": device["name"] if device else None,
        "appy": {"state": appy_state, "label": STATE_LABEL.get(appy_state, appy_state)},
        "badges": badges,
        "shown": [item_view(i, now) for i in shown],
        "notes": [note_view(n, now) for n in notes[:NOTES_SHOWN]],
        "requests": reqs,
        "dummy": {"url": dummy_link(arm_url, host), "ok": dummy_ok,
                  "label": "arm online" if dummy_ok else "arm offline"},
        "units": UNITS,
    }
