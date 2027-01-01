"""A minimal client for LM Studio's OpenAI-compatible chat API (just what the
consolidator needs; the service avoids the openai package to stay light on Python 3.9)."""
from __future__ import annotations

import re

import httpx


REASONING_HEADROOM = 3000  # with reasoning on, Gemma thinks first, out of the same budget


class LLMError(Exception):
    pass


class BadRequest(LLMError):
    """The server refused this request (4xx, e.g. too long for the context): retrying the
    same request won't help."""


# What LM Studio's 400s say when its backend died, not when the request was bad
_CRASHED = re.compile(r"fatal exception in the backend|model has crashed|Insufficient Memory"
                      r"|OutOfMemory|Channel Error", re.IGNORECASE)
_DIED_HERE = re.compile(r"fatal exception|Insufficient Memory|OutOfMemory", re.IGNORECASE)


class ModelCrashed(LLMError):
    """LM Studio's backend died mid-request. It says so with a 400, but the request was
    fine: seen live when the Mac ran out of GPU memory ("Insufficient Memory"), with
    "The model has crashed" on the next one. Worth trying again later.

    `counts`: whether it died on this request (out of memory, fatal exception) rather than
    just reporting an earlier death, which may have been another client's request."""

    def __init__(self, message: str):
        super().__init__(message)
        self.counts = bool(_DIED_HERE.search(message))


class EmptyOutput(LLMError):
    """The model answered with nothing (e.g. it ran out of tokens while reasoning)."""


class Answer(str):
    """What the model said. `cut`: it ran out of tokens, so the end is missing."""
    cut = False


class LLM:
    def __init__(self, base_url: str, model: str, api_key: str = "", effort: str = "none",
                 timeout: float = 300, http: httpx.Client | None = None):
        self.model = model
        self.effort = effort
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.http = http or httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout)
        self.headers = headers

    def chat(self, messages: list[dict], *, temperature: float, max_tokens: int,
             schema: dict | None = None) -> tuple[str, int]:
        """One non-streamed completion: (content, total tokens). Raises LLMError.

        A `schema` (forced JSON) request never reasons: with reasoning on, Gemma under LM
        Studio's structured output loops inside a JSON string until it runs out of tokens
        (measured at medium and high: routing failed 4 of 7 cases). Plain-text requests
        reason at `self.effort`."""
        effort = "none" if schema is not None else self.effort
        body = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens + (0 if effort == "none" else REASONING_HEADROOM),
            "reasoning_effort": effort,
        }
        if schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "result", "strict": True, "schema": schema},
            }
        try:
            r = self.http.post("/chat/completions", json=body, headers=self.headers)
            if r.status_code == 400 and _CRASHED.search(r.text):
                raise ModelCrashed(f"HTTP 400: {_crash_reason(r.text)}")
            if 400 <= r.status_code < 500 and r.status_code not in (408, 429):
                raise BadRequest(f"HTTP {r.status_code}: {r.text[:200]}")
            r.raise_for_status()
            data = r.json()
            choice = data["choices"][0]
            content = Answer(choice["message"]["content"] or "")
            content.cut = choice.get("finish_reason") == "length"
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"{type(exc).__name__}: {exc}") from exc
        if not content.strip():
            raise EmptyOutput(f"empty output (finish_reason {choice.get('finish_reason')})")
        usage = data.get("usage") or {}
        return content, int(usage.get("total_tokens") or 0)


def _crash_reason(text: str) -> str:
    """The telling part of a crash message: the RuntimeError line of the traceback (e.g.
    the Metal out-of-memory error) if there is one, else the start of it."""
    m = re.search(r"RuntimeError: ([^\n\\]+)", text)
    return (m.group(1) if m else text)[:200]
