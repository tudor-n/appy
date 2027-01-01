"""Claude Code in the brain (4.5 piece 3): the endpoint appy-hook posts to, the sessions, the
plan usage, what Appy says about them, the tablet badge, the usage card and its route ("show my
usage" goes through the model: the claude_usage tool, forced; "put it away" is done here).

- `APPY_CLAUDE_WATCH=0` silences everything Appy would say on his own about Claude (sessions
  and running hot) and the tablet badge; the endpoint, the numbers and the card still work.
- `APPY_CLAUDE_PORT` (default 8004) moves the endpoint; appy-hook reads the same variable.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Callable

import claude_server
from claude_news import ClaudeNews
from claude_sessions import Sessions
from claude_usage import DATA, UsageStore, card, route as usage_route, usage_hint, usage_result

BADGE = "claude"
RECENT_S = 120  # a bare "put it away" is the usage card's only this soon after it was up or said
PRUNE_S = 60  # how often sessions whose claude is gone (or stale) are dropped


def badge_text(n: int) -> str | None:
    """The tablet's APPY tile line: "1 Claude waiting"."""
    if n <= 0:
        return None
    return f"{n} Claude{'s' if n > 1 else ''} waiting"


def looking_at(activity, presence) -> Callable[[object], bool]:
    """Whether Tudor is looking at a session: the active window is the terminal or editor it
    runs in (its claude pid, else its folder) and presence has him at the desk. Without the
    window watcher he isn't (the line is said, as ATLAS did); blind cameras leave it to the
    window."""
    def looking(session) -> bool:
        if activity is None or not getattr(activity, "watching", False):
            return False
        place = presence.place() if presence is not None else None
        if place not in (None, "desk"):
            return False
        if session.pid:
            return activity.is_looking_at(pid=session.pid)
        return bool(session.cwd) and activity.is_looking_at(cwd=session.cwd)
    return looking


class ClaudeWatch:
    def __init__(self, sessions: Sessions, usage: UsageStore, news: ClaudeNews | None, ui, tablet):
        self.sessions, self.usage, self.news, self.ui, self.tablet = sessions, usage, news, ui, tablet
        self.server = None
        self.port: int | None = None
        self._stop = threading.Event()
        self.clock: Callable[[], float] = time.monotonic
        self._card_at: float | None = None  # when the card last came up or was talked about

    # -- from the endpoint ------------------------------------------------------------------------
    def on_event(self, payload: dict) -> None:
        self.sessions.event(payload)

    def prune(self) -> None:
        """Drops the sessions whose claude is gone (crashed, terminal closed) or that went
        stale; each is "gone" to changed(), which forgets its lines and redoes the badge."""
        self.sessions.prune()

    def start_pruning(self) -> None:
        def loop():
            while not self._stop.wait(PRUNE_S):
                try:
                    self.prune()
                except Exception as exc:
                    print(f"[claude] prune: {type(exc).__name__}: {exc}")
        threading.Thread(target=loop, daemon=True, name="claude-prune").start()

    def on_usage(self, payload: dict) -> None:
        self.usage.update(payload)
        if self.news is not None:
            self.news.usage_changed()

    def changed(self, session, before) -> None:
        """Sessions' on_change: what's said, and the badge."""
        if self.news is None:
            return
        self.news.changed(session, before)
        if self.tablet is not None:
            self.tablet.set_badge(BADGE, badge_text(len(self.sessions.needing())), attention=True)

    # -- the card ---------------------------------------------------------------------------------
    def _recent(self) -> bool:
        return self._card_at is not None and self.clock() - self._card_at < RECENT_S

    def route(self, text: str, expression: str = "neutral") -> tuple[str, str] | None:
        """"close the usage card" (while it's up; a bare "put it away" only within RECENT_S of it
        coming up or being talked about): done here, said as a ready-made line (main's
        say_ready). None for anything else: an ask to see it goes to the model (asks)."""
        if usage_route(text, self.ui.usage_card_open(), self._recent()) == "close":
            self.ui.usage_card_close()
            self._card_at = None
            return "Put away.", expression
        return None

    def asks(self, text: str) -> bool:
        """An ask to see the usage ("what's the claude usage like?"; a bare "how's the usage"
        only while the card is up or just after): tools.forced_call makes the turn call
        claude_usage."""
        return usage_route(text, self.ui.usage_card_open(), self._recent()) == "show"

    def hint(self, text: str) -> str:
        """For main's turn hint: an ask while the numbers are old says how old (usage_hint)."""
        return usage_hint(self.usage) if self.asks(text) else ""

    def usage_tool(self) -> str:
        """The claude_usage tool's result: the numbers, for the model to say (usage_result)."""
        return usage_result(self.usage)

    def tool_card(self) -> None:
        """claude_usage ran (main's show_tool_card): the card comes up and flies back by itself,
        like the weather and music cards (none without numbers yet). A sticky one outlived "close
        all cards": the model can't close it (Tudor, 19 Dec). A bare "put it away" is its for
        RECENT_S while it's still up."""
        self._card_at = self.clock()
        if self.usage.has_data():
            self.ui.usage_card(card(self.usage, sticky=False))

    def show_hot_card(self) -> None:
        """Running hot: the card comes up with the line, and flies back by itself."""
        self.ui.usage_card(card(self.usage, sticky=False))
        self._card_at = self.clock()

    def stop(self) -> None:
        self._stop.set()
        if self.news is not None:
            self.news.stop()
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()


def finish_min_s(env) -> float | None:
    """APPY_CLAUDE_FINISH_MIN: how many minutes a turn runs before its finish is said."""
    try:
        minutes = float(env.get("APPY_CLAUDE_FINISH_MIN", ""))
    except ValueError:
        return None
    return minutes * 60 if minutes >= 0 else None


def build(env=os.environ, *, ui, tablet, presence, activity, mode: Callable[[], str],
          queue: Callable[[str, str], None], usage_path: Path = DATA,
          port: int | None = None, pid_alive=None) -> ClaudeWatch:
    """Made and started (the endpoint and the news loop); a taken port (a second Appy) leaves
    it without an endpoint, printed, and Appy runs on."""
    sessions = Sessions() if pid_alive is None else Sessions(pid_alive=pid_alive)
    usage = UsageStore(usage_path)
    news = None
    if env.get("APPY_CLAUDE_WATCH", "1").strip() != "0":
        news = ClaudeNews(queue, mode, presence.is_present, sessions, usage=usage,
                          looking=looking_at(activity, presence), finish_min_s=finish_min_s(env))
    watch = ClaudeWatch(sessions, usage, news, ui, tablet)
    sessions.on_change = watch.changed
    if port is None:
        port = int(env.get("APPY_CLAUDE_PORT") or claude_server.PORT)
    try:
        watch.server = claude_server.serve(watch.on_event, watch.on_usage, port=port)
        watch.port = watch.server.server_address[1]
    except OSError as exc:
        print(f"[claude] no endpoint on 127.0.0.1:{port} ({exc}); Claude Code hooks won't reach me")
    if news is not None:
        news.start()
    watch.start_pruning()
    return watch
