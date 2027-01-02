"""Fifi, the desk robot. Her display (the ESP32-S3) serves a part of the /appy API Dummy has (fifi
repo: docs/APPY_LINK.md): her state, what's in her, and a stop. Orders (/appy/say) come later;
until FIFI_URL is set she isn't online and says so."""
import os
import re
import threading
import time
import unicodedata
from typing import Callable

from robots.fifi_link import FifiLink
from robots.link import RobotLink

OFFLINE = "fifi isn't online yet (FIFI_URL isn't set)"
NO_ANSWER = "fifi isn't answering"  # as RobotLink says it
UNSURE = "lost fifi halfway"  # a load was sent, and whether she took it can't be found out
NAME_LETTERS = 16  # she cuts a longer name
_ALL = re.compile(r"^\W*(?:everything|all|(?:it|them) all|all of (?:it|them|that))\W*$", re.IGNORECASE)
# her log counts whole seconds: a load less than this after the last one can't be told from it there
LOADS_APART_S = 1.0


def carried(answer: dict) -> list[str]:
    """What's in her, from her state or her answer to a load: each thing's name, or its kind."""
    things = answer.get("carrying")
    return [str(t.get("name") or t.get("kind") or "something") for t in things
            if isinstance(t, dict)] if isinstance(things, list) else []


def is_everything(name) -> bool:
    return bool(_ALL.match(str(name)))


def _same(name) -> str:
    """A name as she compares it: capitals and accents don't matter."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", str(name)) if not unicodedata.combining(c))
    return plain.casefold()[:NAME_LETTERS].strip()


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
        return cls(FifiLink("fifi", url) if url else None)

    @property
    def online(self) -> bool:
        return self.link is not None

    def state(self) -> dict:
        return self.link.state() if self.link else {"error": OFFLINE}

    def load(self, put_in: list[str], took_out: list[str]) -> dict:
        """Note what went in and came out ("everything": all she has); her answer (`ok`, `carrying`,
        `not_found`, `no_room`), or {"error": ...}: NO_ANSWER when it surely isn't noted, UNSURE when
        nobody knows. An answer that got lost is looked up in her log before anything is sent again:
        sent twice, it would be in her twice. Nothing here moves her."""
        if self.link is None:
            return {"error": OFFLINE}
        with self._loading:
            wait = self._loaded_at + LOADS_APART_S - self.link.monotonic()
            if wait > 0:
                self._sleep(wait)
            try:
                if any(is_everything(name) for name in took_out):
                    state = self.link.state()
                    if "error" in state:
                        return {"error": state["error"]}
                    took_out = carried(state)
                    if not put_in and not took_out:
                        return {"ok": True, "carrying": []}
                for _ in range(2):
                    sent_at = self.link.monotonic()
                    answer = self.link.load(put_in, took_out)
                    if answer.get("error") != NO_ANSWER:
                        return answer
                    if answer.get("unsent"):
                        break
                    state = self.link.state()
                    if "error" in state:
                        state = self.link.state()
                    if "error" in state:
                        return {"error": UNSURE}
                    if done := self._logged(state, self.link.monotonic() - sent_at, put_in, took_out):
                        return {"ok": done == len(put_in) + len(took_out), "carrying": state.get("carrying") or []}
                return {"error": NO_ANSWER}
            finally:
                self._loaded_at = self.link.monotonic()

    @staticmethod
    def _logged(state: dict, since: float, put_in: list[str], took_out: list[str]) -> int:
        """How many lines of this load are in her log. She takes a request whole or not at all, so
        one means it got there. What came out is logged by its name, also when it was named by its
        kind, so only what went in can be compared."""
        names = {_same(name) for name in put_in}
        return sum(1 for c in state.get("changes") or []
                   if c.get("by") == "appy" and c.get("ago_s", since + 1) <= since
                   and (_same(c.get("what")) in names if c.get("in") else bool(took_out)))

    def say(self, text: str, need_wake: bool = False, follow_up: bool = False) -> dict:
        if self.link is None:
            return {"error": OFFLINE}
        return self.link.say(text, need_wake=need_wake, follow_up=follow_up)

    def stop(self) -> dict:
        return self.link.stop() if self.link else {"error": OFFLINE}
