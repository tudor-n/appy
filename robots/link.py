"""The HTTP link to a robot's /appy API (Dummy's server.py today, fifi's head later).

The API is the robot's: docs/APPY.md in RobotArmControl, docs/APPY_LINK.md in fifi. Appy is a voice,
not a page: it never opens the robot's WebSocket, so the robot's "a STOP button is on screen" rule
stays true. Nothing here raises: a robot that isn't there answers {"error": ...}, fast, so a turn
never hangs on it.
"""
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

TIMEOUT_S = 3.0
POLL_WAIT_S = 5.0
RETRY_S = 2.0  # the event pump's pause after the robot didn't answer


class RobotLink:
    def __init__(self, name: str, url: str, timeout: float = TIMEOUT_S):
        self.name = name
        self.url = url.rstrip("/")
        self.timeout = timeout
        # The intents the robot takes as Appy's talk, never as orders (its /appy/state "talk_intents"),
        # from the last state read. Not known, or an older robot that doesn't say: none
        self.talk_intents: tuple[str, ...] = ()

    def _call(self, method: str, path: str, body: dict | None = None,
              timeout: float | None = None) -> dict | list:
        data = json.dumps(body or {}).encode() if method == "POST" else None
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            try:
                answer = json.loads(e.read().decode() or "{}")
            except ValueError:
                answer = {}
            return {"error": answer.get("result") or f"{self.name} answered {e.code}"}
        except Exception:  # refused, timed out, cut short (IncompleteRead), not JSON
            return {"error": f"{self.name} isn't answering"}

    def state(self) -> dict:
        st = self._call("GET", "/appy/state")
        if isinstance(st, dict) and "error" not in st:
            talk = st.get("talk_intents")
            self.talk_intents = tuple(i for i in talk if isinstance(i, str)) if isinstance(talk, list) else ()
        return st

    def say(self, text: str, need_wake: bool = False, intent: str = "tudor_asked") -> dict:
        return self._call("POST", "/appy/say",
                          {"text": text, "need_wake": need_wake, "intent": intent})

    def stop(self) -> dict:
        return self._call("POST", "/appy/stop", timeout=1.5)

    def presence(self, body: dict) -> dict:
        return self._call("POST", "/appy/presence", body, timeout=1.0)

    def talking(self, on: bool) -> dict:
        return self._call("POST", "/appy/talking", {"on": on}, timeout=1.0)

    def wake(self) -> dict:
        return self._call("POST", "/appy/wake")

    def sleep(self) -> dict:
        return self._call("POST", "/appy/sleep")

    def events(self, since: int, mode: str, wait: float = POLL_WAIT_S) -> dict:
        query = urllib.parse.urlencode({"since": since, "mode": mode, "wait": wait})
        return self._call("GET", f"/appy/events?{query}", timeout=wait + self.timeout)


class EventPump:
    """Reads a robot's event feed in the background and hands each event to `on_event`. The
    poll itself tells the robot that Appy is there, and in which mode (`mode()`)."""

    def __init__(self, link: RobotLink, mode: Callable[[], str],
                 on_event: Callable[[dict], None], wait: float = POLL_WAIT_S,
                 retry: float = RETRY_S):
        self.link, self.mode, self.on_event = link, mode, on_event
        self.wait, self.retry = wait, retry
        self.since = 0
        self.up = False  # the robot answered the last poll
        self._state_read = False  # its /appy/state (talk_intents) read since it last came up
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name=f"{self.link.name}-events")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def poll_once(self) -> bool:
        got = self.link.events(self.since, self.mode(), self.wait)
        if not isinstance(got, dict) or "error" in got:
            self.up = False
            # gone, perhaps for an update: what it takes as talk isn't known until it's back
            self._state_read, self.link.talk_intents = False, ()
            return False
        self.up = True
        if got.get("seq", 0) < self.since:  # the robot restarted: its count starts over
            self.since = 0
            self._state_read = False
        if not self._state_read:
            self._state_read = "error" not in self.link.state()
        for ev in got.get("events", []):
            self.since = max(self.since, ev.get("seq", 0))
            try:
                self.on_event(ev)
            except Exception as e:  # one bad event mustn't end the pump
                print(f"[{self.link.name}] event handler failed: {type(e).__name__}: {e}")
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                ok = self.poll_once()
            except Exception as e:  # the pump never dies: reports and bedtimes depend on it
                print(f"[{self.link.name}] event poll failed: {type(e).__name__}: {e}")
                ok = False
            if not ok:
                self._stop.wait(self.retry)
