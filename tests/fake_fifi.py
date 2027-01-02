"""Fifi's display for the tests: /appy/state, /appy/load and /appy/stop as fi2.8.0 serves them
(fifi repo: head/main/appy.c, load.c), on a local port. Never the real one."""
import time

from tests.test_robots_link import FakeRobot

KINDS = ("Drink", "Snack", "Tool", "Bottle")  # her preset names: one of these in `in` is a thing without a name
ROOM = 8


class FakeFifi(FakeRobot):
    def __init__(self, clock=time.monotonic):
        super().__init__()
        self.clock = clock
        self.things: list[dict] = []
        self.changes: list[tuple[str, bool, str, float]] = []  # (what, in, by, when), newest first
        self.battery: int | None = 82
        self.moving, self.arm = False, "up"
        # how many of the next loads are applied but not answered, or never arrive; and lost states
        self.lose_answer = self.lose_request = self.lose_state = 0
        self.server.handle_error = lambda *args: None  # a lost answer closes the socket, quietly
        self.answers["/appy/state"] = lambda path, body: self._state()
        self.answers["/appy/load"] = lambda path, body: self._load(body)
        self.answers["/appy/say"] = (404, {})

    def sent(self, path: str) -> list[dict]:
        return [body for _, p, body in self.requests if p == path]

    def _carrying(self) -> list[dict]:
        return [dict(t) for t in self.things]

    def _state(self) -> dict:
        if self.lose_state:
            self.lose_state -= 1
            raise ConnectionError("the state got lost")
        now = self.clock()
        up = self.arm == "up"
        return {"live": False, "awake": up, "limp": not self.moving, "arm": self.arm, "page_open": True,
                "busy": self.moving, "moving": self.moving, "voice_mode": None, "appy_mode": None, "seq": 0,
                "battery_pct": self.battery if up else None, "docked": False,
                "held": ", ".join(t["name"] or t["kind"] for t in self.things) or None,
                "carrying": self._carrying(),
                "changes": [{"what": what, "in": put, "by": by, "ago_s": int(now - at)}
                            for what, put, by, at in self.changes[:20]]}

    def put(self, name: str, by: str = "screen") -> bool:
        if len(self.things) >= ROOM:
            return False
        kind = next((k for k in KINDS if k.casefold() == name.casefold()), None)
        self.things.append({"name": "" if kind else name[:16], "kind": kind or ""})
        self.changes.insert(0, (kind or name[:16], True, by, self.clock()))
        return True

    def take(self, name: str, by: str = "screen") -> bool:
        for key in ("name", "kind"):
            for thing in self.things:
                if thing[key].casefold() == name[:16].casefold():
                    self.things.remove(thing)
                    self.changes.insert(0, (thing["name"] or thing["kind"], False, by, self.clock()))
                    return True
        return False

    def _load(self, body: dict) -> dict:
        if self.lose_request:
            self.lose_request -= 1
            raise ConnectionError("never arrived")
        not_found = [n for n in body.get("out", []) if not self.take(n, "appy")]
        no_room = [n for n in body.get("in", []) if not self.put(n, "appy")]
        if self.lose_answer:
            self.lose_answer -= 1
            raise ConnectionError("the answer got lost")
        return {"ok": not (not_found or no_room), "carrying": self._carrying(),
                "not_found": not_found, "no_room": no_room}
