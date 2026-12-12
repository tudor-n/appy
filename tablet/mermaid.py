"""Mermaid diagrams drawn on the laptop, as PNGs for the tablet (and the whiteboard, PR 4).

`render_mermaid` runs `mmdc` (@mermaid-js/mermaid-cli, installed project-locally under
tablet/mermaid/, see the README) with the system Google Chrome; puppeteer never downloads one
(tablet/mermaid/.puppeteerrc.cjs). Rendering is also the validation: a diagram that doesn't
parse fails with Mermaid's own error. `Diagrams.draw` gives the model one go at fixing it,
with that error (a side call, never in the chat); a second failure gives None, and the caller
shows the source as text with "couldn't draw this diagram".
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent / "mermaid"
PUPPETEER_CONFIG = HERE / "puppeteer.json"
RENDER_TIMEOUT_S = 30.0
FIX_TIMEOUT_S = 20.0
ERROR_LINES = 6


class MermaidError(Exception):
    """The diagram couldn't be drawn; the message is mmdc's error (no stack trace)."""


def mmdc_path() -> Path:
    env = os.environ.get("APPY_MMDC", "").strip()
    return Path(env) if env else HERE / "node_modules" / ".bin" / "mmdc"


def _run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess:
    env = {**os.environ, "PUPPETEER_SKIP_DOWNLOAD": "1"}
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)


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
        raise MermaidError("the Mermaid renderer isn't installed (tablet/mermaid: npm ci)")
    with tempfile.TemporaryDirectory(prefix="appy-mermaid-") as tmp:
        src_path, out = Path(tmp) / "in.mmd", Path(tmp) / "out.png"
        src_path.write_text(src, encoding="utf-8")
        cmd = [str(mmdc), "-i", str(src_path), "-o", str(out), "-p", str(PUPPETEER_CONFIG),
               "-b", "white", "-s", "2", "-q"]
        try:
            done = _run(cmd, timeout)
        except subprocess.TimeoutExpired:
            raise MermaidError(f"drawing took longer than {timeout:.0f} s") from None
        except OSError as exc:
            raise MermaidError(f"couldn't run mmdc: {exc}") from None
        if done.returncode != 0:
            raise MermaidError(_error(done.stderr or done.stdout or ""))
        if not out.is_file() or not out.stat().st_size:
            raise MermaidError("mmdc made no image")
        return out.read_bytes()


class Diagrams:
    """Draws a Mermaid source, with one fix by the model when it doesn't parse."""

    def __init__(self, fix: Callable[[str, str], str | None] | None = None,
                 render: Callable[[str], bytes] = render_mermaid):
        self.fix = fix
        self.render = render

    def draw(self, src: str) -> bytes | None:
        return self.draw_src(src)[0]

    def draw_src(self, src: str) -> tuple[bytes | None, str]:
        """(PNG, the source that drew it): the model's fix when the first try failed, so what's
        filed is the diagram that renders. (None, src) when it couldn't be drawn."""
        try:
            return self.render(src), src
        except MermaidError as exc:
            error = str(exc)
        print(f"[tablet] diagram didn't draw: {error.splitlines()[0] if error else '?'}")
        if self.fix is None:
            return None, src
        try:
            fixed = self.fix(src, error)
        except Exception as exc:  # the model being down must not break showing the rest
            print(f"[tablet] couldn't ask for a fix: {type(exc).__name__}: {exc}")
            return None, src
        if not fixed or not fixed.strip():
            return None, src
        try:
            return self.render(fixed), fixed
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
