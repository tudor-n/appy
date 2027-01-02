"""Fifi, the desk robot. Her display (the ESP32-S3) serves a part of the /appy API Dummy has (fifi
repo: docs/APPY_LINK.md): her state, what's in her, and a stop. Orders (/appy/say) come later;
until FIFI_URL is set she isn't online and says so."""
import os
import threading
import time
from typing import Callable

from robots.link import RobotLink

OFFLINE = "fifi isn't online yet (FIFI_URL isn't set)"
NO_ANSWER = "fifi isn't answering"  # as RobotLink says it
# her log counts whole seconds: a load less than this after the last one can't be told from it there
LOADS_APART_S = 1.0


def carried(answer: dict) -> list[str]:
    """What's in her, from her state or her answer to a load: each thing's name, or its kind."""
    things = answer.get("carrying")
    return [str(t.get("name") or t.get("kind") or "something") for t in things
            if isinstance(t, dict)] if isinstance(things, list) else []


class Fifi:
    name = "fifi"
    takes_orders = False  # she has no /appy/say yet

    def __init__(self, link: RobotLink | None, sleep: Callable[[float], None] = time.sleep):
        self.link = link
        self._sleep = sleep
        self._loading = threading.Lock()
        self._loaded_at = float("-inf")

    @classmethod
    def from_env(cls, env=os.environ) -> "Fifi":
        url = env.get("FIFI_URL", "").strip()
        return cls(RobotLink("fifi", url) if url else None)

    @property
    def online(self) -> bool:
        return self.link is not None

    def state(self) -> dict:
        return self.link.state() if self.link else {"error": OFFLINE}

    def load(self, put_in: list[str], took_out: list[str]) -> dict:
        """Note what went in and came out; her answer (`ok`, `carrying`, `not_found`, `no_room`), or
        {"error": ...}. An answer that got lost is looked up in her log before anything is sent
        again: sent twice, it would be in her twice. Nothing here moves her."""
        if self.link is None:
            return {"error": OFFLINE}
        with self._loading:
            wait = self._loaded_at + LOADS_APART_S - self.link.monotonic()
            if wait > 0:
                self._sleep(wait)
            try:
                sent_at = self.link.monotonic()
                answer = self.link.load(put_in, took_out)
                if answer.get("error") != NO_ANSWER:
                    return answer
                state = self.link.state()
                if "error" in state:
                    return answer
                since = self.link.monotonic() - sent_at
                # she takes a request whole or not at all, so one line in her log means it got there
                done = [c for c in state.get("changes") or [] if c.get("by") == "appy" and c.get("ago_s", since + 1) <= since]
                if done:
                    return {"ok": len(done) == len(put_in) + len(took_out), "carrying": state.get("carrying") or []}
                return self.link.load(put_in, took_out)
            finally:
                self._loaded_at = self.link.monotonic()

    def say(self, text: str, need_wake: bool = False, follow_up: bool = False) -> dict:
        if self.link is None:
            return {"error": OFFLINE}
        return self.link.say(text, need_wake=need_wake, follow_up=follow_up)

    def stop(self) -> dict:
        return self.link.stop() if self.link else {"error": OFFLINE}
