"""Test doubles for the OpenAI streaming client, the speaker and the UI bridge."""
import contextlib
import io
from types import SimpleNamespace

import numpy as np


def capture_stdout(case) -> io.StringIO:
    """What `case` prints ([music] lines and the like) goes to the returned buffer until the
    test ends, so the suite's output stays clean and tests can check the lines."""
    out = io.StringIO()
    redirect = contextlib.redirect_stdout(out)
    redirect.__enter__()
    case.addCleanup(redirect.__exit__, None, None, None)
    return out


def text_chunk(content: str):
    delta = SimpleNamespace(content=content, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def tool_chunk(index: int, call_id: str | None, name: str | None, arguments: str | None):
    fn = SimpleNamespace(name=name, arguments=arguments)
    tc = SimpleNamespace(index=index, id=call_id, function=fn)
    delta = SimpleNamespace(content=None, tool_calls=[tc])
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def prompt_sent(call: dict) -> str:
    """The background of one request: its system message and the facts after the tools."""
    first, second = call["messages"][0]["content"], call["messages"][1]["content"]
    return f"{first}\n\n{second}" if str(second).startswith("[Background for you") else first


class FakeClient:
    """Replays one scripted stream per create() call.

    Each script entry is either a list of chunks or an Exception to raise.
    """

    def __init__(self, scripts=(), responder=None):
        """`responder(kwargs)`, if given, answers every request instead of the scripts."""
        self.scripts = list(scripts)
        self.responder = responder
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append({**kwargs, "messages": [dict(m) for m in kwargs["messages"]]})
        if self.responder:
            return self.responder(kwargs)
        if not self.scripts:
            raise AssertionError("FakeClient ran out of scripted responses")
        script = self.scripts.pop(0)
        if isinstance(script, Exception):
            raise script
        if not isinstance(script, list):
            return script  # a non-streamed response, e.g. completion(...)
        return iter(script)


class FakeSpeaker:
    def __init__(self):
        self.spoken: list[str] = []
        self.on_speak = None

    def speak(self, text: str):
        self.spoken.append(text)
        if self.on_speak:
            self.on_speak()


class FakeUi:
    def __init__(self):
        self.events: list[tuple] = []
        self.contexts: list[tuple[int, int]] = []  # kept apart: tests check event order

    def status(self, state: str, label: str = ""):
        self.events.append(("status", state))

    def response(self, text: str, expression: str = "neutral"):
        self.events.append(("response", text, expression))

    def response_cut(self, text: str, bubbles: int):
        self.events.append(("response_cut", text, bubbles))

    def context(self, tokens: int, limit: int):
        self.contexts.append((tokens, limit))


class RecordingLogger:
    """Stands in for SessionLogger; records (method, kwargs) for every call."""

    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    def __getattr__(self, name: str):
        if name in ("start", "user", "assistant", "tool_call", "tool_result", "compaction", "turn_error",
                    "forced_cut_off", "written_call", "claim", "cut_off", "end"):
            return lambda **kwargs: self.events.append((name, kwargs))
        raise AttributeError(name)

    def named(self, name: str) -> list[dict]:
        return [fields for kind, fields in self.events if kind == name]


def finish_chunk(reason: str):
    """The last chunk of a choice: no content, just why it stopped ("length" when the
    request's max_tokens cut it off)."""
    delta = SimpleNamespace(content=None, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=reason)])


def stalled(chunks, exc: Exception):
    """A stream that sends `chunks` and then raises `exc`, the way the OpenAI client does
    when the server goes quiet for longer than the read timeout mid-stream."""
    yield from chunks
    raise exc


def usage_chunk(prompt_tokens: int, completion_tokens: int):
    """The final usage-only chunk a server sends when stream_options.include_usage is set."""
    usage = SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
    return SimpleNamespace(choices=[], usage=usage)


def completion(text: str, prompt_tokens: int | None = None):
    """A non-streamed chat completion response, with the server's usage if `prompt_tokens`."""
    response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])
    if prompt_tokens is not None:
        response.usage = SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=1)
    return response


class FakePlaylistSpotify:
    """Tudor's Spotify playlists in memory, as spotify.Spotify's playlist calls see them.

    Tudor is user "tudor". A playlist Tudor deleted is gone from his list and 404s;
    other users' playlists can be listed (he follows them) but 403 on reads and writes.
    `now` is what currently_playing() returns; `missing` the scopes the login lacks."""

    def __init__(self, now=None, missing=()):
        self.lists: dict[str, dict] = {}
        self.calls: list[tuple] = []
        self.now = now
        self.missing = set(missing)
        self.fail_list = None  # an exception my_playlists_full raises
        self._ids = 0

    def add_list(self, name, uris=(), description="", owner="tudor") -> str:
        self._ids += 1
        pid = f"pl{self._ids}"
        self.lists[pid] = {"name": name, "description": description, "owner_id": owner,
                           "uris": list(uris), "followed": True, "public": True}
        return pid

    def delete(self, pid, gone=True) -> None:
        """Tudor deletes it in Spotify: off his list; `gone` makes it 404 as well."""
        self.lists[pid]["followed"] = False
        if gone:
            self.lists[pid]["gone"] = True

    def uris(self, pid) -> list[str]:
        return list(self.lists[pid]["uris"])

    def created(self) -> list[tuple]:
        return [c for c in self.calls if c[0] == "create_playlist"]

    def _get(self, pid, write=False):
        from spotify import SpotifyError
        p = self.lists.get(pid)
        if p is None or p.get("gone"):
            raise SpotifyError("Spotify couldn't find that.", status=404)
        if p["owner_id"] != "tudor":
            raise SpotifyError("Spotify won't let me play that one.", status=403)
        return p

    def user_id(self):
        return "tudor"

    def missing_scopes(self):
        return set(self.missing)

    def my_playlists_full(self):
        self.calls.append(("my_playlists_full",))
        if self.fail_list:
            raise self.fail_list
        return [{"id": pid, "name": p["name"], "uri": f"spotify:playlist:{pid}",
                 "owner_id": p["owner_id"], "description": p["description"]}
                for pid, p in self.lists.items() if p["followed"]]

    def playlist_tracks(self, pid):
        self.calls.append(("playlist_tracks", pid))
        return [{"uri": u, "title": u, "artists": [], "album": "", "album_uri": ""}
                for u in self._get(pid)["uris"]]

    def create_playlist(self, name, description, public=False):
        self.calls.append(("create_playlist", name, description, public))
        pid = self.add_list(name, description=description)
        self.lists[pid]["public"] = public
        return {"id": pid, "uri": f"spotify:playlist:{pid}"}

    def add_to_playlist(self, pid, uris, position=None):
        self.calls.append(("add_to_playlist", pid, list(uris)) + (() if position is None else (position,)))
        lst = self._get(pid, write=True)["uris"]
        at = len(lst) if position is None else position
        lst[at:at] = list(uris)

    def remove_from_playlist(self, pid, uris):
        self.calls.append(("remove_from_playlist", pid, list(uris)))
        p = self._get(pid, write=True)
        p["uris"] = [u for u in p["uris"] if u not in set(uris)]

    def replace_playlist(self, pid, uris):
        self.calls.append(("replace_playlist", pid, list(uris)))
        self._get(pid, write=True)["uris"] = list(uris)

    def currently_playing(self):
        self.calls.append(("currently_playing",))
        return dict(self.now) if self.now else None

    def play(self, device_id, context_uri=None, uris=None, offset_uri=None):
        self.calls.append(("play", device_id, context_uri, uris, offset_uri))


class FakeStaleLibrary:
    """Counts mark_stale() calls (and doesn't pass them on: a real Library would
    rewrite its cache file, the test fixture); everything else goes to `library`."""

    def __init__(self, library=None):
        self._library = library
        self.stale = 0

    def mark_stale(self):
        self.stale += 1

    def __getattr__(self, name):
        if self._library is None:
            raise AttributeError(name)
        return getattr(self._library, name)


class FakeActivity:
    """activity.Activity's reading side, as screen remarks use it (presence/screen.py), on a
    clock the test moves. show() brings an app (or Claude Code on a project) to the front; back
    at the same place within 120 s the stretch goes on, as the real one."""

    def __init__(self, clock, day="2026-12-12"):
        self.clock, self.day = clock, day
        self.app = self.project = None
        self.cls = ""
        self.since = 0.0
        self.opened: list = []          # (t, app)
        self.days: dict = {}            # project -> days away
        self.totals = {"apps": {}, "projects": {}}
        self.days_calls: list = []
        self.broken = False
        self.switches = 0
        self._left: dict = {}           # place -> (its stretch's start, left at)

    def place(self):
        if self.app is None:
            return None
        return f"Claude Code on {self.project}" if self.project else self.app

    def show(self, app, project=None, cls="", opened=False):
        now, before = self.clock(), self.place()
        if before is not None:
            self._left[before] = (self.since, now)
        self.app, self.project, self.cls = app, project, cls or app.lower()
        back = self._left.get(self.place())
        self.since = back[0] if back and now - back[1] <= 120 else now
        if before is not None and before != self.place():
            self.switches += 1
        if opened:
            self.opened.append((now, app))

    def _check(self):
        if self.broken:
            raise OSError("broken")

    def stretch(self):
        self._check()
        return None if self.app is None else (self.place(), self.clock() - self.since)

    def current(self):
        self._check()
        if self.app is None:
            return None
        return {"app": self.app, "project": self.project, "claude": self.project is not None,
                "since": self.since, "window": {"cls": self.cls, "df": "", "caption": ""}}

    def on_screen(self):
        self._check()
        if self.app is None:
            return None
        if self.project:
            total = self.totals["projects"].get(self.project, 0)
        else:
            total = self.totals["apps"].get(self.app, 0)
        return {"place": self.place(), "seconds": self.clock() - self.since,
                "since": self.since, "current": self.current(), "total": total}

    def recent_opened(self, within_s=600):
        self._check()
        return [(t, a) for t, a in self.opened if self.clock() - t <= within_s]

    def days_away(self, project, today=None):
        self._check()
        self.days_calls.append(project)
        return self.days.get(project)

    def today(self):
        self._check()
        return {"date": self.day, "apps": dict(self.totals["apps"]),
                "projects": dict(self.totals["projects"]), "switches": self.switches,
                "opened": {}}


class FakeStream:
    """A sound card that takes everything at once and keeps it; `when(n, do)`: call `do` (on the
    speaker's own thread) as soon as it has been given `n` samples in all."""
    latency = 0.0
    write_available = 0

    def __init__(self):
        self.writes: list[np.ndarray] = []
        self.total = 0
        self._when: list[tuple] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def when(self, samples: int, do) -> None:
        self._when.append((samples, do))

    def write(self, samples) -> None:
        self.writes.append(np.array(samples))
        self.total += len(samples)
        for item in [w for w in self._when if self.total >= w[0]]:
            self._when.remove(item)
            item[1]()

    def sound(self):
        return np.concatenate(self.writes)


class FakeKokoro:
    """A voice that takes 1000 samples a word."""

    def __init__(self):
        self.made: list[str] = []
        self.before = None

    def audio(self, text: str):
        n = 1000 * len(text.split())
        return (0.5 + 0.4 * np.sin(np.arange(n) / 7)).astype(np.float32)

    def create(self, text, **kwargs):
        if self.before:
            self.before(text)
        self.made.append(text)
        return self.audio(text), 24000


def make_speaker(stream, kokoro=None, **kwargs):
    """The real voice.Speaker, with its threads, on made-up hardware."""
    from voice import Speaker
    return Speaker(kokoro=kokoro or FakeKokoro(), open_stream=lambda: stream, **kwargs)
