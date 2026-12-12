"""Mermaid diagrams drawn on the laptop, as PNGs for the tablet (and the whiteboard, PR 4).

`render_mermaid` runs `mmdc` (@mermaid-js/mermaid-cli, installed project-locally under
tablet/mermaid/, see the README) with the system Google Chrome; puppeteer never downloads one
(tablet/mermaid/.puppeteerrc.cjs). Rendering is also the validation: a diagram that doesn't
parse fails with Mermaid's own error. `Diagrams.draw` gives the model one go at fixing it,
with that error (a side call, never in the chat); a second failure gives None, and the caller
shows the source as text with "couldn't draw this diagram". When mmdc itself can't draw
(not installed, won't start, too slow: MermaidUnavailable) there's nothing to fix, so no fix is
asked for. `Diagrams.drawer` gives one show() a time budget for all its diagrams.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent / "mermaid"
PUPPETEER_CONFIG = HERE / "puppeteer.json"
RENDER_TIMEOUT_S = 30.0
FIX_TIMEOUT_S = 20.0
SHOW_BUDGET_S = 45.0  # all the diagrams of one show(), fixes included
KILL_GRACE_S = 5.0  # after SIGTERM, before SIGKILL
ERROR_LINES = 6


class MermaidError(Exception):
    """The diagram couldn't be drawn; the message is mmdc's error (no stack trace)."""


class MermaidUnavailable(MermaidError):
    """mmdc couldn't draw at all (not installed, won't start, too slow): not the source's
    fault, so the model isn't asked to fix it."""


def mmdc_path() -> Path:
    env = os.environ.get("APPY_MMDC", "").strip()
    return Path(env) if env else HERE / "node_modules" / ".bin" / "mmdc"


def _run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess:
    """subprocess.run, but past `timeout` mmdc gets SIGTERM first: puppeteer then closes the
    Chrome it started (detached, so a SIGKILL would leave it running). SIGKILL only if it
    hangs on for KILL_GRACE_S. Raises subprocess.TimeoutExpired."""
    env = {**os.environ, "PUPPETEER_SKIP_DOWNLOAD": "1"}
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          env=env) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=KILL_GRACE_S)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _error(stderr: str) -> str:
    """Mermaid's message without the JavaScript stack under it."""
    lines = []
    for line in stderr.strip().splitlines():
        if re.match(r"\s+at\s|Parser\.\w+\s*\(|\w+\s*\((?:https?|file):", line):
            break
        if line.strip():
            lines.append(line.rstrip())
    text = "\n".join(lines[:ERROR_LINES]).strip()
    return re.sub(r"^Error:\s*", "", text) or "mmdc failed"


def render_mermaid(src: str, timeout: float = RENDER_TIMEOUT_S) -> bytes:
    """The diagram as PNG bytes (white background, 2x scale). Raises MermaidError."""
    if not src or not src.strip():
        raise MermaidError("the diagram is empty")
    mmdc = mmdc_path()
    if not mmdc.exists():
        raise MermaidUnavailable("the Mermaid renderer isn't installed (tablet/mermaid: npm ci)")
    with tempfile.TemporaryDirectory(prefix="appy-mermaid-") as tmp:
        src_path, out = Path(tmp) / "in.mmd", Path(tmp) / "out.png"
        src_path.write_text(src, encoding="utf-8")
        cmd = [str(mmdc), "-i", str(src_path), "-o", str(out), "-p", str(PUPPETEER_CONFIG),
               "-b", "white", "-s", "2", "-q"]
        try:
            done = _run(cmd, timeout)
        except subprocess.TimeoutExpired:
            raise MermaidUnavailable(f"drawing took longer than {timeout:.0f} s") from None
        except OSError as exc:
            raise MermaidUnavailable(f"couldn't run mmdc: {exc}") from None
        if done.returncode != 0:
            raise MermaidError(_error(done.stderr or done.stdout or ""))
        if not out.is_file() or not out.stat().st_size:
            raise MermaidError("mmdc made no image")
        return out.read_bytes()


class Diagrams:
    """Draws a Mermaid source, with one fix by the model when it doesn't parse.

    `render` is for tests; None is render_mermaid, which also gets what's left of the budget
    as its timeout."""

    def __init__(self, fix: Callable[[str, str], str | None] | None = None,
                 render: Callable[[str], bytes] | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.fix = fix
        self.render = render
        self.clock = clock

    def drawer(self, budget_s: float = SHOW_BUDGET_S) -> Callable[[str], bytes | None]:
        """A `draw` for one show(): all its diagrams share `budget_s`, and the ones left when
        it runs out aren't drawn (they show as text)."""
        deadline = self.clock() + budget_s
        return lambda src: self.draw(src, deadline=deadline)

    def _left(self, deadline: float | None) -> float:
        return float("inf") if deadline is None else deadline - self.clock()

    def _render(self, src: str, deadline: float | None) -> bytes:
        left = self._left(deadline)
        if left <= 0:
            raise MermaidUnavailable("out of time for diagrams")
        if self.render is None:
            return render_mermaid(src, timeout=min(RENDER_TIMEOUT_S, left))
        return self.render(src)

    def draw(self, src: str, deadline: float | None = None) -> bytes | None:
        """PNG bytes, or None when it can't be drawn. `deadline` (on self.clock) is a
        drawer()'s budget."""
        return self.draw_src(src, deadline)[0]

    def draw_src(self, src: str, deadline: float | None = None) -> tuple[bytes | None, str]:
        """(PNG, the source that drew it): the model's fix when the first try failed.
        (None, src) when it couldn't be drawn. (Shaped like feat/vision-whiteboard's.)"""
        try:
            return self._render(src, deadline), src
        except MermaidError as exc:
            error, unavailable = str(exc), isinstance(exc, MermaidUnavailable)
        print(f"[tablet] diagram didn't draw: {error.splitlines()[0] if error else '?'}")
        if self.fix is None or unavailable:
            return None, src
        if self._left(deadline) < FIX_TIMEOUT_S:  # no time for a fix and a second render
            return None, src
        try:
            fixed = self.fix(src, error)
        except Exception as exc:  # the model being down must not break showing the rest
            print(f"[tablet] couldn't ask for a fix: {type(exc).__name__}: {exc}")
            return None, src
        if not fixed or not fixed.strip():
            return None, src
        try:
            return self._render(fixed, deadline), fixed
        except MermaidError as exc:
            print(f"[tablet] the fixed diagram didn't draw either: {str(exc).splitlines()[0]}")
            return None, src


FIX_PROMPT = """This Mermaid diagram fails to render. Fix only what's needed to make it valid \
Mermaid (e.g. node ids with spaces need an id and a ["label"], quotes around labels with \
special characters). Keep the same diagram type, nodes, labels and arrows.

The error:
{error}

The diagram:
{src}

Answer with JSON: {{"mermaid": "<the fixed diagram, without ``` fences>"}}"""

FIX_SCHEMA = {"type": "object", "properties": {"mermaid": {"type": "string"}},
              "required": ["mermaid"], "additionalProperties": False}


def llm_fixer(llm) -> Callable[[str, str], str | None]:
    """A `fix` for Diagrams, as a side call to the model (taste.llm.JsonLLM)."""
    def fix(src: str, error: str) -> str | None:
        try:
            data = llm.complete_json(FIX_PROMPT.format(error=error, src=src), FIX_SCHEMA,
                                     timeout=FIX_TIMEOUT_S)
        except Exception as exc:
            print(f"[tablet] the diagram fix failed: {exc}")
            return None
        text = str(data.get("mermaid") or "").strip()
        text = re.sub(r"^```(?:mermaid)?\s*\n?|\n?```\s*$", "", text).strip()
        return text or None
    return fix
