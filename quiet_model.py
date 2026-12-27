"""Work for the model while Tudor is quiet, dropped the moment he isn't (Agent.shorten_when_quiet)."""
from __future__ import annotations

import json
import threading

from appy_memory.hangup import Cancelled, post

__all__ = ["Cancelled", "QuietModel"]


class QuietModel:
    def __init__(self, base_url: str, model: str, api_key: str = ""):
        self.url, self.model, self.api_key = base_url.rstrip("/") + "/chat/completions", model, api_key

    def __call__(self, body: dict, cancelled: threading.Event) -> str:
        """The answer's text ("" for none). Raises Cancelled, or an error like any request."""
        said = json.loads(post(self.url, {"model": self.model, **body}, cancelled, self.api_key))
        return (said["choices"][0]["message"].get("content") or "").strip()
