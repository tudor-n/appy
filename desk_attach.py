"""Attach a project's spec to the user's message when it names the project.

Same trick as note_attach.NoteAttacher, for the desk: when a message names a project
("how's dummy's wrist?"), its spec is read from the Mac and put in front of the message,
once per conversation (again after `changed`).
"""
import json
import re
import threading

from note_attach import _keywords

SPEC_CAP = 1920  # chars, ~600 tokens
MORE = "(more: desk read)"


def _cap(text: str) -> str:
    if len(text) <= SPEC_CAP:
        return text
    room = SPEC_CAP - len(MORE) - 1
    cut = text[:room]
    if text[room] != "\n" and "\n" in cut:
        cut = cut[:cut.rindex("\n")]
    return cut.rstrip() + "\n" + MORE


def _empty(text: str) -> bool:
    """Nothing but (at most) the "# Title" line."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return not lines or (len(lines) == 1 and lines[0].lstrip().startswith("#"))


class SpecAttacher:
    def __init__(self, view):
        self.view = view
        self._lock = threading.Lock()
        self._projects: list[tuple[str, set[str]]] = []
        self._attached: set[str] = set()
        self.refresh()

    def refresh(self) -> None:
        """The project list changed: rebuild what messages are matched against."""
        projects = [(str(p["slug"]), _keywords(str(p["slug"]), str(p.get("title") or "")))
                    for p in self.view.projects() if p.get("slug")]
        with self._lock:
            self._projects = projects

    def changed(self, slug: str) -> None:
        """The spec was edited: let it attach again."""
        with self._lock:
            self._attached.discard(slug)

    def attach(self, text: str) -> tuple[str, list[str]]:
        words = set(re.findall(r"[a-z0-9]+", text.lower()))
        with self._lock:
            wanted = [s for s, keys in self._projects
                      if keys & words and s not in self._attached]
        blocks = []
        for slug in wanted:
            try:
                data = json.loads(self.view.client.read(slug, "spec"))
            except (ValueError, TypeError):
                continue
            body = str(data.get("text") or "").strip() if isinstance(data, dict) else ""
            if body and not _empty(body):
                blocks.append((slug, _cap(body)))
        if not blocks:
            return "", []
        slugs = [s for s, _ in blocks]
        with self._lock:
            self._attached.update(slugs)
        return "\n\n".join(
            f"[From the project notes (already read for you): spec '{s}':\n{b}]"
            for s, b in blocks), slugs

    def release(self, slugs: list[str]) -> None:
        """The turn failed: Appy never saw these specs."""
        with self._lock:
            self._attached.difference_update(slugs)
