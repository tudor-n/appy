"""The voice service on the Mac mini: a sentence in, the audio out. It plays nothing itself.

Run with `python -m appy_voice.server`, with these settings in the environment or ./.env:
LITE_VOICE_TOKEN (required), VOICE_HOST (default 127.0.0.1; the Mac's Tailscale address), VOICE_PORT
(8766), KOKORO_MODEL and KOKORO_VOICES (default: the files beside the service).

Every endpoint needs `Authorization: Bearer <LITE_VOICE_TOKEN>`:
  GET  /health  {"loaded": bool}
  POST /hold    keep the voice in memory for another minute (loads it): {"loaded": true}
  POST /speak   {"text", "voice", "speed"} -> 16 bit little-endian mono PCM; its rate in X-Rate
503: no voice now (memory is tight, or it wouldn't load). 422: this line can't be said.
What he says is never logged.
"""
from __future__ import annotations

import hmac
import os
import threading
from contextlib import asynccontextmanager

import uvicorn
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from .engine import RATE, Engine, Unavailable, Worker

TICK_S = 1.0


class SpeakBody(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    voice: str = Field(default="am_puck", pattern=r"^[a-z]{2}_[a-z]+$")
    speed: float = Field(default=1.08, ge=0.5, le=2.0)


class Denied(Exception):
    pass


def _say(line: str) -> None:
    print(f"[voice] {line}", flush=True)  # launchd captures stdout into service.log


def create_app(engine: Engine, token: str) -> FastAPI:
    stop = threading.Event()

    def watch() -> None:
        while not stop.wait(TICK_S):
            try:
                engine.tick()
            except Exception as e:  # the watch must outlive a bad moment, or the voice never unloads
                _say(f"watch: {type(e).__name__}: {e}")

    @asynccontextmanager
    async def life(_app):
        threading.Thread(target=watch, daemon=True).start()
        yield
        stop.set()
        engine.close()

    def allowed(request: Request) -> None:
        given = request.headers.get("authorization", "").encode()
        if not hmac.compare_digest(given, f"Bearer {token}".encode()):
            raise Denied

    # no /docs, /redoc or /openapi.json: they would be served without the token
    app = FastAPI(title="Appy voice", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=life, dependencies=[Depends(allowed)])

    @app.exception_handler(Denied)
    async def denied(_request, _e):
        return JSONResponse({"error": "wrong or missing token"}, 401)

    @app.exception_handler(Unavailable)
    async def unavailable(_request, e):
        return JSONResponse({"error": str(e)}, 503)

    @app.get("/health")
    def health():
        return {"loaded": engine.loaded()}

    @app.post("/hold")
    def hold():
        engine.hold()
        return {"loaded": True}

    @app.post("/speak")
    def speak(body: SpeakBody):
        try:
            pcm = engine.speak(body.text, body.voice, body.speed)
        except ValueError as e:
            _say(f"a line failed ({len(body.text)} characters)")
            return JSONResponse({"error": str(e)}, 422)
        return Response(pcm, media_type="application/octet-stream", headers={"X-Rate": str(RATE)})

    return app


def main() -> None:
    load_dotenv()
    token = os.getenv("LITE_VOICE_TOKEN", "").strip()
    if not token:
        raise SystemExit("LITE_VOICE_TOKEN is not set (put it in .env next to the service)")
    model = os.getenv("KOKORO_MODEL") or "kokoro-v1.0.onnx"
    voices = os.getenv("KOKORO_VOICES") or "voices-v1.0.bin"
    host, port = os.getenv("VOICE_HOST") or "127.0.0.1", int(os.getenv("VOICE_PORT") or "8766")
    engine = Engine(lambda: Worker(model, voices), log=_say)
    _say(f"listening on {host}:{port}")
    uvicorn.run(create_app(engine, token), host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
