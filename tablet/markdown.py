"""Markdown for the tablet, parsed on the laptop (the SM-T110 can't run a Markdown library).

The result is a list of plain blocks, not HTML: the page builds them out of text nodes, so
nothing typed or generated is ever parsed as markup there (ATLAS's rule 6). Covered: headings,
paragraphs, bullet and numbered lists, block quotes, fenced code, and inline bold, italic and
code. Anything else shows as its text. A fenced ```mermaid block goes to `draw` (src -> PNG
bytes, or None when it couldn't be drawn); without `draw` it shows as code.

Blocks:
  {"t": "h", "level": 1-3, "runs": [...]}   {"t": "p", "runs": [...]}
  {"t": "li", "runs": [...], "n": 3 | None}  {"t": "quote", "runs": [...]}
  {"t": "code", "text": "..."}               {"t": "img", "png": b"..."}
  {"t": "note", "text": "couldn't draw this diagram"}
A run is {"text": str, "b": bool, "i": bool, "code": bool}.
"""
import re
from typing import Callable

UNDRAWN = "couldn't draw this diagram"

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^\s*[-*+]\s+(.*)$")
_NUMBERED = re.compile(r"^\s*(\d{1,4})[.)]\s+(.*)$")
_QUOTE = re.compile(r"^\s*>\s?(.*)$")
_FENCE = re.compile(r"^\s*(```|~~~)\s*([\w-]*)")
# inline: `code`, **bold** / __bold__, *italic* / _italic_ (one level, no nesting inside code)
_INLINE = re.compile(r"`([^`]+)`|\*\*(.+?)\*\*|__(.+?)__|\*([^*\s][^*]*?)\*|(?<!\w)_([^_\s][^_]*?)_(?!\w)")


def runs(text: str) -> list[dict]:
    """The inline runs of one line or paragraph."""
    out: list[dict] = []

    def add(t: str, b=False, i=False, code=False):
        if not t:
            return
        if out and (out[-1]["b"], out[-1]["i"], out[-1]["code"]) == (b, i, code):
            out[-1]["text"] += t
        else:
            out.append({"text": t, "b": b, "i": i, "code": code})

    pos = 0
    for m in _INLINE.finditer(text):
        add(text[pos:m.start()])
        if m.group(1) is not None:
            add(m.group(1), code=True)
        elif m.group(2) is not None or m.group(3) is not None:
            add(m.group(2) or m.group(3), b=True)
        else:
            add(m.group(4) or m.group(5), i=True)
        pos = m.end()
    add(text[pos:])
    return out


def md_blocks(markdown: str, draw: Callable[[str], bytes | None] | None = None) -> list[dict]:
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[dict] = []
    para: list[str] = []

    def flush():
        if para:
            blocks.append({"t": "p", "runs": runs(" ".join(s.strip() for s in para))})
            para.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        fence = _FENCE.match(line)
        if fence:
            flush()
            mark, lang = fence.group(1), fence.group(2).lower()
            body = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(mark):
                body.append(lines[i])
                i += 1
            i += 1  # the closing fence (or past the end)
            src = "\n".join(body).strip("\n")
            if lang == "mermaid" and draw is not None:
                png = draw(src)
                if png:
                    blocks.append({"t": "img", "png": png})
                else:
                    blocks.append({"t": "code", "text": src})
                    blocks.append({"t": "note", "text": UNDRAWN})
            else:
                blocks.append({"t": "code", "text": src})
            continue
        if not line.strip():
            flush()
        elif m := _HEADING.match(line):
            flush()
            blocks.append({"t": "h", "level": min(3, len(m.group(1))), "runs": runs(m.group(2))})
        elif m := _BULLET.match(line):
            flush()
            blocks.append({"t": "li", "runs": runs(m.group(1).strip()), "n": None})
        elif m := _NUMBERED.match(line):
            flush()
            blocks.append({"t": "li", "runs": runs(m.group(2).strip()), "n": int(m.group(1))})
        elif m := _QUOTE.match(line):
            flush()
            blocks.append({"t": "quote", "runs": runs(m.group(1).strip())})
        else:
            para.append(line)
        i += 1
    flush()
    return blocks
