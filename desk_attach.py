"""Attach a project's spec to the user's message when it names the project.

Same trick as note_attach.NoteAttacher, for the desk: when a message names a project
("how's dummy's wrist?"), its spec is read from the Mac and put in front of the message,
once per conversation (again after `changed`).

Appy's own spec is the desk project SELF. A question about him ("what version are you on?")
gets it without naming him; naming him only to address him ("hey appy, ...") doesn't.
"""
import json
import re
import threading

from note_attach import _keywords

SPEC_CAP = 1920  # chars, ~600 tokens
MORE = "(more: desk read)"

SELF = "appy"  # the desk project that is Appy himself
# A question about Appy himself: his version, model, context window, specs, updates
_ABOUT_SELF = re.compile(
    r"\byour\s+(?:\w+\s+){0,2}?(?:version|context|model|specs?|brain|build|release|update)\b"
    r"|\b(?:version|model|build)\b[^.?!]*\b(?:are you|you're|you are)\s+(?:on|running|using)\b"
    r"|\b(?:are you|you're|you are)\s+(?:on|running|using)\b[^.?!]*\b(?:version|model|build|latest|jv)"
    r"|\bcontext\b[^.?!]*\b(?:do|can) you\b"
    r"|\byou\s+(?:get\s+|got\s+|been\s+)?(?:updated|upgraded)\b(?!\s+(?:the|my|a|an|it|that|this)\b)"
    r"|\bjv\s*(?:\d|version)", re.I)
# "hey appy, ..." / "..., appy?": his name as a form of address, not as the project
_ADDRESS = re.compile(
    rf"^\W*(?:(?:hey|hi|hello|yo|ok|okay|oi|thanks|thank you)\s+{SELF}\b|{SELF}\s*,)"
    rf"|,\s*{SELF}\W*$", re.I)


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
        # The slug is always a key, even when it is a note stopword ("appy"): it is the
        # project's name
        projects = [(slug, _keywords(slug, str(p.get("title") or "")) | {slug.lower()})
                    for p in self.view.projects() if (slug := str(p.get("slug") or ""))]
        with self._lock:
            self._projects = projects

    def changed(self, slug: str) -> None:
        """The spec was edited: let it attach again."""
        with self._lock:
            self._attached.discard(slug)

    def attach(self, text: str) -> tuple[str, list[str]]:
        words = set(re.findall(r"[a-z0-9]+", _ADDRESS.sub(" ", text).lower()))
        if _ABOUT_SELF.search(text):
            words.add(SELF)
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
