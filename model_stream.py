"""The model's reply as it comes, dropped the moment Appy is cut off (talked_over.py): its next answer
needs the same server, so it's hung up on, also while it says nothing."""
from __future__ import annotations

import contextlib
import queue
import socket
import threading
from typing import Callable, Iterable, Iterator

LOOK_S = 0.03  # how often it's looked whether he was cut off


class CutOff(Exception):
    """He was cut off before the reply was whole. `text`: what the model had written of it."""
    text = ""


class Line:
    """The connection a thread's request runs over, to end it from another: also while the server reads
    the prompt, before there's a response to ask for it. Known for a client given to `note_sockets`."""

    def __init__(self):
        self.gone = False  # hung up: nothing more is sent, so the client's own retry isn't either
        self._stream = None
        self._lock = threading.Lock()

    def sends_on(self, stream) -> None:
        with self._lock:
            if self.gone:
                raise ConnectionAbortedError("hung up")
            self._stream = stream

    def hang_up(self) -> None:
        with self._lock:
            self.gone = True
            if self._stream is not None:
                _shut(self._stream)


_here = threading.local()


@contextlib.contextmanager
def on(line: Line):
    """What this thread asks for meanwhile runs over `line`."""
    _here.line = line
    try:
        yield
    finally:
        _here.line = None


def hung_up() -> bool:
    """This thread's request was dropped: not one to try again."""
    line = getattr(_here, "line", None)
    return line is not None and line.gone


def note_sockets(client) -> None:
    """Have an httpx client tell the thread's Line which connection each request is sent on, new or
    kept. Its transport doesn't let a network backend in, so it goes in underneath."""
    try:
        pool = client._transport._pool
        pool._network_backend = _Backend(pool._network_backend)
    except AttributeError as e:  # another version: then it's hung up on once the headers are in
        print(f"[model] can't be hung up on early: {e}", flush=True)


class _Backend:
    def __init__(self, backend):
        self._backend = backend

    def __getattr__(self, name):
        return getattr(self._backend, name)

    def connect_tcp(self, *args, **kwargs):
        return _noted(self._backend.connect_tcp(*args, **kwargs))


def _noted(stream):
    write, start_tls = stream.write, stream.start_tls

    def noted_write(*args, **kwargs):
        if line := getattr(_here, "line", None):
            line.sends_on(stream)
        return write(*args, **kwargs)
    stream.write = noted_write
    stream.start_tls = lambda *args, **kwargs: _noted(start_tls(*args, **kwargs))
    return stream


def until_cut(start: Callable[[], Iterable], cut: threading.Event | None) -> Iterator:
    """The chunks of `start()`, a request to the model; CutOff once `cut` is set, unless the whole
    of it is in. Read on a thread of its own: nothing else gets out of a read that waits."""
    if cut is None:
        yield from start()
        return
    if cut.is_set():
        raise CutOff()
    chunks: queue.SimpleQueue = queue.SimpleQueue()
    left, ended = threading.Event(), threading.Event()
    streams: list = []
    line = Line()

    def read():
        error = None
        try:
            with on(line):
                streams.append(start())
            for chunk in streams[0]:
                if left.is_set():
                    break
                chunks.put((chunk, None))
        except Exception as e:  # raised where the reply is read, unless nobody does any more
            error = e
        finally:
            if left.is_set() and streams:
                _close(streams[0])
            ended.set()
            chunks.put((None, error or StopIteration))
    threading.Thread(target=read, name="model", daemon=True).start()
    try:
        while True:
            if cut.is_set() and not ended.is_set():
                raise CutOff()
            try:
                chunk, over = chunks.get(timeout=LOOK_S)
            except queue.Empty:
                continue
            if over is StopIteration:
                return
            if over is not None:
                raise CutOff() if cut.is_set() else over
            yield chunk
    finally:
        left.set()
        if not ended.is_set():  # wake the thread that reads it: closing from here wouldn't
            line.hang_up()
            if streams:
                _shut(getattr(getattr(streams[0], "response", None), "extensions", {}).get("network_stream"))


def _close(stream) -> None:
    try:
        stream.close()
    except Exception:
        pass  # it's gone either way


def _shut(stream) -> None:
    try:
        stream.get_extra_info("socket").shutdown(socket.SHUT_RDWR)
    except Exception:
        pass  # not a real one, or gone: its thread leaves at the next chunk
