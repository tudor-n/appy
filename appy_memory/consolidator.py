"""The consolidator: learns durable facts from finished sessions, as proposals.

For each window of a session's transcript:
  1. route:   which notes (if any) does this conversation add durable facts to?  (JSON)
  2. rewrite: each routed note in full, with the new facts folded in.             (markdown)
Code checks every rewrite (title and gist kept, bullets only, under the cap, actually
changed) and stores it in pending/<slug>.json for the user to accept in the overlay.
A fact filed in the desk stays out of memory, but one filed in a project's journal can still
correct a note: replace or remove a line it shows is no longer true, never add one.
Nothing here writes memory/ itself.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .llm import LLM, BadRequest, EmptyOutput, LLMError, ModelCrashed
from .vault import (_SLUG, CORE, CORE_CAP, NOTE_CAP, NoteFormatError, VaultError, _gist,
                    _match_key, _one_line, check_lines, check_note, estimate_tokens)

MAX_ROUTED = 3
MAX_REFRESHES = 3  # redos in a row for a proposal whose note keeps changing
# Tries for a window that crashes LM Studio (e.g. out of GPU memory) before it's skipped,
# so one window the Mac can't handle doesn't hold up every later session forever
MAX_CRASHES = 3
# The window size proposals made before it was stored with them were cut at
LEGACY_WINDOW_TOKENS = 5000

# route answers in plain lines, not JSON: under LM Studio's JSON grammar Gemma looped inside
# a free-text field ("wayte-1234567890: ..."), and without one it could only name notes, so
# every note's rewrite got the whole window and took every fact in it (2026-12-02)
ROUTE_PROMPT = """\
You maintain the long-term memory of Appy, the desktop assistant of a person named Tudor. \
The memory is a set of short notes: a core note about Tudor himself, and one note per \
project or topic.

Read the conversation below (U is Tudor, A is Appy) and list the new durable facts in it, \
each with the note it belongs in.

Only durable facts count:
- who Tudor is, his life, and the people and things around him
- his standing preferences and routines
- his projects: ideas, plans, decisions and the reasons for them, what a project is and is for, \
and how Tudor feels about it. This includes projects that are hypothetical, planned or not \
built yet. Specs, part numbers, measurements, versions, tasks, reminders and dates are NOT \
memory facts: they live in Tudor's desk, not in these notes.
- facts about Appy itself that Tudor tells it (its name, what it is for)
A fact counts if Tudor said it, even in passing ("one more idea: ..."), or answered \
Appy's question with it. When the conversation shows a memory_remember call, only the \
text inside that call was saved: other facts Tudor mentioned, even in the same message, \
still count. A tool result that names a note and a line means that line is already saved.
Ignore small talk, jokes, questions, Appy's own opinions and suggestions, one-off requests \
(play this, turn that on), live data (weather, time), and anything the memory already says. \
Never list a fact that is on the forgotten list.

Write one line per fact, exactly like this:
<slug>: <the fact as one short sentence in the third person, e.g. "Tudor's ..." or "The suit uses ...">
The slug is "core" for a fact about Tudor himself, an existing note's slug for a fact about \
its topic, or, for a new project or topic no note covers, a new short slug (lowercase \
letters, digits and dashes) followed by its title in brackets: \
"bench-psu (Bench PSU): Tudor's bench PSU is a Korad."
A note can have several facts, one line each. You only see each note's one-line gist, not \
its full text: when you can't tell whether the memory already has a fact, list it anyway, \
the next step drops anything already there.
Most conversations have no new durable facts: then write only NONE.

NOTE INDEX (slug | title | gist | updated):
{index}

CORE NOTE:
{core}

FORGOTTEN (never add these back):
{forgotten}

CONVERSATION:
{window}
"""

NOTE_FORMAT = (
    '- The first line is "# {title}" and the second line is "> " plus a one-line description '
    "under 120 characters that names what it is and its key parts, e.g. \"> Tudor's servo "
    "robot: ESP32, MG996R servos, PCA9685 driver\" (never a generic \"Information "
    "regarding ...\"). Update it when the facts change. Keep both lines."
)
CORE_FORMAT = "- This is the core note about Tudor himself: bullets only, no title or description."

REWRITE_PROMPT = """\
You are updating one note in the long-term memory of Appy, the desktop assistant of a \
person named Tudor.

{task}{focus}

Rules:
{format_rule}
- Facts are "- " bullets: one short fact each, in the third person ("Tudor's ...", \
"The suit uses ...").
{keep_rule}
- Only add facts Tudor stated or confirmed. Don't add small talk, questions, Appy's \
suggestions or opinions, live data, or anything on the forgotten list.
- Don't repeat a fact the note already has. If there is nothing new, output the note \
exactly as it is.
- Keep the whole note under {words} words.
- Output only the note, then one last line: SUMMARY: <what changed, under 15 words>

FORGOTTEN (never add these back):
{forgotten}

CURRENT NOTE:
{current}

CONVERSATION:
{window}
"""

TASK = ("Rewrite the note so it also contains the new durable facts from the conversation below "
        "(U is Tudor, A is Appy).")
TASK_FIXES = ("Correct the note where the news below shows it is no longer true. Add nothing else from "
              "the conversation (U is Tudor, A is Appy).")

# What a rewrite is told about its note and the others this window updates (seen live: with
# the whole window and no topic, three notes each took every fact in it)
FOCUS = """
This note is about: {about}. Only add facts about that, even when the conversation has \
others. {elsewhere}"""
FOCUS_NOTE = "Facts about Tudor himself go to the core note, not here."
FOCUS_CORE = "Facts about one of Tudor's projects or topics go to its own note, not here."
FOCUS_OTHERS = """
This conversation also updates these notes; their facts go there, not here:
{others}"""
KEEP_RULE = ("- Keep every existing fact unless the conversation changes or contradicts it; then "
             "replace the old fact with the new one instead of keeping both.")
# With route's facts the rule names them: "jv stands for Jarvis Version" took "Appy is on
# jv4.1.3" with it (replayed 2026-12-03), the conversation having mentioned an older version
KEEP_RULE_FACTS = ("- Keep every existing fact as it is, unless one of the new facts above "
                   "changes or contradicts it; then replace the old fact with the new one "
                   "instead of keeping both.")
FOCUS_FACTS = """
The new facts for this note (add only these; the conversation is there to word them right):
{facts}"""
KEEP_RULE_FIXES = ("- Keep every line the news above doesn't contradict exactly as it is, word for "
                   "word. If the description no longer holds, correct it too.")
# The WAS lines tell a line removed on purpose from one the model lost (see _put_back)
FOCUS_FIXES = """
These were filed in the project's journal, so don't add them. If one shows that an existing \
line is no longer true, replace or remove that line; otherwise leave the note exactly as it is:
{fixes}
For each line you replaced or removed because of these, write one line after the note, before \
the SUMMARY line: WAS: <the old line, copied exactly>"""
CORE_ABOUT = "Tudor himself: who he is, his life, the people around him, his standing preferences"

# Words that don't make two facts different: "one of Tudor's favorite songs" reworded as
# "one of his favorite songs" says the same thing
_FILLER = frozenset("""
a an the and or of to in on at for with by from as is are was were be been it its this that
these those he him his she her they them their tudor tudors appy appys
""".split())


def _words(line: str) -> frozenset:
    """A fact's meaningful words: lowercase, no punctuation or filler, plural "s" off."""
    out = set()
    for w in re.findall(r"[a-z0-9]+(?:'[a-z]+)?", line.casefold().replace("\u2019", "'")):
        w = w.replace("'s", "").replace("'", "")
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        if w and w not in _FILLER:
            out.add(w)
    return frozenset(out)


def _adds_nothing(new: str, old: str) -> bool:
    """Whether bullet `new` says nothing bullet `old` doesn't: all its meaningful words are
    in `old`. "Tudor doesn't like Slayer" adds nothing to the music note's 'Dislike: Tudor
    doesn't like "Slayer"'; "Dummy uses MG996R servos" does to "Fifi uses MG996R servos",
    "uses 24 V" to "uses 12 V", and "Dummy uses MG996R servos at 6 V" to "Dummy uses servos"."""
    wn = _words(new)
    return bool(wn) and wn <= _words(old)


SHORTER = ("That note is too long. Write a shorter version, under {words} words: merge related facts and "
           "drop the least important ones. Same format, ending with the SUMMARY line.")

# The rewrite sees the whole window, so it can put back a spec route left out (seen live:
# "a helmet HUD using a Raspberry Pi Zero 2 W and a 1.3 inch OLED")
SPECS_OUT = ("These lines hold part numbers, measurements or versions ({values}):\n{lines}\n"
             "Those live in Tudor's desk, not in memory. Write the note again with them left "
             "out: keep the idea or plan each line is about, said without the exact values, and "
             "drop a line that is only a spec. Same format, ending with the SUMMARY line.")


class Rejected(Exception):
    """The model's output failed a check; nothing is saved."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _listed(lines: list[str]) -> str:
    return "\n".join(lines) if lines else "(none)"


def _dump(path: Path | None, prompt: str, outputs: list[str]) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        body = prompt + "".join(f"\n\n--- output {i + 1}\n{out}" for i, out in enumerate(outputs))
        path.write_text(body, encoding="utf-8")
    except OSError as exc:
        print(f"[consolidator] couldn't write dump {path}: {exc}", flush=True)


# desk_add calls in a window: `A called desk_add({"kind": ..., "text": "..."` (the args may be cut
# short, so the text is pulled out with a regex, not json.loads)
_DESK_ADD = re.compile(r'A called desk_add\((.*)')
# (no closing quote needed: a call the transcript cut short still counts, up to the cut)
_DESK_TEXT = re.compile(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)')
_DESK_KIND = re.compile(r'"kind"\s*:\s*"(\w+)"')


def desk_adds(window: str) -> list[tuple[str, str]]:
    """(kind, text) of every desk_add call the live model made in this window; the kind is
    "" when the call doesn't show one."""
    out = []
    for line in window.splitlines():
        m = _DESK_ADD.search(line)
        t = _DESK_TEXT.search(m.group(1)) if m else None
        if t:
            text = re.sub(r"…\)?$", "", t.group(1))
            kind = _DESK_KIND.search(m.group(1))
            out.append((kind.group(1) if kind else "",
                        re.sub(r'\\(["\\n])', lambda e: "\n" if e[1] == "n" else e[1], text)))
    return out


def desk_texts(window: str) -> list[str]:
    """The text of every desk_add call the live model made in this window."""
    return [text for _, text in desk_adds(window)]


# A part number (MG996R, KA3005P), a version (v4), a dotted number (4.2, 1.3) or a number
# with a unit (20 kg, 6 V): a project fact holding one is a spec, and specs live in the desk.
# Bare numbers ("3 times", "2 exams") don't count. (tools.py has the same rule for live turns)
_UNITS = r"(?:V|A|mA|mAh|W|mm|cm|m|kg|g|GB|MB|TB|Hz|rpm|%|\u00b0|volts?|amps?)"
_EXACT_VALUE = re.compile(
    r"[A-Z]{2,}\d|\bv\d|\d+\.\d+|\b\d+(?:\.\d+)?\s?" + _UNITS + r"(?![A-Za-z])")
# ...unless the fact gives a reason or an idea: memory keeps those, numbers and all ("Tudor
# wants the suit under 5 kg so he can wear it all day")
_REASON = re.compile(r"\b(?:because|so that|so (?:he|she|it|they|tudor)|since|ideas?|inspired"
                     r"|hopes?|dreams?|reasons?|why)\b", re.IGNORECASE)

# "- `slug` (Title): fact", the dash, backticks and title optional
_ROUTE_LINE = re.compile(r"^\s*(?:[-*]\s+)?`?([^`:()]+?)`?\s*(?:\(([^()]*)\))?\s*:\s*(.+?)\s*$")


def _file(notes: dict[str, dict], key: str, slug: str, title: str, fact: str,
          existing: set[str]) -> None:
    """Put `fact` in `notes` under its note's `key` ("facts" or "fixes")."""
    if slug not in notes:
        if len(notes) == MAX_ROUTED:  # bounds the rewrites one window can cost
            print(f"[consolidator] route: over {MAX_ROUTED} notes, dropped "
                  f"{slug}: {fact}", flush=True)
            return
        if slug == CORE:
            title = "Core"
        elif not title:
            title = slug.replace("-", " ").capitalize()
        notes[slug] = {"slug": slug, "new": slug != CORE and slug not in existing,
                       "title": title, "facts": [], "fixes": []}
    if fact not in notes[slug][key]:
        notes[slug][key].append(fact)


def route(llm: LLM, index: str, core: str, forgotten: list[str], window: str,
          existing: set[str], dump: Path | None = None) -> tuple[list[dict], int]:
    """The notes this window should update, as [{slug, new, title, facts, fixes}] (at most
    MAX_ROUTED, in the order the model named them), and tokens used. `fixes`: facts filed in
    a project's journal, which may only correct a note that exists; notes with nothing else
    come last, so they never take a new fact's place."""
    prompt = ROUTE_PROMPT.format(index=index or "(no notes yet)", core=core or "(empty)",
                                 forgotten=_listed(forgotten), window=window)
    try:
        out, tokens = llm.chat([{"role": "user", "content": prompt}], temperature=0.1,
                               max_tokens=600)
    except (EmptyOutput, BadRequest) as exc:  # retrying the same request won't help
        _dump(dump, prompt, [""])
        raise Rejected(f"route: {exc}")
    _dump(dump, prompt, [out])
    notes: dict[str, dict] = {}
    parsed = False
    filed = [(kind, _words(t)) for kind, t in desk_adds(window)]
    fixes: list[tuple[str, str, str]] = []
    for line in out.splitlines():
        if line.strip().strip(".").upper() == "NONE":
            parsed = True
            continue
        m = _ROUTE_LINE.match(line)
        if not m:
            continue
        slug, title, fact = m.group(1).strip().lower(), (m.group(2) or "").strip(), m.group(3)
        if not _SLUG.match(slug):
            continue
        parsed = True
        fact = _one_line(fact.strip("\"'` "))
        if not fact:
            continue
        fw = _words(fact)
        kinds = {kind for kind, dw in filed if len(fw & dw) >= max(1, len(fw) / 2)}
        if kinds == {"journal"} and (slug == CORE or slug in existing):
            fixes.append((slug, title, fact))
        elif kinds:
            print(f"[consolidator] route: already in the desk, dropped {slug}: {fact}", flush=True)
        else:
            _file(notes, "facts", slug, title, fact, existing)
    for slug, title, fact in fixes:
        _file(notes, "fixes", slug, title, fact, existing)
    if not parsed and out.strip():
        raise Rejected("route: no fact lines in the answer")
    return list(notes.values()), tokens


def _split_output(out: str) -> tuple[list[str], str]:
    lines = [l.rstrip() for l in out.strip().splitlines() if not l.strip().startswith("```")]
    summary = ""
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].strip().upper().startswith("SUMMARY:"):
            summary = lines[i].strip()[len("SUMMARY:"):].strip()
            del lines[i]
            break
    while lines and not lines[-1].strip():
        lines.pop()
    while lines and not lines[0].strip():
        lines.pop(0)
    return lines, summary


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


_WAS = re.compile(r"^\s*(?:[-*]\s+)?WAS:\s*(?:[-*]\s+)?(.*)$")


def _split_was(lines: list[str]) -> tuple[list[str], set[str]]:
    """`lines` without the answer's "WAS: <old line>" lines, and those old lines' keys."""
    was = [m.group(1) for m in map(_WAS.match, lines) if m]
    return ([l for l in lines if not _WAS.match(l)],
            {_match_key("- " + w.strip("\"'` ")) for w in was} | {_match_key("- " + w) for w in was})


def _focus(slug: str, about: str, others: list[str], facts: list[str],
           fixes: list[str] | tuple = ()) -> str:
    if slug == CORE:
        about = about or CORE_ABOUT
    text = FOCUS.format(about=about.rstrip(". "), elsewhere=FOCUS_CORE if slug == CORE else FOCUS_NOTE) if about else ""
    if others:
        text += FOCUS_OTHERS.format(others="\n".join(f"- {o}" for o in others))
    if fixes:
        text += FOCUS_FIXES.format(fixes="\n".join(f"- {f}" for f in fixes))
    if facts:
        text += FOCUS_FACTS.format(facts="\n".join(f"- {f}" for f in facts))
    return text


def _filtered(lines: list[str], current: str | None, elsewhere: list[str]) -> list[str]:
    """`lines` without the new bullets another note already has."""
    old = {_match_key(l) for l in (current or "").splitlines()}
    others = [l for l in elsewhere if l.strip().startswith("- ")]
    return [l for l in lines
            if not (l.startswith("- ") and _match_key(l) not in old
                    and any(_adds_nothing(l, o) for o in others))]


# Words that say how something stands, and words too common to tie a line to a correction
_STATE = frozenset("""
finished done ready complete completed built working work run running fixed broken broke dead
fail failed failing stopped installed
""".split())
_LIGHT = frozenset("""
has have had use used using do doe did not no isnt doesnt now new again still already fully
""".split())


def _bears_on(line: str, fixes: list[str] | tuple, name: frozenset) -> bool:
    """Whether a correction in `fixes` can be about `line`: they name the same thing, other
    than the project itself (`name`), or the line only says how the whole project stands
    ("The rover is finished"). "The rover has four wheels" isn't about a broken pump."""
    loose = _STATE | _LIGHT | name
    words = _words(line)
    return (any((words & _words(f)) - loose for f in fixes)
            or (bool(words & _STATE) and words <= loose))


def _closer(line: str, fixes: list[str] | tuple, facts: list[str] | tuple) -> bool:
    """Whether `line` says more of one of `fixes` than of any of `facts`."""
    def most(said) -> float:
        return max((len(_words(line) & _words(f)) / max(1, len(_words(f))) for f in said), default=0)

    return most(fixes) > most(facts)


def _as_it_was(lines: list[str], current: str) -> list[str]:
    """`lines` with every bullet that only rewords an old one (case, filler, punctuation)
    put back to the old wording: a correction leaves the other lines alone."""
    old = [l for l in current.splitlines() if l.startswith("- ")]
    out: list[str] = []
    for line in lines:
        if line.startswith("- "):
            same = ([o for o in old if _match_key(o) == _match_key(line)]
                    or [o for o in old if _words(line) and _words(o) == _words(line)])
            line = same[0] if same else line
            if same and line in out:
                continue
        out.append(line)
    return out


def _header_as_it_was(lines: list[str], current: str) -> list[str]:
    """`lines` with the note's own title, and its own description unless that says how
    something stands or repeats a line that went: only then can a correction change it."""
    head, bullets = current.splitlines()[:2], {_match_key(l) for l in lines if l.startswith("- ")}
    if len(head) < 2 or not head[1].startswith("> "):
        return lines
    copied = _match_key("- " + head[1][2:])
    went = (copied not in bullets
            and copied in {_match_key(l) for l in current.splitlines() if l.startswith("- ")})
    return [head[0], lines[1] if went or _words(head[1]) & _STATE else head[1]] + lines[2:]


def _replaced(line: str, added: list[str]) -> bool:
    """Whether a bullet in `added` replaces `line`: has at least half its meaningful words."""
    words = _words(line)
    return any(len(words & _words(a)) * 2 >= len(words) for a in added)


def _corrected(lines: list[str], old: list[str], was: set[str], fixes: list[str] | tuple,
               name: frozenset) -> set[str]:
    """The keys of the `old` bullets missing from `lines` because of `fixes`: about the same
    thing as one of them, and either named in a WAS line (`was`) or replaced by a new bullet,
    as long as there is a new bullet for each. Any other missing one was lost."""
    keys = {_match_key(l) for l in lines}
    old_keys = {_match_key(o) for o in old}
    added = [l for l in lines if l.startswith("- ") and _match_key(l) not in old_keys]
    missing = [o for o in old if _match_key(o) not in keys and _bears_on(o, fixes, name)]
    named = {_match_key(o) for o in missing if _match_key(o) in was}
    unnamed = {_match_key(o) for o in missing if _replaced(o, added)} - named
    return named | unnamed if len(named) + len(unnamed) <= len(added) else named


def _put_back(lines: list[str], current: str | None, went: set[str] | frozenset = frozenset(),
              replacing: bool = True) -> list[str]:
    """`lines` with every old bullet the rewrite dropped back in its place, unless a new
    bullet replaced it: has at least half its meaningful words ("bench PSU is a Riden" ->
    "bench PSU is a Korad", "12 V motors" -> "24 V motors"). Seen replayed 2026-12-03: the
    rewrite given "jv stands for Jarvis Version" dropped "Appy is on version jv4.1.3".
    `went`: keys of old bullets that stay out in any case; `replacing`: False when only those
    may."""
    old = [l for l in (current or "").splitlines() if l.startswith("- ")]
    out = list(lines)
    keys = lambda: {_match_key(l) for l in out}
    added = [l for l in lines if l.startswith("- ") and _match_key(l) not in
             {_match_key(o) for o in old}]
    for i, line in enumerate(old):
        if _match_key(line) in keys():
            continue
        if _match_key(line) in went or (replacing and _replaced(line, added)):
            continue
        at = None
        for prev in reversed(old[:i]):  # after the old bullet that came before it
            match = [j for j, l in enumerate(out) if _match_key(l) == _match_key(prev)]
            if match:
                at = match[0] + 1
                break
        if at is None:  # or before the first bullet
            at = next((j for j, l in enumerate(out) if l.startswith("- ")), len(out))
        out.insert(at, line)
    return out


def _spec_line(line: str, old: set[str]) -> bool:
    """Whether a gist or bullet line the rewrite wrote (not one the note had, word for word)
    holds an exact value: a spec, unless it gives a reason or an idea. A value the note
    already had counts too: once a line is rewritten, its spec goes to the desk."""
    return (line.startswith(("- ", "> ")) and _match_key(line) not in old
            and not _REASON.search(line) and bool(_EXACT_VALUE.search(line)))


def _new_specs(lines: list[str], current: str | None) -> list[str]:
    """The exact values (part numbers, measurements, versions) in the lines the rewrite
    wrote, each with the name it is part of ("2 W" -> "Raspberry Pi Zero 2 W")."""
    old = {_match_key(l) for l in (current or "").splitlines()}
    out: list[str] = []
    for line in lines:
        if _spec_line(line, old):
            out += [v for v in (_named(line, m) for m in _EXACT_VALUE.finditer(line))
                    if v not in out]
    return out


def _named(line: str, m) -> str:
    """The value `m` found in `line`, as the whole name it is part of: the words around it
    up to the first that is neither capitalised nor holds a digit ("2 W" -> "Raspberry Pi
    Zero 2 W"), never "The"/"A"/"An" or a possessive ("Dummy's"), nor past a comma."""
    def part(w: str) -> bool:
        return ((bool(re.search(r"\d", w)) or w[:1].isupper()) and w not in ("The", "A", "An")
                and not w.endswith(("'s", "\u2019s")) and w[-1:] not in ",.;:")

    words = [(w.start(), w.end(), w.group()) for w in re.finditer(r"\S+", line)]
    i = next(k for k, (a, b, _) in enumerate(words) if a <= m.start() < b)
    j = next(k for k, (a, b, _) in enumerate(words) if a < m.end() <= b)
    while i > 0 and part(words[i - 1][2]):
        i -= 1
    while j + 1 < len(words) and words[j][2][-1:] not in ",.;:" and re.search(r"\d", words[j + 1][2]):
        j += 1
    return line[words[i][0]:words[j][1]].strip(",.;:")


def _without_specs(lines: list[str], current: str | None) -> list[str]:
    """`lines` without the bullets that hold specs; a gist that does goes back to the old
    gist (a new note's stays: a note needs one)."""
    old = {_match_key(l) for l in (current or "").splitlines()}
    old_gist = next((l for l in (current or "").splitlines() if l.startswith("> ")), None)
    out = []
    for line in lines:
        if not _spec_line(line, old):
            out.append(line)
        elif line.startswith("> "):
            out.append(old_gist or line)
    return out


def _only_rewording(lines: list[str], current: str | None) -> bool:
    """Whether every bullet the rewrite added is an old bullet in other words."""
    if not current:
        return False
    old = [l for l in current.splitlines() if l.startswith("- ")]
    old_keys = {_match_key(l) for l in old}
    added = [l for l in lines if l.startswith("- ") and _match_key(l) not in old_keys]
    return bool(added) and all(any(_words(l) == _words(o) for o in old) for l in added)


def rewrite(llm: LLM, slug: str, current: str | None, title: str, window: str,
            forgotten: list[str], facts: list[str] | tuple = (), dump: Path | None = None,
            about: str = "", others: list[str] | tuple = (),
            elsewhere: list[str] | tuple = (),
            fixes: list[str] | tuple = ()) -> tuple[str, str, int]:
    """The note rewritten with this window's facts: (new_text, summary, tokens).

    `facts`: the new facts route filed under this note; `about`: what the note is about
    (its gist); `others`: the other notes this window
    updates ("slug \u2014 Title: gist"); `elsewhere`: the bullets every other note (and
    proposal) holds, never added here again; `fixes`: facts filed in the project's journal,
    which may replace or remove a line they contradict, never add one."""
    if fixes and not current:
        if not facts:
            raise Rejected("no note to correct")
        fixes = ()
    only_fixes = bool(fixes) and not facts
    cap = CORE_CAP if slug == CORE else NOTE_CAP
    words = cap // 2
    prompt = REWRITE_PROMPT.format(
        task=TASK_FIXES if only_fixes else TASK,
        focus=_focus(slug, about, list(others), list(facts), fixes),
        format_rule=CORE_FORMAT if slug == CORE else NOTE_FORMAT.format(title=title),
        keep_rule=KEEP_RULE_FIXES if only_fixes else KEEP_RULE_FACTS if facts else KEEP_RULE,
        words=words, forgotten=_listed(forgotten),
        current=(current or "(empty)") if slug == CORE else (current or "(this is a new note)"),
        window=window,
    )
    messages = [{"role": "user", "content": prompt}]
    outputs: list[str] = []
    tokens = 0
    asked_specs = asked_shorter = False  # each follow-up is asked at most once
    name = _words(title) | _words(slug)
    old_bullets = [l for l in (current or "").splitlines() if l.startswith("- ")]
    went: set[str] = set()  # keys of the old lines the answers so far corrected, not just lost

    try:
        while True:
            try:
                out, used = llm.chat(messages, temperature=0.1, max_tokens=1200)
            except (EmptyOutput, BadRequest) as exc:
                raise Rejected(str(exc))
            outputs.append(out)
            tokens += used
            lines, summary = _split_output(out)
            if fixes:
                lines, was = _split_was(lines)
            try:
                checked = check_lines(slug, lines, current)
            except NoteFormatError as exc:
                raise Rejected(exc.reason)
            if fixes:
                checked = _as_it_was(checked, current)
                went |= _corrected(checked, old_bullets, was | went, fixes, name)
            if (facts or fixes) and not asked_shorter:  # a "shorter" retry may merge facts on purpose
                checked = _put_back(checked, current, went, bool(facts))
            if only_fixes and slug != CORE:
                checked = _header_as_it_was(checked, current)
            if _only_rewording(checked, current):
                raise Rejected("only rewording: no new fact")
            checked = _filtered(checked, current, list(elsewhere))
            if fixes:
                bullets = [l for l in checked if l.startswith("- ")]
                added = [l for l in bullets if l not in old_bullets]
                gone = [l for l in old_bullets if l not in bullets]
                if (len(bullets) > len(old_bullets) + len(facts)
                        or len([l for l in added if _closer(l, fixes, facts)]) > len(gone)
                        or (only_fixes and not all(_bears_on(l, fixes, name) for l in added))):
                    raise Rejected("a correction may not add a line")
            specs = _new_specs(checked, current) if slug != CORE else []
            if specs and not asked_specs:
                asked_specs = True
                old = {_match_key(l) for l in (current or "").splitlines()}
                spec_lines = "\n".join(l for l in checked if _spec_line(l, old))
                messages = messages + [
                    {"role": "assistant", "content": out},
                    {"role": "user", "content": SPECS_OUT.format(values=", ".join(specs),
                                                                 lines=spec_lines)}]
                continue
            if specs:  # still there: those lines go (and an old spec they replaced stays out)
                print(f"[consolidator] rewrite {slug}: specs left to the desk, dropped "
                      f"{', '.join(specs)}", flush=True)
                checked = _without_specs(checked, current)
            if not any(l.startswith("- ") for l in checked):
                raise Rejected("no change: every fact is in another note")
            text = "\n".join(checked) + "\n"
            if estimate_tokens(text) <= cap:
                break
            if asked_shorter or only_fixes:  # shortening would touch lines it isn't about
                raise Rejected(f"over cap ({estimate_tokens(text)} > {cap} tokens)")
            asked_shorter = True
            messages = messages + [{"role": "assistant", "content": out},
                                   {"role": "user", "content": SHORTER.format(words=words)}]
    finally:
        _dump(dump, prompt, outputs)
    if current is not None and _norm(text) == _norm(current):
        raise Rejected("no change")
    return text, summary or f"updated {slug}", tokens


class Consolidator:
    """Works through uploaded sessions that haven't been consolidated, oldest first.

    Vault access happens under `lock` (the server's), LLM calls outside it, so live
    remember/forget never wait on the model. Progress is saved after every window."""

    def __init__(self, vault, llm: LLM, lock, window_tokens: int = 5000,
                 idle_seconds: float = 120, last_activity=lambda: 0.0,
                 dump_dir: Path | None = None, clock=None, sleep=None):
        import time

        self.vault = vault
        self.llm = llm
        self.lock = lock
        self.window_tokens = window_tokens
        self.idle_seconds = idle_seconds
        self.last_activity = last_activity
        self.dump_dir = dump_dir
        self.clock = clock or time.time
        self.sleep = sleep or time.sleep
        self._crashes: dict = {}  # (session, window) -> times it crashed the model

    def run_pending(self) -> list[dict]:
        """Consolidate every session not done yet. LLMError propagates (try again later)."""
        with self.lock:
            sids = self.vault.sessions_to_consolidate()
        return [self.run_session(sid) for sid in sids]

    def _crashed_too_often(self, key, exc) -> bool:
        """Counts a crash of this window (`key`) and says whether to give up on it. Only
        crashes it caused count (exc.counts): "the model has crashed" reports an earlier
        one, which may have been live chat's."""
        if not exc.counts:
            return False
        self._crashes[key] = self._crashes.get(key, 0) + 1
        return self._crashes[key] >= MAX_CRASHES

    def run_session(self, sid: str) -> dict:
        from .transcript import load_log, render_turns, windows

        started = self.clock()
        stats = {"session": sid, "windows": 0, "routed": [], "proposals": 0, "rejected": [],
                 "tokens": 0, "seconds": 0.0}
        with self.lock:
            events = load_log(self.vault.root / "logs" / f"{sid}.jsonl")
            state = self.vault.session_state(sid)
        wins = windows(render_turns(events), self.window_tokens)
        stats["windows"] = len(wins)
        first = state["done_windows"] if state["windows"] == len(wins) else 0
        try:
            if not wins:
                with self.lock:
                    self.vault.set_session_state(sid, 0, 0, True)
            for k in range(first, len(wins)):
                try:
                    self._window(sid, k, wins[k], stats)
                except ModelCrashed as exc:
                    if not self._crashed_too_often((sid, k), exc):
                        raise  # the model died mid-request: retry later, like unreachable
                    stats["rejected"].append(f"window {k} crashed the model {MAX_CRASHES} "
                                             f"times (last: {exc}); skipped")
                except LLMError:
                    raise  # the model is unreachable: stop here, retry later
                except Exception as exc:
                    # A bug in this window: skip it rather than retry it (and block every
                    # later session) forever
                    import traceback

                    print(f"[consolidator] {sid} window {k} crashed:\n{traceback.format_exc()}",
                          flush=True)
                    stats["rejected"].append(f"window {k} crashed: {type(exc).__name__}: {exc}")
                with self.lock:
                    self.vault.set_session_state(sid, len(wins), k + 1, k + 1 == len(wins))
        finally:
            stats["seconds"] = round(self.clock() - started, 1)
            self._report(stats)
        return stats

    def refresh(self, slug: str) -> str:
        """Redo a stale proposal (its note changed before it was reviewed): fold its source
        windows into the note as it is now. Returns "updated", "deleted" (nothing new left)
        or "missing". A proposal without sources (put back by an Undo) is carried over in
        code instead; "failed" if that isn't possible."""
        from .transcript import load_log, render_turns, windows

        with self.lock:
            item = self.vault.proposal(slug)
            if item is None:
                return "missing"
            if not item.get("sources"):
                return self._carry_over(slug, item)
            current = self.vault.note_text(slug)
            seen = self.vault.note_hash(slug)
            forgotten = self.vault.forgotten_lines()
            logs = {sid: load_log(self.vault.root / "logs" / f"{sid}.jsonl")
                    for sid in {s for s, _ in item.get("sources", [])}}
        if slug == CORE and current is None:
            current = ""
        title = item.get("title") or slug
        text, summaries = current, []
        # Sources are window numbers: cut the logs the way they were cut then
        size = item.get("window_tokens") or LEGACY_WINDOW_TOKENS
        for sid, k in item.get("sources", []):
            wins = windows(render_turns(logs[sid]), size)
            if k >= len(wins):
                continue
            self._wait_quiet()
            try:
                facts = (item.get("facts") or {}).get(f"{sid}/{k}", ())
                fixes = (item.get("fixes") or {}).get(f"{sid}/{k}", ())
                text, summary, _ = rewrite(self.llm, slug, text, title, wins[k], forgotten,
                                           facts=facts, fixes=fixes)
            except Rejected as exc:
                print(f"[consolidator] refresh {slug} ({sid} w{k}): {exc.reason}", flush=True)
                continue
            except ModelCrashed as exc:
                if not self._crashed_too_often((slug, sid, k), exc):
                    raise  # retry later; the worker keeps the redo queued
                print(f"[consolidator] refresh {slug} ({sid} w{k}): crashed the model "
                      f"{MAX_CRASHES} times; skipped", flush=True)
                continue
            summaries.append(summary)
            if slug != CORE:
                title = text.splitlines()[0][2:].strip()
        with self.lock:
            now = self.vault.proposal(slug)
            if now is None:
                return "missing"  # denied (or forgotten) while it was being redone
            if now.get("updated") != item.get("updated"):
                return "changed"  # a newer version was saved meanwhile; that one stands
            if self.vault.note_hash(slug) != seen:
                return "stale"  # the note changed again meanwhile: the worker redoes it
            if not summaries:
                self.vault.delete_proposal(slug)
                print(f"[consolidator] refresh {slug}: nothing new left, proposal dropped",
                      flush=True)
                return "deleted"
            self.vault.replace_proposal(slug, title, text, "; ".join(summaries),
                                        item.get("sessions", []), item.get("sources", []))
            self._auto_commit(slug)
        print(f"[consolidator] refresh {slug}: redone against the current note", flush=True)
        return "updated"

    def _carry_over(self, slug: str, item: dict) -> str:
        """Redo a proposal with no source windows (e.g. Tudor's own edit, put back by an
        Undo) by merging its changes into the note as it is now. The caller holds the lock."""
        current = self.vault.note_text(slug)
        try:
            text = check_note(slug, self.vault.onto_current(
                slug, item.get("base_hash", ""), item.get("new_text", "")), current)
        except (VaultError, NoteFormatError) as exc:
            reason = exc.message if isinstance(exc, VaultError) else exc.reason
            print(f"[consolidator] refresh {slug}: can't carry it over ({reason})", flush=True)
            return "failed"
        if text == (current or ""):
            self.vault.delete_proposal(slug)
            print(f"[consolidator] refresh {slug}: already in the note, proposal dropped",
                  flush=True)
            return "deleted"
        self.vault.replace_proposal(slug, item.get("title") or slug, text,
                                    item.get("summary", ""), item.get("sessions", []), [])
        self._auto_commit(slug)
        print(f"[consolidator] refresh {slug}: carried over to the current note", flush=True)
        return "updated"

    def _auto_commit(self, slug: str) -> None:
        """With auto-approve on, commit what was just proposed (caller holds the lock)."""
        sha = self.vault.auto_commit(slug)
        if sha:
            print(f"[consolidator] auto-saved {slug} -> {sha}", flush=True)

    def stale_slugs(self) -> list[str]:
        with self.lock:
            return [p["slug"] for p in self.vault.proposals() if p.get("stale")]

    def _report(self, s: dict) -> None:
        rejected = f"{len(s['rejected'])} rejected"
        if s["rejected"]:
            rejected += f" ({'; '.join(s['rejected'])})"
        print(f"[consolidator] {s['session']}: {s['windows']} windows, "
              f"routed [{', '.join(s['routed'])}], {s['proposals']} proposals, {rejected}, "
              f"{s['tokens']} tokens, {s['seconds']} s", flush=True)

    def _wait_quiet(self) -> None:
        """Let live chat have the model: wait until no turn has started for a while."""
        while True:
            idle = self.clock() - self.last_activity()
            if idle >= self.idle_seconds:
                return
            self.sleep(min(10.0, self.idle_seconds - idle))

    def _dump(self, name: str) -> Path | None:
        return self.dump_dir / name if self.dump_dir else None

    def _window(self, sid: str, k: int, window: str, stats: dict) -> None:
        with self.lock:
            context = self.vault.context()
            forgotten = self.vault.forgotten_lines()
            existing = set(self.vault.note_slugs())
        self._wait_quiet()
        try:
            notes, used = route(self.llm, context["index"], context["core"], forgotten, window,
                                existing, dump=self._dump(f"{sid}-w{k}-route.txt"))
        except Rejected as exc:
            stats["rejected"].append(exc.reason)
            return
        stats["tokens"] += used
        with self.lock:
            known = self._elsewhere(None)
            kept = []
            for note in notes:
                # a fact the memory already has (even in other words) never reaches a rewrite
                note["facts"] = [f for f in note["facts"]
                                 if not any(_adds_nothing(f, b) for b in known)]
                # (not so for a correction: "the pump is not working" has every word of "the
                # pump is working", and is what it corrects)
                if note["facts"] or note["fixes"]:
                    kept.append(note)
                else:
                    stats["rejected"].append(f"{note['slug']}: already in memory")
            notes = kept
            abouts = {n["slug"]: self._about(n) for n in notes}
        for note in notes:
            stats["routed"].append(note["slug"])
            others = [f"{n['slug']} \u2014 {abouts[n['slug']]}" for n in notes
                      if n["slug"] != note["slug"]]
            self._note(sid, k, window, note, stats, about=abouts[note["slug"]], others=others)

    def _about(self, note: dict) -> str:
        """What a routed note is about: "Title: gist" (pending proposal first), else its title.
        Also its current title into `note` for the other notes' lists. Under the lock."""
        slug = note["slug"]
        if slug == CORE:
            return CORE_ABOUT
        pending = self.vault.proposal(slug)
        text = pending["new_text"] if pending else self.vault.note_text(slug)
        lines = (text or "").splitlines()
        if lines and lines[0].startswith("# "):
            note["title"] = lines[0][2:].strip()
        if len(lines) > 1 and lines[1].startswith("> "):
            return f"{note['title']}: {lines[1][2:].strip()}"
        return note["title"]

    def _elsewhere(self, slug: str | None) -> list[str]:
        """Every bullet in the notes other than `slug` (None: all of them), core and their
        pending proposals. Under the lock."""
        out: list[str] = []
        for other in [CORE] + self.vault.note_slugs():
            if other == slug:
                continue
            for text in (self.vault.note_text(other),
                         (self.vault.proposal(other) or {}).get("new_text")):
                out += [l for l in (text or "").splitlines() if l.startswith("- ")]
        return out

    def _note(self, sid: str, k: int, window: str, note: dict, stats: dict, about: str = "",
              others: list[str] | tuple = ()) -> None:
        slug = note["slug"]
        for attempt in range(2):
            with self.lock:
                pending = self.vault.proposal(slug)
                current = pending["new_text"] if pending else self.vault.note_text(slug)
                seen = (self.vault.note_hash(slug), (pending or {}).get("updated"))
                forgotten = self.vault.forgotten_lines()  # a forget may have just happened
                elsewhere = self._elsewhere(slug)
            if not note["new"] and slug != CORE and current is None:
                stats["rejected"].append(f"{slug}: note was deleted during the run")
                return
            title = note["title"]
            if pending:
                title = pending.get("title") or title
            elif current and current.startswith("# "):
                title = current.splitlines()[0][2:].strip()
            if slug == CORE and current is None:
                current = ""
            self._wait_quiet()
            try:
                text, summary, used = rewrite(
                    self.llm, slug, current, title, window, forgotten, facts=note["facts"],
                    dump=self._dump(f"{sid}-w{k}-rewrite-{slug}.txt"), about=about,
                    others=others, elsewhere=elsewhere, fixes=note["fixes"])
            except Rejected as exc:
                stats["rejected"].append(f"{slug}: {exc.reason}")
                return
            stats["tokens"] += used
            if slug != CORE:
                title = text.splitlines()[0][2:].strip()  # may carry a casing fix
            with self.lock:
                now = (self.vault.note_hash(slug), (self.vault.proposal(slug) or {}).get("updated"))
                if now == seen:
                    self.vault.save_proposal(slug, title, text, summary, sid, k,
                                             window_tokens=self.window_tokens,
                                             facts=note["facts"], fixes=note["fixes"])
                    stats["proposals"] += 1
                    self._auto_commit(slug)
                    return
            # the note or its proposal changed while the model was writing: redo it once
        stats["rejected"].append(f"{slug}: kept changing during the rewrite")


class Worker:
    """Runs the consolidator in a background thread whenever it's kicked (a new log) and,
    after an error, again every `retry_seconds`. Never dies on an exception."""

    def __init__(self, consolidator: Consolidator, retry_seconds: float = 300):
        import threading

        self.consolidator = consolidator
        self.retry_seconds = retry_seconds
        self._event = threading.Event()
        self._stopping = False
        self._refresh: list[str] = []
        self._refresh_lock = threading.Lock()
        self._thread = threading.Thread(target=self._loop, name="consolidator", daemon=True)

    def start(self) -> None:
        self._thread.start()
        try:  # stale proposals whose redo was cut short (e.g. by a restart)
            for slug in self.consolidator.stale_slugs():
                self.refresh(slug)
        except Exception as exc:
            print(f"[consolidator] couldn't list stale proposals: {exc}", flush=True)

    def kick(self) -> None:
        self._event.set()

    def refresh(self, slug: str) -> None:
        """Redo a stale proposal soon (before consolidating more sessions)."""
        with self._refresh_lock:
            if slug not in self._refresh:
                self._refresh.append(slug)
        self._event.set()

    def stop(self, timeout: float = 5) -> None:
        self._stopping = True
        self._event.set()
        self._thread.join(timeout)

    def _loop(self) -> None:
        import traceback

        from .llm import LLMError

        retry = False
        tries: dict = {}
        while not self._stopping:
            self._event.wait(self.retry_seconds if retry else None)
            self._event.clear()
            if self._stopping:
                return
            try:
                while True:
                    with self._refresh_lock:
                        slug = self._refresh[0] if self._refresh else None
                    if slug is None:
                        break
                    try:
                        result = self.consolidator.refresh(slug)
                        tries[slug] = tries.get(slug, 0) + 1
                        if result == "stale" and tries[slug] < MAX_REFRESHES:
                            continue  # the note moved again while it was redone: once more
                    except LLMError:
                        raise  # keep it queued; retry when the model is back
                    except Exception:
                        print(f"[consolidator] refresh {slug} crashed:\n"
                              + traceback.format_exc(), flush=True)
                    tries.pop(slug, None)
                    with self._refresh_lock:
                        self._refresh.remove(slug)
                self.consolidator.run_pending()
                retry = False
            except LLMError as exc:
                print(f"[consolidator] LLM unavailable ({exc}); retrying in "
                      f"{int(self.retry_seconds)} s", flush=True)
                retry = True
            except Exception:
                print("[consolidator] crashed:\n" + traceback.format_exc(), flush=True)
                retry = True
