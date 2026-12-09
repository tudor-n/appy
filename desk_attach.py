"""Attach a project's spec to the user's message when it names the project.

Same trick as note_attach.NoteAttacher, for the desk: when a message names a project
("how's dummy's wrist?"), its spec is read from the Mac and put in front of the message,
once per conversation (again after `changed`).

Appy's own spec is the desk project SELF. His name alone never attaches it: he is called by
name in nearly every greeting and command ("hi there appy", "appy stop the music"), and a
spec attaches once per conversation, so a greeting would use it up. It attaches for a
question about him ("what version are you on?") or an explicit mention of the project
("appy's spec", "a task for appy").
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
    # "your version / context window / latest updates", not "your favorite model of car",
    # "your update on the print", "your build plan"
    r"\byour\s+(?:(?:current|latest|new|newest|next|future|old|previous|own|actual|real|exact)\s+)?"
    r"(?:version|context(?:\s+window)?|model|specs?|brain|build|release|updates?|upgrades?|project)\b"
    r"(?!\s+(?:of|on|for|about|answer|plan|to)\b)"
    # "what version are you on?", "what model are you?", not "which model of printer are you using"
    r"|\b(?:version|model|build|llm)\s+(?:are\s+you|you're|you\s+are)\b"
    r"(?:\s+(?:on|running|using|based)\b|\s*(?:[?.!]|$))"
    r"|\b(?:are you|you're|you are)\s+(?:on|running|using)\b[^.?!]{0,25}?\b(?:version|model|build|latest|jv)"
    r"|\b(?:are you|you're|you are)\s+up\s+to\s+date\b"
    r"|\bcontext\s+window\b"
    r"|\bcontext\b[^.?!]*\b(?:do|can) you\b"
    # "did you get updated?", "when were you last updated?", not "you updated the list?"
    r"|\byou\s+(?:last\s+|get\s+|got\s+|been\s+)?(?:updated|upgraded)\b"
    r"(?!\s+(?:the|my|a|an|it|that|this|about|on|with)\b)"
    r"|\byou\s+(?:get|got|had|have)\s+an?\s+(?:update|upgrade)\b(?!\s+(?:on|about|from|for)\b)"
    r"|\bjv\s*(?:\d|version)", re.I)
# An explicit mention of his project: "appy's spec", "the appy project", "a task for appy"
_NAMES_SELF = re.compile(
    rf"\b{SELF}'?s\s+(?:spec|specs|notes?|tasks?|to-?dos?|journal|project|desk)\b"
    rf"|\b{SELF}\s+(?:project|spec|specs|journal)\b"
    rf"|\b(?:for|about)\s+(?:the\s+)?{SELF}\b"
    rf"|\b(?:open|bring up|pull up)\s+(?:the\s+)?{SELF}\b"
    rf"|\b(?:left|work|working|tasks?|notes?)\s+on\s+(?:the\s+)?{SELF}\b"
    rf"|\bhow'?s\s+(?:the\s+)?{SELF}\s+(?:project\s+)?(?:going|coming)\b", re.I)


def _in_a_list(others: list[str]):
    """His name listed with other projects: "open fifi, dummy, appy", "fifi and appy"."""
    if not others:
        return None
    o = "|".join(re.escape(s) for s in others)
    return re.compile(rf"\b(?:{o})\s*,\s*(?:{o})\s*(?:,|\band\b|&)\s*{SELF}\b"
                      rf"|\b(?:{o})\s+(?:and|&)\s+{SELF}\b", re.I)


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
        # The slug is always a key, even when it is a note stopword: it is the project's
        # name. Except SELF's: see the module docstring.
        projects = [(slug, _keywords(slug, str(p.get("title") or "")) | ({slug.lower()} - {SELF}))
                    for p in self.view.projects() if (slug := str(p.get("slug") or ""))]
        in_a_list = _in_a_list([s for s, _ in projects if s != SELF])
        with self._lock:
            self._projects, self._in_a_list = projects, in_a_list

    def changed(self, slug: str) -> None:
        """The spec was edited: let it attach again."""
        with self._lock:
            self._attached.discard(slug)

    def attach(self, text: str) -> tuple[str, list[str]]:
        words = set(re.findall(r"[a-z0-9]+", text.lower()))
        with self._lock:
            me = bool(_ABOUT_SELF.search(text) or _NAMES_SELF.search(text)
                      or (self._in_a_list and self._in_a_list.search(text)))
            wanted = [s for s, keys in self._projects
                      if (keys & words or (me and s == SELF)) and s not in self._attached]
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
