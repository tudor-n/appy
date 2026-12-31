"""Append-only JSONL record of one run of Appy: the raw source of truth for memory.

One JSON object per line, flushed after every write, so a crash (even kill -9) leaves
a valid file with everything up to the last event. Logging must never break a turn:
the first write error disables the logger and later calls do nothing.
"""
import fcntl
import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

LOG_VERSION = 1
MAX_TOOL_RESULT_CHARS = 4096


def default_logs_dir() -> Path:
    return Path(os.getenv("APPY_LOG_DIR") or "~/.local/share/appy/logs").expanduser()


class SessionLogger:
    def __init__(
        self,
        logs_dir: Path,
        now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
    ):
        self._now = now
        self.session_id = now().strftime("%Y-%m-%d_%H%M%S")
        self.path = Path(logs_dir) / f"{self.session_id}.jsonl"
        self._lock = threading.Lock()
        self._file = None
        self._seq = 0
        self._disabled = False
        self._closed = False

    def start(self, model: str, effort: str) -> None:
        self._write("session_start", model=model, effort=effort)

    def user(self, text: str, source: str) -> None:
        self._write("user", text=text, source=source)

    def assistant(self, text: str, expression: str) -> None:
        self._write("assistant", text=text, expression=expression)

    def tool_call(self, call_id: str, name: str, args: str, pinned_from: dict | None = None) -> None:
        """`pinned_from`: the model's own values of args the agent overrode (Agent._pin)."""
        extra = {"pinned_from": pinned_from} if pinned_from is not None else {}
        self._write("tool_call", call_id=call_id, name=name, args=args, **extra)

    def tool_result(self, call_id: str, name: str, result: str) -> None:
        extra = {}
        if len(result) > MAX_TOOL_RESULT_CHARS:
            result = result[:MAX_TOOL_RESULT_CHARS]
            extra["truncated"] = True
        self._write("tool_result", call_id=call_id, name=name, result=result, **extra)

    def launch(self, first_word_s: float, fixed: str, facts: str) -> None:
        """How long his first word took, and which prompt he had (prompt_parts.py fingerprints:
        one that changed since the last launch says why it was slow)."""
        self._write("launch", first_word_s=round(first_word_s, 2), fixed=fixed, facts=facts)

    def compaction(self, summary: str) -> None:
        self._write("compaction", summary=summary)

    def forced_cut_off(self, name: str, reason: str, output: str) -> None:
        """A forced round (tools.ForcedCall) was stopped before it finished a call: `reason`
        "length" (it hit its max_tokens) or "timeout" (the model went quiet); `output` is
        what it had written, kept to find out why it ran away."""
        extra = {}
        if len(output) > MAX_TOOL_RESULT_CHARS:
            output = output[:MAX_TOOL_RESULT_CHARS]
            extra["truncated"] = True
        self._write("forced_cut_off", name=name, reason=reason, output=output, **extra)

    def written_call(self, name: str, retried: bool, output: str, ran: bool = False) -> None:
        """The model wrote a call to `name` out as text instead of making it; `ran`: its
        arguments were read and the call made; `retried`: the round was repeated, forced.
        `output` is what it wrote."""
        self._write("written_call", name=name, retried=retried, ran=ran,
                    output=output[:MAX_TOOL_RESULT_CHARS])

    def claim(self, user: str, reply: str, unbacked: bool | None, claim: str, why: str,
              tool: str = "") -> None:
        """claims.py's verdict on a reply from a turn without a call: `unbacked`, it says he did or
        will do something (`claim`); None, it wasn't judged (`why` says). `tool`: the one that makes it true, called next. Written after the reply, maybe during the next turn."""
        self._write("claim", user=user, reply=reply, unbacked=unbacked, claim=claim, why=why, tool=tool)

    def cut_off(self, text: str, hush: str = "") -> None:
        """Tudor talked over him, with `hush` if it was only that: `text` is all that was heard of what
        he said this turn, whatever its `assistant` events say."""
        self._write("cut_off", text=text, hush=hush)

    def turn_error(self, error: str, reply: str) -> None:
        """The turn failed and was rolled back from the history; `reply` is the
        apology the user saw instead of an answer."""
        self._write("turn_error", error=error, reply=reply)

    def end(self, reason: str) -> None:
        self._write("session_end", reason=reason)
        with self._lock:
            self._closed = True
            if self._file:
                try:
                    os.fsync(self._file.fileno())
                    self._file.close()
                except Exception as exc:
                    print(f"[log] close failed: {type(exc).__name__}: {exc}")
                self._file = None

    def _write(self, kind: str, **fields) -> None:
        with self._lock:
            # closed: a background write (claims.py) after end() would open the file again, and
            # once it's uploaded and deleted that leaves a stray log the Mac refuses at every start
            if self._disabled or self._closed:
                return
            self._seq += 1
            event = {"v": LOG_VERSION, "seq": self._seq, "ts": self._now().isoformat(),
                     "type": kind, **fields}
            try:
                if self._file is None:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self._file = open(self.path, "a", encoding="utf-8")
                    # Held until the log is closed (or the process dies), so another
                    # Appy's leftover upload can tell this log is still being written
                    try:
                        fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError:
                        pass
                self._file.write(json.dumps(event, ensure_ascii=False) + "\n")
                self._file.flush()
            except OSError as exc:
                self._disable(exc)
            except Exception as exc:  # e.g. text that can't be encoded: skip just this event
                print(f"[log] skipped {kind} event: {type(exc).__name__}: {exc}")

    def _disable(self, exc: OSError) -> None:
        self._disabled = True
        print(f"[log] disabled: {exc}")


class NullLogger:
    """Same interface as SessionLogger; records nothing."""

    def start(self, model: str, effort: str) -> None: ...
    def user(self, text: str, source: str) -> None: ...
    def assistant(self, text: str, expression: str) -> None: ...
    def tool_call(self, call_id: str, name: str, args: str, pinned_from: dict | None = None) -> None: ...
    def tool_result(self, call_id: str, name: str, result: str) -> None: ...
    def launch(self, first_word_s: float, fixed: str, facts: str) -> None: ...
    def compaction(self, summary: str) -> None: ...
    def forced_cut_off(self, name: str, reason: str, output: str) -> None: ...
    def written_call(self, name: str, retried: bool, output: str, ran: bool = False) -> None: ...
    def claim(self, user: str, reply: str, unbacked: bool | None, claim: str, why: str,
              tool: str = "") -> None: ...
    def cut_off(self, text: str, hush: str = "") -> None: ...
    def turn_error(self, error: str, reply: str) -> None: ...
    def end(self, reason: str) -> None: ...
