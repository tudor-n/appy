"""The phone, as the rest of Appy sees it: pairing, the three ways to send, replies (with
Kokoro's voice when asked), the outbox the app long-polls, and the folder of photos."""
from __future__ import annotations

import os
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable

import numpy as np

from phone.media import MediaError, decode_jpeg, decode_wav, encode_wav, image_kind, is_silent
from phone.turns import PhoneTurn, photo_message
from tablet.pairing import Pairing

MODES = ("whiteboard", "photo", "text")
OUTBOX_KEEP = 50
AUDIO_TTL_S = 600
NO_ANSWER = "Appy couldn't answer that."
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif")
NAME_KEEP = re.compile(r"[^A-Za-z0-9 ._()-]")
NAME_MAX = 100


def _thread(fn, *args) -> None:
    threading.Thread(target=fn, args=args, daemon=True, name="phone").start()


class BadMeta(ValueError):
    """The phone's send metadata is wrong (the server answers 400)."""


class Phone:
    def __init__(self, *, pairing: Pairing, submit: Callable[[PhoneTurn], None],
                 recognize: Callable[[np.ndarray], str | None],
                 describe: Callable[[bytes], str],
                 render: Callable[[str], np.ndarray] | None,
                 whiteboard=None,
                 projects: Callable[[], list[dict] | None] = lambda: None,
                 photos_dir: Path, run: Callable = _thread, clock=time.monotonic,
                 wall: Callable[[], float] = time.time,
                 now: Callable[[], datetime] = datetime.now):
        self.pairing = pairing
        self._submit = submit
        self._recognize = recognize
        self._describe = describe
        self._render = render
        self._whiteboard = whiteboard
        self._projects = projects
        self.photos_dir = Path(photos_dir)
        self._run = run
        self._clock = clock
        self._now = now
        self._cond = threading.Condition()
        self._outbox: list[dict] = []
        # Seeded from the wall clock: after an Appy restart every number is larger than any an
        # earlier run handed out, so a phone's old `since` never hides new messages
        self._n = int(wall() * 1000)
        self._audio: dict[str, tuple[bytes, float]] = {}
        self._files = threading.Lock()
        self._server = None

    # -- pairing -------------------------------------------------------------------------------
    def new_pairing_code(self) -> str:
        return self.pairing.new_code()

    def pair(self, code, name) -> str:
        return self.pairing.redeem(code, name)

    def device(self, token) -> dict | None:
        return self.pairing.device(token)

    # -- what the phone says to Appy -----------------------------------------------------------
    def hear(self, wav: bytes) -> str:
        audio = decode_wav(wav)
        if is_silent(audio):
            return ""
        return (self._recognize(audio) or "").strip()

    def send(self, meta: dict, photo: bytes | None) -> str:
        if not isinstance(meta, dict):
            raise BadMeta("meta must be an object")
        mode = meta.get("mode")
        if mode not in MODES:
            raise BadMeta("mode must be whiteboard, photo or text")
        text = meta.get("text") or ""
        project = meta.get("project") or None
        voice = bool(meta.get("voice"))
        thread = str(meta.get("thread") or "")
        if not isinstance(text, str) or (project is not None and not isinstance(project, str)):
            raise BadMeta("text and project must be strings")
        msg_id = uuid.uuid4().hex
        turn = PhoneTurn("user", text, msg_id, thread, voice)
        if mode == "text":
            if not text.strip():
                raise BadMeta("text mode needs text")
            self._submit(turn)  # raises: the server answers 5xx and the app says "not sent"
            return msg_id
        if not photo:
            raise BadMeta(f"{mode} mode needs a photo")
        if mode == "whiteboard":
            frame = decode_jpeg(photo)  # MediaError is a ValueError: refused before it's saved
            self._save_shot(photo)
            self._whiteboard_job(frame, project, thread, voice)
        else:
            self._save_shot(photo)
            self._post(thread, "status", "Looking…")
            self._run(self._photo_turn, photo, turn)
        return msg_id

    def _deliver(self, turn: PhoneTurn) -> None:
        """Hand a turn to Appy from a worker thread; never raises (the whiteboard worker calls
        this unguarded). A failed submit tells the phone, so it isn't left waiting."""
        try:
            self._submit(turn)
        except Exception as exc:
            print(f"[phone] couldn't submit a turn: {type(exc).__name__}: {exc}")
            self._post(turn.thread, "error", NO_ANSWER)

    def _photo_turn(self, photo: bytes, turn: PhoneTurn) -> None:
        try:
            desc = self._describe(photo)
        except Exception as exc:
            print(f"[phone] describe failed: {type(exc).__name__}: {exc}")
            desc = None
        turn.text = photo_message(desc, turn.text)
        self._deliver(turn)

    def _whiteboard_job(self, frame, project, thread: str, voice: bool) -> None:
        if self._whiteboard is None:
            self._post(thread, "error", "The whiteboard reader is off.")
            return
        try:
            started = self._whiteboard.start_with(frame, project, self._results_to(thread, voice))
        except Exception as exc:
            print(f"[phone] whiteboard failed to start: {type(exc).__name__}: {exc}")
            self._post(thread, "error", "The whiteboard reader is off.")
            return
        # the job runs on its own thread for 15 s or more: this comes well before its result
        self._post(thread, "status", "Reading the board…" if started else
                   "Still reading the last one.")

    def results_for(self, turn: PhoneTurn) -> Callable[[str], None]:
        """Where a background job's line for `turn` goes: a "result" turn on its thread, with
        its voice flag (the whiteboard tool, when the model reads the board in a phone turn)."""
        return self._results_to(turn.thread, turn.voice)

    def _results_to(self, thread: str, voice: bool) -> Callable[[str], None]:
        def done(line: str) -> None:
            self._deliver(PhoneTurn("result", line, uuid.uuid4().hex, thread, voice))
        return done

    # -- what Appy says to the phone -----------------------------------------------------------
    def reply(self, turn: PhoneTurn, text: str) -> None:
        self._run(self._reply, turn, text)

    def _reply(self, turn: PhoneTurn, text: str) -> None:
        text = (text or "").strip()
        if not text:
            self._post(turn.thread, "error", NO_ANSWER)
            return
        msg_id = uuid.uuid4().hex
        url = None
        if turn.voice and self._render is not None:
            try:
                samples = self._render(text)
                if samples is None or len(samples) == 0:  # Kokoro gave nothing: no 1-sample WAV
                    raise ValueError("no audio")
                wav = encode_wav(samples)
                with self._cond:
                    self._audio[msg_id] = (wav, self._clock() + AUDIO_TTL_S)
                url = f"/api/phone/audio/{msg_id}.wav"
            except Exception as exc:
                print(f"[phone] render failed: {type(exc).__name__}: {exc}")
        self._post(turn.thread, "reply", text, audio=url, msg_id=msg_id)

    def _post(self, thread: str, kind: str, text: str, audio: str | None = None,
              msg_id: str | None = None) -> None:
        with self._cond:
            self._n += 1
            self._outbox.append({"n": self._n, "id": msg_id or uuid.uuid4().hex,
                                 "thread": thread, "kind": kind, "text": text, "audio": audio})
            del self._outbox[:-OUTBOX_KEEP]
            self._cond.notify_all()

    def wait(self, since: int, timeout: float = 25.0) -> list[dict]:
        """Messages after `since`; waits up to `timeout` s for one when there are none."""
        deadline = time.monotonic() + timeout
        with self._cond:
            if since > self._n:  # the phone's count is from before an Appy restart
                since = 0
            while True:
                fresh = [dict(m) for m in self._outbox if m["n"] > since]
                left = deadline - time.monotonic()
                if fresh or left <= 0:
                    return fresh
                self._cond.wait(left)

    def audio(self, msg_id: str) -> bytes | None:
        with self._cond:
            now = self._clock()
            for key in [k for k, (_, exp) in self._audio.items() if exp <= now]:
                del self._audio[key]
            hit = self._audio.get(msg_id)
            return hit[0] if hit else None

    def project_list(self) -> list[dict]:
        out = [{"slug": None, "title": "General"}]
        for p in self._projects() or []:
            if p.get("slug") and p["slug"] != "general":
                out.append({"slug": p["slug"], "title": p.get("title") or p["slug"]})
        return out

    # -- the photos folder (nothing in it is ever deleted) -------------------------------------
    def _save_shot(self, jpeg: bytes) -> str:
        return self._save(self._now().strftime("%Y-%m-%d %H.%M.%S") + ".jpg", jpeg)

    def upload(self, name: str, data: bytes) -> str:
        kind = image_kind(data)
        base = re.split(r"[\\/]", name or "")[-1]
        base = NAME_KEEP.sub("", base).lstrip(".").strip()
        ext = next((e for e in IMAGE_EXTS if base.lower().endswith(e)), None)
        if ext:
            stem, ext = base[:-len(ext)], base[-len(ext):]
        elif kind is None:
            raise MediaError("not an image")
        else:
            stem, ext = base, "." + kind
        stem = stem[:NAME_MAX - len(ext)].strip() or self._now().strftime("%Y-%m-%d %H.%M.%S")
        return self._save(stem + ext, data)

    def _save(self, name: str, data: bytes) -> str:
        """Write to a .part file, then rename to a free name (` (2)`, ` (3)`…)."""
        self.photos_dir.mkdir(parents=True, exist_ok=True)
        stem, dot, ext = name.rpartition(".")
        with self._files:
            final, k = name, 1
            while (self.photos_dir / final).exists():
                k += 1
                final = f"{stem} ({k}){dot}{ext}"
            part = self.photos_dir / (final + ".part")
            part.write_bytes(data)
            os.replace(part, self.photos_dir / final)
        return final

    # -- the server ----------------------------------------------------------------------------
    def start(self, host: str, port: int, allowed_hosts: set[str]) -> bool:
        from phone.server import serve
        try:
            self._server = serve(self, host, port, allowed_hosts)
        except OSError as exc:
            print(f"[phone] can't listen on {host}:{port}: {exc}")
            return False
        threading.Thread(target=self._server.serve_forever, daemon=True,
                         name="phone-server").start()
        print(f"[phone] serving on {host}:{self._server.server_address[1]}")
        return True

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
