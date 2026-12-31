"""The model's reply as it comes, dropped the moment Appy is cut off (talked_over.py): its next answer
needs the same server, so it's hung up on, also while it says nothing."""
from __future__ import annotations

import queue
import socket
import threading
from typing import Callable, Iterable, Iterator

LOOK_S = 0.03  # how often it's looked whether he was cut off


class CutOff(Exception):
    """He was cut off before the reply was whole. `text`: what the model had written of it."""
    text = ""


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

    def read():
        error = None
        try:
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
        if not ended.is_set() and streams:
            _hang_up(streams[0])


def _close(stream) -> None:
    try:
        stream.close()
    except Exception:
        pass  # it's gone either way


def _hang_up(stream) -> None:
    """Wake the thread that reads it: closing from here wouldn't, ending the connection does."""
    try:
        connection = stream.response.extensions["network_stream"].get_extra_info("socket")
        connection.shutdown(socket.SHUT_RDWR)
    except Exception:
        pass  # not a real one, or gone: its thread leaves at the next chunk
