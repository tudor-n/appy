""""Look at this" (4.5 piece 2a): a screenshot of Tudor's screen, described by Gemma in a side call.

Spectacle captures in the background without prompts (`-b -n`). "The screen" is the monitor the
active window is on, from the activity watcher: all screens are captured (`-f`) and cropped to
that output, since `-m` follows the mouse. Measured 12 Dec: `-f` gives a 6912x2160 image for the
3456x1080 logical desktop (Spectacle renders at scale 2), so the crop works in image pixels per
logical pixel and is then sized to the output's own resolution.

The image goes to the Mac's Gemma in a side call (reasoning off, 250 tokens, 20 s), never into
the chat history: only the description comes back, as the tool result. The last 20 screenshots
are kept in ~/.local/share/appy/looks/, and each goes into the tablet's store (not shown) so
`show_on_tablet("last_look")` can send it.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

import cv2

DATA = Path.home() / ".local/share/appy/looks"
KEEP = 20
MAX_TOKENS = 250
TIMEOUT_S = 20
MAX_WORDS = 120
JPEG_QUALITY = 92
SCREENS_MAX_W = 3840
CAPTURE_TIMEOUT_S = 10
AT = ("screen", "screens", "window")
FLAGS = {"all": "-f", "mouse": "-m", "window": "-a"}

PROMPT = (
    "This is a screenshot of Tudor's {what}{app}. Describe it plainly and factually in at most "
    "80 words: which app or web page it is, the visible text that matters (quote short bits "
    "exactly, like an error message, a heading or a result), and anything notable. If something "
    "is too small or blurry to read, say so; never guess. The small cartoon mascot and the chat "
    "bubbles beside it are Appy, the assistant, himself: mention them only if they're the main "
    "thing on screen. No preamble and no opinions."
)


class LookError(Exception):
    """Capturing or describing failed; str(e) is said plainly in the tool's error."""


def spectacle(flag: str, path: Path) -> None:
    """Capture with Spectacle into `path` (PNG). `flag`: -f all screens, -m the mouse's monitor,
    -a the active window."""
    try:
        run = subprocess.run(["spectacle", "-b", "-n", flag, "-o", str(path)], capture_output=True,
                             text=True, timeout=CAPTURE_TIMEOUT_S)
    except FileNotFoundError as exc:
        raise LookError("Spectacle isn't installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise LookError("Spectacle took too long") from exc
    if not path.exists() or path.stat().st_size == 0:
        raise LookError(f"Spectacle made no screenshot (exit {run.returncode})")


def kscreen_screens(text: str) -> list[dict]:
    """The enabled outputs in `kscreen-doctor -o` output: [{name, x, y, w, h, scale}]."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    out = []
    for block in re.split(r"^Output:", text, flags=re.M)[1:]:
        head = block.split()
        name = head[1] if len(head) > 1 else ""
        if not re.search(r"^\s*enabled\s*$", block, re.M):
            continue
        geo = re.search(r"Geometry:\s*(-?\d+),(-?\d+)\s+(\d+)x(\d+)", block)
        scale = re.search(r"Scale:\s*([\d.]+)", block)
        if name and geo:
            s = float(scale.group(1)) if scale else 1.0
            out.append({"name": name, "x": int(geo[1]), "y": int(geo[2]), "w": int(geo[3]),
                        "h": int(geo[4]), "scale": int(s) if s.is_integer() else s})
    return out


def read_kscreen() -> list[dict]:
    try:
        run = subprocess.run(["kscreen-doctor", "-o"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return kscreen_screens(run.stdout)


def crop_output(img, screens: list[dict], name: str):
    """The part of an all-screens capture that is output `name`, at that output's own size
    (logical size x scale). The whole image if the output isn't known."""
    screen = next((s for s in screens if s.get("name") == name), None)
    if screen is None or not screens:
        return img
    left = min(s["x"] for s in screens)
    top = min(s["y"] for s in screens)
    width = max(s["x"] + s["w"] for s in screens) - left
    height = max(s["y"] + s["h"] for s in screens) - top
    fx, fy = img.shape[1] / width, img.shape[0] / height
    x0, y0 = round((screen["x"] - left) * fx), round((screen["y"] - top) * fy)
    x1, y1 = round((screen["x"] - left + screen["w"]) * fx), round((screen["y"] - top + screen["h"]) * fy)
    part = img[max(0, y0):y1, max(0, x0):x1]
    size = (round(screen["w"] * float(screen.get("scale") or 1)), round(screen["h"] * float(screen.get("scale") or 1)))
    if part.size and (part.shape[1], part.shape[0]) != size:
        shrink = part.shape[1] > size[0]
        part = cv2.resize(part, size, interpolation=cv2.INTER_AREA if shrink else cv2.INTER_CUBIC)
    return part


def fit_width(img, max_w: int):
    if img.shape[1] <= max_w:
        return img
    h = round(img.shape[0] * max_w / img.shape[1])
    return cv2.resize(img, (max_w, h), interpolation=cv2.INTER_AREA)


def cut_words(text: str, limit: int) -> str:
    """At most `limit` words, ending at a sentence's end where that keeps at least half."""
    words = text.split()
    if len(words) <= limit:
        return text.strip()
    cut = " ".join(words[:limit])
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if cut.endswith((".", "!", "?")):
        return cut
    if end > 0 and len(cut[:end + 1].split()) >= limit // 2:
        return cut[:end + 1]
    return cut.rstrip(",;:") + "…"


def output_words(name: str | None) -> str:
    if not name:
        return "the screen"
    return "the laptop screen" if name.startswith(("eDP", "LVDS", "DSI")) else "the monitor"


def describe(client, model: str, jpeg: bytes, what: str, app: str | None,
             prompt: str = PROMPT) -> str:
    """Gemma's description of the screenshot (≤ MAX_WORDS words). Raises LookError."""
    url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
    prompt = prompt.format(what=what, app=f" ({app} is in front)" if app else "")
    try:
        # Once, not the client's 2 retries: a timed-out look would block ~3 x TIMEOUT_S and post
        # the image three times
        side = client.with_options(max_retries=0, timeout=TIMEOUT_S)
        resp = side.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": [{"type": "text", "text": prompt},
                                                   {"type": "image_url", "image_url": {"url": url}}]}],
            max_tokens=MAX_TOKENS, temperature=0.2, reasoning_effort="none")
        text = (resp.choices[0].message.content or "").strip()
    except Exception as exc:  # transport, timeout: one type for the caller
        raise LookError(f"the model didn't answer ({type(exc).__name__})") from exc
    if not text:
        raise LookError("the model gave no description")
    return cut_words(text, MAX_WORDS)


class Look:
    def __init__(self, client, model: str, root: Path = DATA, activity=None, store=None,
                 capture: Callable[[str, Path], None] = spectacle,
                 screens_reader: Callable[[], list[dict]] = read_kscreen,
                 clock: Callable[[], float] = time.time):
        self.client, self.model, self.root = client, model, Path(root)
        self.activity, self.store = activity, store
        self._capture, self._screens_reader, self._clock = capture, screens_reader, clock
        self._lock = threading.Lock()
        self.last_at = "screen"

    def look(self, at: str = "screen") -> str:
        """The look tool: its JSON result."""
        at = (at or "screen").strip().lower()
        if at not in AT:
            return json.dumps({"error": "at must be screen, screens or window"})
        with self._lock:
            self.last_at = at
            try:
                img, what, app = self._take(at)
            except LookError as exc:
                return json.dumps({"error": f"Couldn't take the screenshot: {exc}."})
            ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
            if not ok:
                return json.dumps({"error": "Couldn't take the screenshot: it wouldn't encode."})
            jpeg = buf.tobytes()
            self._keep(jpeg, at, what)
            try:
                text = describe(self.client, self.model, jpeg, what, app)
            except LookError as exc:
                print(f"[look] {exc}")
                return json.dumps({"looked_at": what, "error": f"Couldn't make it out: {exc}."})
        print(f"[look] {what}: {len(text.split())} words")
        result = {"looked_at": what, "description": text}
        if app and at != "window":
            result["in_front"] = app
        return json.dumps(result)

    def _take(self, at: str):
        cur = self.activity.current() if self.activity else None
        app = cur["app"] if cur else None
        output = self.activity.active_output() if self.activity else None
        raw = self.root / f".capture-{os.getpid()}-{threading.get_ident()}.png"
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            if at == "window":
                self._capture(FLAGS["window"], raw)
                what = f"{app} window" if app else "active window"
            elif at == "screens":
                self._capture(FLAGS["all"], raw)
                what = "both screens"
            elif output:
                self._capture(FLAGS["all"], raw)
                what = output_words(output)
            else:  # no watcher: the monitor under the mouse
                self._capture(FLAGS["mouse"], raw)
                what = "the screen"
            img = cv2.imread(str(raw), cv2.IMREAD_COLOR)
        finally:
            try:
                raw.unlink()
            except OSError:
                pass
        if img is None:
            raise LookError("the screenshot couldn't be read")
        if at == "screens":
            img = fit_width(img, SCREENS_MAX_W)
        elif at == "screen" and output:
            screens = (self.activity.screens() if self.activity else []) or self._screens_reader()
            img = crop_output(img, screens, output)
        return img, what, app

    def _keep(self, jpeg: bytes, at: str, what: str) -> None:
        now = self._clock()
        stamp = datetime.fromtimestamp(now)
        path = self.root / f"{stamp:%Y%m%d-%H%M%S}-{int(now * 1000) % 1000:03d}-{at}.jpg"
        try:
            path.write_bytes(jpeg)
        except OSError as exc:
            print(f"[look] couldn't keep the screenshot: {exc}")
            return
        for old in sorted(self.root.glob("*.jpg"))[:-KEEP]:
            try:
                old.unlink()
            except OSError:
                pass
        if self.store is not None:
            try:
                self.store.add_image("look", path, caption=f"{what} · {stamp:%H:%M}", show=False)
            except Exception as exc:
                print(f"[look] couldn't put it in the tablet's store: {type(exc).__name__}: {exc}")


def build(client, model: str, env=os.environ, **kwargs) -> Look | None:
    """The look tool's object, or None when APPY_LOOK=0."""
    if env.get("APPY_LOOK", "1").strip() == "0":
        print("[look] off (APPY_LOOK=0)")
        return None
    return Look(client, model, **kwargs)
