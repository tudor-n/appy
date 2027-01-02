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
# of the feed the robot already had when this Appy first reached it, only these are delivered: what
# it heard then was said to the Appy before this one, which acted on it (13 Dec: replayed as new
# orders, the soldering iron went on); a "done" only claims a job of this Appy's (ids only grow)
FIRST_CONTACT_KEEP = ("done",)
# events after which the pump reads the robot's /appy/state again, so `last_state` (the Lab Hub's
# DUMMY card) doesn't go stale: Live switched, the arm link changed ("arm", from a RobotArmControl
# that reports its runtime), and a wake-up or bedtime finished ("done" with cmd "wake" / "relax")
STATE_KINDS = ("live", "arm")
STATE_DONE_CMDS = ("wake", "relax")


def changes_state(ev: dict) -> bool:
    kind = ev.get("kind") if isinstance(ev, dict) else None
    return kind in STATE_KINDS or (kind == "done" and ev.get("cmd") in STATE_DONE_CMDS)


class RobotLink:
    def __init__(self, name: str, url: str, timeout: float = TIMEOUT_S,
                 monotonic: Callable[[], float] = time.monotonic):
        self.name = name
        self.monotonic = monotonic
        self.url = url.rstrip("/")
        self.timeout = timeout
        # The intents the robot takes as Appy's talk, never as orders (its /appy/state "talk_intents"),
        # from the last state read. Not known, or an older robot that doesn't say: none
        self.talk_intents: tuple[str, ...] = ()
        # Whether Live is on in his app: from the last state read, then his "live" events
        # (Robots.on_dummy_event). None: not known (not read yet, he's gone, or he doesn't say)
        self.live: bool | None = None
        # The last /appy/state that answered and when (monotonic): (state, at), for the Lab Hub (his
        # uptime and arm link). Read when Appy asks anyway and after the events that change it
        # (changes_state); the hub asks again only when it's a minute old. None once he's gone
        self.last_state: tuple[dict, float] | None = None

    def _base(self) -> str | None:
        """Where it is; None: not found, so nothing can be sent (fifi_link.py)."""
        return self.url

    def _lost(self, base: str) -> None:
        """It didn't answer at `base`."""

    def _call(self, method: str, path: str, body: dict | None = None,
              timeout: float | None = None, tell_unsent: bool = False) -> dict | list:
        """`tell_unsent`: no answer says "unsent" too when it surely never got the request."""
        silent = {"error": f"{self.name} isn't answering"}
        unsent = {**silent, "unsent": True} if tell_unsent else silent
        if (base := self._base()) is None:
            return unsent
        data = json.dumps(body or {}).encode() if method == "POST" else None
        req = urllib.request.Request(base + path, data=data, method=method,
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
        except urllib.error.URLError:  # no connection, so it never got the request
            self._lost(base)
            return unsent
        except Exception:  # timed out, cut short (IncompleteRead), not JSON
            self._lost(base)
            return silent

    def state(self) -> dict:
        st = self._call("GET", "/appy/state")
        if isinstance(st, dict) and "error" not in st:
            talk = st.get("talk_intents")
            self.talk_intents = tuple(i for i in talk if isinstance(i, str)) if isinstance(talk, list) else ()
            self.live = st.get("live") if isinstance(st.get("live"), bool) else None
            self.last_state = (st, self.monotonic())
        return st

    @property
    def takes_follow_up(self) -> bool:
        """Whether the robot knows `follow_up` (its /appy/state says so). Not known: no."""
        last = self.last_state
        return last is not None and last[0].get("follow_up") is True

    def say(self, text: str, need_wake: bool = False, intent: str = "tudor_asked",
            reply_to: int | None = None, follow_up: bool = False) -> dict:
        body = {"text": text, "need_wake": need_wake, "intent": intent}
        if reply_to is not None:  # a rally: Appy's answer to his report with this seq
            body["reply_to"] = reply_to
        if follow_up:  # a line without his name, right after one to him: only a few commands count
            body["follow_up"] = True
        return self._call("POST", "/appy/say", body)

    def stop(self) -> dict:
        return self._call("POST", "/appy/stop", timeout=1.5)

    def load(self, put_in: list[str], took_out: list[str]) -> dict:
        """Fifi's: what went in her and came out (robots/fifi.py)."""
        return self._call("POST", "/appy/load", {"in": put_in, "out": took_out}, tell_unsent=True)

    def presence(self, body: dict) -> dict:
        return self._call("POST", "/appy/presence", body, timeout=1.0)

    def talking(self, on: bool) -> dict:
        return self._call("POST", "/appy/talking", {"on": on}, timeout=1.0)

    def wake(self) -> dict:
        return self._call("POST", "/appy/wake")

    def sleep(self) -> dict:
        return self._call("POST", "/appy/sleep")

    def events(self, since: int, mode: str, wait: float = POLL_WAIT_S,
               ear: bool = False) -> dict:
        """`ear`: Appy's ReSpeaker is hearing the room, so the robot's own ear needn't."""
        asked = {"since": since, "mode": mode, "wait": wait, **({"ear": 1} if ear else {})}
        query = urllib.parse.urlencode(asked)
        return self._call("GET", f"/appy/events?{query}", timeout=wait + self.timeout)


class EventPump:
    """Reads a robot's event feed in the background and hands each event to `on_event`. The
    poll itself tells the robot that Appy is there, in which mode (`mode()`), and whether his
    ReSpeaker is working (`ear()`). The feed from
    before this Appy's first contact is skipped (FIRST_CONTACT_KEEP apart); `on_restart` is
    called when the robot's app has restarted (its seq and job ids start over)."""

    def __init__(self, link: RobotLink, mode: Callable[[], str],
                 on_event: Callable[[dict], None], wait: float = POLL_WAIT_S,
                 retry: float = RETRY_S, on_restart: Callable[[], None] | None = None,
                 ear: Callable[[], bool] = lambda: False):
        self.link, self.mode, self.on_event, self.ear = link, mode, on_event, ear
        self.wait, self.retry = wait, retry
        self.on_restart = on_restart
        self.since = 0
        self.synced = False  # the robot has answered once: `since` is where this Appy came in
        self.boot = None  # the robot's per-process id, if it sends one ("boot")
        self.up = False  # the robot answered the last poll
        self.breaks = 0  # times it stopped answering after it had answered (any restart is one)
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
        # the first contact doesn't wait: a line said during a long wait would be skipped with
        # the backlog
        got = self.link.events(self.since, self.mode(), self.wait if self.synced else 0,
                               ear=self.ear())
        if not isinstance(got, dict) or "error" in got:
            self.breaks += self.up
            self.up = False
            # gone, perhaps for an update: what it takes as talk isn't known until it's back
            self._state_read, self.link.talk_intents, self.link.live = False, (), None
            self.link.last_state = None
            return False
        was_up, self.up = self.up, True
        events = got.get("events", [])
        if not self.synced:
            self.synced, self.boot = True, got.get("boot")
            self.since = got.get("seq", 0)
            events = [ev for ev in events if ev.get("kind") in FIRST_CONTACT_KEEP]
        elif got.get("boot") and self.boot and got["boot"] != self.boot:
            # restarted, maybe already past our since (its events 1..since would be skipped):
            # read the new run from its start on the next poll
            self.boot, self.since = got["boot"], 0
            self._state_read = False  # the new run may take other talk
            self._restarted(was_up)
            return True
        elif got.get("seq", 0) < self.since:  # restarted (no boot id): its count starts over
            self.since = 0
            self._state_read = False
            self._restarted(was_up)
        self.boot = got.get("boot") or self.boot
        if not self._state_read:
            self._state_read = "error" not in self.link.state()
        for ev in events:
            self.since = max(self.since, ev.get("seq", 0))
            try:
                self.on_event(ev)
            except Exception as e:  # one bad event mustn't end the pump
                print(f"[{self.link.name}] event handler failed: {type(e).__name__}: {e}")
        if any(changes_state(ev) for ev in events):
            self.link.state()  # Live, the arm link or his wakefulness may have changed
        return True

    def _restarted(self, was_up: bool) -> None:
        # closing his window answers the poll in flight before the new run starts: no poll failed,
        # yet it was a break all the same (after a failed one, it's already counted)
        self.breaks += was_up
        print(f"[{self.link.name}] restarted: reading the new event feed from its start")
        if self.on_restart:
            try:
                self.on_restart()
            except Exception as e:  # the pump goes on whatever the handler does
                print(f"[{self.link.name}] restart handler failed: {type(e).__name__}: {e}")

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                ok = self.poll_once()
            except Exception as e:  # the pump never dies: reports and bedtimes depend on it
                print(f"[{self.link.name}] event poll failed: {type(e).__name__}: {e}")
                ok = False
            if not ok:
                self._stop.wait(self.retry)
