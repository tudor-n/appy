"""The consolidator: learns durable facts from finished sessions, as proposals.

For each window of a session's transcript:
  1. route:   which notes (if any) does this conversation add durable facts to?  (JSON)
  2. rewrite: each routed note in full, with the new facts folded in.             (markdown)
  3. correct: news filed in a project's journal stays out of memory, but may replace or
     remove a line of its note that it shows is no longer true.               (line edits)
Code checks every rewrite (title and gist kept, bullets only, under the cap, actually
changed) and stores it in pending/<slug>.json for the user to accept in the overlay.
Nothing here writes memory/ itself.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .llm import LLM, BadRequest, EmptyOutput, LLMError, ModelCrashed
from .vault import (_SLUG, CORE, CORE_CAP, GIST_CHARS, MAX_FACT_CHARS, NOTE_CAP, NoteFormatError,
                    VaultError, _gist, _match_key, _one_line, check_lines, check_note,
                    estimate_tokens)

MAX_ROUTED = 3
MAX_EDITS = 2  # lines one piece of journal news may correct in a note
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

Rewrite the note so it also contains the new durable facts from the conversation below \
(U is Tudor, A is Appy).{focus}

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
# Only a transcript line of its own is a call: a message or a result may quote one
_DESK_ADD = re.compile(r'\[[\d:-]{5}\] A called desk_add\((.*)')
# (no closing quote needed: a call the transcript cut short still counts, up to the cut)
_DESK_TICK = re.compile(r'\[[\d:-]{5}\] A called desk\(\{.*"action"\s*:\s*"(done|undone)"')
_DESK_SUMMARY = re.compile(r'"summary"\s*:\s*"(?:Done|Reopened): ((?:[^"\\]|\\.)*)')
_DESK_TEXT = re.compile(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)')
_DESK_KIND = re.compile(r'"kind"\s*:\s*"(\w+)"')
_DESK_PROJECT = re.compile(r'"project"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _unescaped(text: str) -> str:
    """The inside of a JSON string, also one that was cut short."""
    try:
        return json.loads(f'"{text}"', strict=False)
    except ValueError:
        return re.sub(r'\\(["\\n])', lambda e: "\n" if e[1] == "n" else e[1], text)


def _desk_calls(window: str) -> list[tuple[str, str, str, str]]:
    """(kind, text, project, result) of every desk_add call the live model made in this
    window; "" for what isn't shown. The result is the start of its JSON."""
    out = []
    lines = window.splitlines()
    for line, after in zip(lines, lines[1:] + [""]):
        m = _DESK_ADD.match(line)
        t = _DESK_TEXT.search(m.group(1)) if m else None
        if t:
            kind, project = _DESK_KIND.search(m.group(1)), _DESK_PROJECT.search(m.group(1))
            out.append((kind.group(1) if kind else "",
                        _unescaped(re.sub(r"…\)?$", "", t.group(1))),
                        _unescaped(project.group(1)) if project else "",
                        after[len("  -> "):] if after.startswith("  -> ") else ""))
    return out


def _filed(window: str) -> list[tuple[list[str], list[str], list[str]]]:
    """(project names, new lines, lines they take back) of every journal entry and every ticked
    (or reopened) task in this window, in order: "Reprint the clamp" ticked is news to the note
    that says the clamp needs reprinting. Only what the desk's answer says went through."""
    out = []
    lines = window.splitlines()
    for line, after in zip(lines, lines[1:] + [""]):
        result = after[len("  -> "):] if after.startswith("  -> ") else ""
        named = _DESK_PROJECT.search(result)
        projects = [_unescaped(named.group(1))] if named else []
        if tick := _DESK_TICK.match(line):
            text = _DESK_SUMMARY.search(result)
            if text and named:
                ticked = f'Tudor finished this task: "{_one_line(_unescaped(re.sub(r"…$", "", text.group(1))))}"'
                out.append((projects, *(([ticked], []) if tick.group(1) == "done" else ([], [ticked]))))
        else:
            for _, text, project, _ in _desk_calls(f"{line}\n{after}"):
                kind = _DESK_KIND.search(result)  # an error has none
                if kind and kind.group(1) == "journal":
                    out.append((projects + [project], _entries(text), []))
    return out


def desk_adds(window: str) -> list[tuple[str, str]]:
    """(kind, text) of every desk_add call in this window."""
    return [(kind, text) for kind, text, _, _ in _desk_calls(window)]


def desk_texts(window: str) -> list[str]:
    """The text of every desk_add call the live model made in this window."""
    return [text for _, text in desk_adds(window)]


def _entries(text: str) -> list[str]:
    """A journal text's entries, one per line, without its spec changes ("spec: ...")."""
    lines = (_one_line(l) for l in re.split(r"\n|\\n", text))
    return [l for l in lines if l and not l.casefold().startswith("spec:")]


def _says(filed: str, fact: str, slug: str) -> bool:
    """Whether the filed line already says all of `fact` (the project's name aside), and
    neither denies what the other says."""
    said, words = _words(filed), _words(fact) - _words(slug)
    denies = {"not", "no", "never", "isnt", "doesnt", "cant", "wont", "wasnt", "didnt"}
    return words <= said and words & denies == said & denies


def journal_news(window: str, existing: set[str]) -> dict[str, list[str]]:
    """What was filed in projects' journals in this window and which of their tasks were ticked, oldest first, by the slug of the
    note about that project, if there is one. Only what the desk's answer says went into a
    journal; the project is the one it names, else the one in the call. Code reads it because
    the routing model leaves out what's in the desk."""
    news: dict[str, list[str]] = {}
    for projects, entries, taken_back in _filed(window):
        slugs = [re.sub(r"[^a-z0-9]+", "-", p.lower()).strip("-") for p in projects]
        slug = next((s for s in slugs if s in existing and s not in (CORE, "general")), None)
        if slug is None:
            continue
        lines = news.setdefault(slug, [])
        lines[:] = [l for l in lines if l not in taken_back]
        for entry in entries:
            # said again: it counts where it was said last ("broke", "fixed", "broke")
            lines[:] = [l for l in lines if _match_key(l) != _match_key(entry)] + [entry]
    return {slug: lines for slug, lines in news.items() if lines}


def _with_news(notes: list[dict], news: dict[str, list[str]]) -> list[dict]:
    """route's notes with the journal news in their fixes; a note with only news comes last.
    What route adds goes before the filed lines: when it was said isn't known, and the last
    line counts most."""
    out = {n["slug"]: n for n in notes}
    for slug, lines in news.items():
        note = out.setdefault(slug, {"slug": slug, "new": False, "facts": [], "fixes": [],
                                     "title": slug.replace("-", " ").capitalize()})
        note["fixes"] = [f for f in note["fixes"]
                         if not any(_says(l, f, slug) for l in lines)] + lines
    return list(out.values())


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
    a project's journal, which may only `correct` a note that exists; notes with nothing else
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
    filed = [("spec" if kind == "journal" and not _entries(t) else kind, _words(t))
             for kind, t in desk_adds(window)]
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


def _focus(slug: str, about: str, others: list[str], facts: list[str]) -> str:
    if slug == CORE:
        about = about or CORE_ABOUT
    text = FOCUS.format(about=about.rstrip(". "), elsewhere=FOCUS_CORE if slug == CORE else FOCUS_NOTE) if about else ""
    if others:
        text += FOCUS_OTHERS.format(others="\n".join(f"- {o}" for o in others))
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


def _put_back(lines: list[str], current: str | None) -> list[str]:
    """`lines` with every old bullet the rewrite dropped back in its place, unless a new
    bullet replaced it: has at least half its meaningful words ("bench PSU is a Riden" ->
    "bench PSU is a Korad", "12 V motors" -> "24 V motors"). Seen replayed 2026-12-03: the
    rewrite given "jv stands for Jarvis Version" dropped "Appy is on version jv4.1.3"."""
    old = [l for l in (current or "").splitlines() if l.startswith("- ")]
    out = list(lines)
    keys = lambda: {_match_key(l) for l in out}
    added = [l for l in lines if l.startswith("- ") and _match_key(l) not in
             {_match_key(o) for o in old}]
    for i, line in enumerate(old):
        if _match_key(line) in keys():
            continue
        words = _words(line)
        if any(len(words & _words(a)) * 2 >= len(words) for a in added):
            continue  # replaced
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
            elsewhere: list[str] | tuple = ()) -> tuple[str, str, int]:
    """The note rewritten with this window's facts: (new_text, summary, tokens).

    `facts`: the new facts route filed under this note; `about`: what the note is about
    (its gist); `others`: the other notes this window
    updates ("slug \u2014 Title: gist"); `elsewhere`: the bullets every other note (and
    proposal) holds, never added here again."""
    cap = CORE_CAP if slug == CORE else NOTE_CAP
    words = cap // 2
    prompt = REWRITE_PROMPT.format(
        focus=_focus(slug, about, list(others), list(facts)),
        format_rule=CORE_FORMAT if slug == CORE else NOTE_FORMAT.format(title=title),
        keep_rule=KEEP_RULE_FACTS if facts else KEEP_RULE,
        words=words, forgotten=_listed(forgotten),
        current=(current or "(empty)") if slug == CORE else (current or "(this is a new note)"),
        window=window,
    )
    messages = [{"role": "user", "content": prompt}]
    outputs: list[str] = []
    tokens = 0
    asked_specs = asked_shorter = False  # each follow-up is asked at most once
    try:
        while True:
            try:
                out, used = llm.chat(messages, temperature=0.1, max_tokens=1200)
            except (EmptyOutput, BadRequest) as exc:
                raise Rejected(str(exc))
            outputs.append(out)
            tokens += used
            lines, summary = _split_output(out)
            try:
                checked = check_lines(slug, lines, current)
            except NoteFormatError as exc:
                raise Rejected(exc.reason)
            if facts and not asked_shorter:  # a "shorter" retry may merge facts on purpose
                checked = _put_back(checked, current)
            if _only_rewording(checked, current):
                raise Rejected("only rewording: no new fact")
            checked = _filtered(checked, current, list(elsewhere))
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
            if asked_shorter:
                raise Rejected(f"over cap ({estimate_tokens(text)} > {cap} tokens)")
            asked_shorter = True
            messages = messages + [{"role": "assistant", "content": out},
                                   {"role": "user", "content": SHORTER.format(words=words)}]
    finally:
        _dump(dump, prompt, outputs)
    if current is not None and _norm(text) == _norm(current):
        raise Rejected("no change")
    return text, summary or f"updated {slug}", tokens


CORRECT_PROMPT = """\
You keep one note in the long-term memory of Appy, the desktop assistant of a person named \
Tudor, true. Below are the note and some news from Tudor's project journal and task list, in order: \
a later one counts over an earlier one. Find the lines of the note that the news shows are no \
longer true.

Write one line per edit, exactly like this, and nothing else:
REPLACE | <news number> | <existing line, copied exactly> | <the line as it is now>
REMOVE | <news number> | <existing line, copied exactly>
For example, for the news "1. The kite's tail tore off." and the line "- The kite is ready.":
REPLACE | 1 | The kite is ready. | The kite needs a new tail.

Rules:
- Only list a line the news shows is no longer true. Don't list a line about something else, \
or one that is still true. When unsure, leave it out.
- Never add anything: news that contradicts no line changes nothing.
- The new line is one short fact in the third person, without part numbers, measurements or \
versions the old line didn't have. Never write one that is on the forgotten list.
- The line starting with ">" is the note's description: it can be replaced (under 120 \
characters), not removed.
- When no line has to change, write only NONE.

FORGOTTEN (never add these back):
{forgotten}

NOTE:
{note}

NEWS:
{news}
"""

_QUOTES = " \t\r\n\"'`\u2018\u2019\u201c\u201d"


def _bare(line: str) -> str:
    """A line as an edit names it: without case, the leading "- " or "> ", surrounding
    spaces and quotes, and a final full stop."""
    text = re.sub(r"^[->]\s+", "", line.strip(_QUOTES)).strip(_QUOTES)
    return text.removesuffix(".").strip(_QUOTES).casefold()


# What isn't a fact but part of the answer's form, or a removal written as a replacement
# (seen stored: "REMOVE this line", "the line as it is now", "(line removed)")
_PROTOCOL = re.compile(r"(?:REPLACE|REMOVE|NONE)\b")
_PLACEHOLDER = "the line as it is now"
# One part of a sentence that only says the line went. No repetition in it: nested, it took
# seconds on a long repeated answer, and a regex holds up the whole service
_GONE = re.compile(r"(?:(?:the|this|that) )?(?:(?:old|existing) )?(?:(?:line|fact|it) )?"
                   r"(?:(?:is|was|has been|should be|to be) )?(?:now )?"
                   r"(?:removed?|deleted?|gone|outdated|obsolete"
                   r"|no longer (?:true|valid|correct|relevant|needed|applicable|applies|the case)"
                   r"|(?:not|isn't) true(?: any ?more)?|(?:does not|doesn't) apply(?: any ?more)?)"
                   r"(?: (?:this|the) line)?")
_PART_ENDS = re.compile(r"[,;.:()-]| (?:and|as|because|since|so) ")


def _no_fact(line: str) -> bool:
    """Whether a new line is the answer's own wording rather than a fact."""
    text = re.sub(r"^[\W\d_]+", "", line)
    if _PROTOCOL.match(text.replace("_", " ")):
        return True
    text = text.casefold().replace("\u2019", "'")
    if text.startswith(_PLACEHOLDER):
        return True
    parts = [p.strip(_QUOTES + "[]{}*_!") for p in _PART_ENDS.split(text)]
    return all(_GONE.fullmatch(p) for p in parts if p)


def _edits(out: str, news: int) -> tuple[list[tuple[int, str, str | None]], list[str]]:
    """The edits in correct's answer, as (news number, old line, new line or None to remove
    it), and why its other lines are no use. News with more than MAX_EDITS gets none."""
    found, skipped = [], []
    for line in out.splitlines():
        line = re.sub(r"^[-*]\s+", "", line.strip())
        if not line or _bare(line) == "none":
            continue
        parts = [p.strip() for p in line.split(" | ")]
        verb, number = parts[0].upper(), re.fullmatch(r"#?([0-9]{1,3})\.?", (parts + [""])[1])
        if verb not in ("REPLACE", "REMOVE"):
            skipped.append("not an edit")
        elif len(parts) != (4 if verb == "REPLACE" else 3):
            skipped.append("wrong number of parts")
        elif not number or not 1 <= int(number[1]) <= news:
            skipped.append("no such news number")
        else:
            found.append((int(number[1]), parts[2], parts[3] if verb == "REPLACE" else None))
    numbers = [n for n, _, _ in found]
    over = {n for n in numbers if numbers.count(n) > MAX_EDITS}
    skipped += [f"more than {MAX_EDITS} edits for news {n}" for n in sorted(over)]
    return [e for e in found if e[0] not in over], skipped


def _values(line: str) -> set[str]:
    """The exact values in a line, each as the whole word it is in ("MG996R", "12v")."""
    out = set()
    for m in _EXACT_VALUE.finditer(line):
        end = line.find(" ", m.end())
        word = line[line.rfind(" ", 0, m.start()) + 1:end if end >= 0 else len(line)]
        out.add(re.sub(r"\s", "", word).strip(",.;:()\"'").casefold())
    return out


def correct(llm: LLM, slug: str, text: str, fixes: list[str] | tuple, dump: Path | None = None,
            forgotten: list[str] | tuple = ()) -> tuple[str, int]:
    """The note `text` with the lines that `fixes` (journal news) shows are no longer true
    replaced or removed, and the tokens used. The model only names the edits; code makes
    them, so every other line stays as it is and none is ever added. An edit that can't be
    used is skipped, and why is logged."""
    lines = (text or "").splitlines(keepends=True)
    bullets = [i for i, l in enumerate(lines) if l.startswith("- ")]
    if not bullets:
        return text, 0
    about = 1 if slug != CORE and len(lines) > 1 and lines[1].startswith("> ") else None
    shown = ([about] if about is not None else []) + bullets
    prompt = CORRECT_PROMPT.format(note="\n".join(lines[i].strip() for i in shown),
                                   news="\n".join(f"{n}. {f}" for n, f in enumerate(fixes, 1)),
                                   forgotten=_listed(list(forgotten)))
    try:
        out, tokens = llm.chat([{"role": "user", "content": prompt}], temperature=0.1,
                               max_tokens=600)
    except (EmptyOutput, BadRequest) as exc:
        _dump(dump, prompt, [""])
        raise Rejected(f"correct: {exc}")
    _dump(dump, prompt, [out])
    cap = CORE_CAP if slug == CORE else NOTE_CAP
    before = [_bare(l) for l in lines]  # an edit names a line as it was, never another edit's
    edited: set[int] = set()

    def problem(old: str, new: str | None) -> str:
        """Makes one edit, or says why it can't be used."""
        named = old.lstrip(_QUOTES)
        # a description often repeats a bullet: "> " names it, else it's the bullet
        match = [i for i in bullets if before[i] == _bare(old)] if named[:2] != "> " else []
        if not match and about is not None and named[:2] != "- " and before[about] == _bare(old):
            match = [about]
        if len(match) != 1:
            return "names no line of the note" if not match else "names more than one line"
        i = match[0]
        if i in edited:
            return "that line was edited already"
        if new is None:
            if i == about:
                return "removes the description"
            if sum(bool(lines[b]) for b in bullets) == 1:
                return "removes the last line"
            lines[i] = ""
            edited.add(i)
            return ""
        new = re.sub(r"^[->]\s+", "", _one_line(new))
        if len(new) > 1 and new[0] == new[-1] and new[0] in "\"'`" and new.count(new[0]) == 2:
            new = new[1:-1].strip()
        if len(new) > (GIST_CHARS if i == about else MAX_FACT_CHARS):
            return "the new line is too long"
        if len(new.split()) < 2 or "|" in new or new[0] in "<#>" or _no_fact(new):
            return "the new line isn't a fact"
        same_kind = [about] if i == about else bullets
        if _bare(new) in {before[b] for b in same_kind} | {_bare(lines[b]) for b in same_kind}:
            return "the note has that line already"
        line = lines[i][:2] + new
        if slug != CORE and _spec_line(line, set()) and not _values(line) <= _values(lines[i]):
            return "the new line holds a new spec"
        ending = lines[i][len(lines[i].rstrip("\r\n")):]
        size = estimate_tokens("".join(lines[:i] + [line + ending] + lines[i + 1:]))
        if size > cap and len(line + ending) > len(lines[i]):
            return "the note would be over its cap"
        lines[i] = line + ending
        edited.add(i)
        return ""

    edits, skipped = _edits(out, len(fixes))
    skipped += [why for why in (problem(old, new) for _, old, new in edits) if why]
    for why in skipped:
        print(f"[consolidator] correct {slug}: skipped an edit: {why}", flush=True)
    return "".join(lines), tokens


def _correction_summary(before: str, after: str) -> str:
    """What correct changed, as one line."""
    old, now = before.splitlines(), after.splitlines()
    new = sorted((l for l in now if l not in old), key=lambda l: not l.startswith("- "))
    if new:
        return f"Corrected from the journal: {new[0][2:]}"
    gone = [l for l in old if l not in now]
    return f"Corrected from the journal, removed: {gone[0][2:] if gone else 'a repeated line'}"


def update(llm: LLM, slug: str, current: str | None, title: str, window: str,
           forgotten: list[str], facts: list[str] | tuple = (), fixes: list[str] | tuple = (),
           dump: Path | None = None, correct_dump: Path | None = None, wait=lambda: None,
           **focus) -> tuple[str, str, int]:
    """The note with this window's facts in (rewrite), then corrected by its journal news
    (correct): (new_text, summary, tokens). An unusable correction leaves what the rewrite
    made; LLMError (the model is away) propagates from either. Rejected when nothing changes.
    `wait` runs before the correction: he may have started talking during the rewrite."""
    text, summaries, tokens, rejected = current, [], 0, None
    if facts or not fixes:
        try:
            text, summary, tokens = rewrite(llm, slug, current, title, window, forgotten,
                                            facts=facts, dump=dump, **focus)
            summaries.append(summary)
        except Rejected as exc:
            if not fixes:
                raise
            rejected = exc
            print(f"[consolidator] rewrite {slug}: {exc.reason}; only correcting", flush=True)
    if fixes:
        wait()
        try:
            corrected, used = correct(llm, slug, text or "", fixes, dump=correct_dump,
                                      forgotten=forgotten)
            tokens += used
            if corrected != (text or ""):
                summaries.append(_correction_summary(text or "", corrected))
                text = corrected
        except LLMError:
            raise
        except Exception as exc:
            rejected = rejected or (exc if isinstance(exc, Rejected) else
                                    Rejected(f"correct: {type(exc).__name__}"))
            print(f"[consolidator] correct {slug} failed: {type(exc).__name__}: {exc}", flush=True)
    if not summaries:
        raise rejected or Rejected("no change")
    return text, "; ".join(summaries), tokens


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

    def _last_try(self, key) -> bool:
        """Whether one more crash gives up on this window. Corrections are left out then, so
        one that crashes the model doesn't take the window's new facts with it."""
        return self._crashes.get(key, 0) >= MAX_CRASHES - 1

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
        text, summaries, done = current, [], []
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
                if fixes and self._last_try((slug, sid, k)):
                    print(f"[consolidator] refresh {slug} ({sid} w{k}): correction left out after "
                          f"{MAX_CRASHES - 1} crashes", flush=True)
                    fixes = ()
                    if not facts:
                        continue
                text, summary, _ = update(self.llm, slug, text, title, wins[k], forgotten,
                                          facts=facts, fixes=fixes, wait=self._wait_quiet)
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
            done.append((slug, sid, k))
            if slug != CORE:
                title = text.splitlines()[0][2:].strip()
        with self.lock:
            now = self.vault.proposal(slug)
            if now is None:
                return "missing"  # denied (or forgotten) while it was being redone
            if now.get("updated") != item.get("updated"):
                return "changed"  # a newer version was saved meanwhile; that one stands
            if self.vault.note_hash(slug) != seen or self.vault.forgotten_lines() != forgotten:
                return "stale"  # the note changed again meanwhile, or he forgot something: redone
            if not summaries:
                self.vault.delete_proposal(slug)
                print(f"[consolidator] refresh {slug}: nothing new left, proposal dropped",
                      flush=True)
                return "deleted"
            self.vault.replace_proposal(slug, title, text, "; ".join(summaries),
                                        item.get("sessions", []), item.get("sources", []))
            for key in done:  # old crashes mustn't leave a later redo's correction out
                self._crashes.pop(key, None)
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
            notes, used = [], 0  # the journal's news doesn't depend on it
        stats["tokens"] += used
        notes = _with_news(notes, journal_news(window, existing))
        with self.lock:
            known = self._elsewhere(None)
            kept = []
            last_try = self._last_try((sid, k))
            for note in notes:
                if note["fixes"] and last_try:
                    stats["rejected"].append(f"{note['slug']}: correction left out after "
                                             f"{MAX_CRASHES - 1} crashes")
                    note["fixes"] = []
                    if not note["facts"]:
                        continue
                # a fact the memory already has (even in other words) never reaches a rewrite
                note["facts"] = [f for f in note["facts"]
                                 if not any(_adds_nothing(f, b) for b in known)]
                # (not so for news: "the pump is not working" has every word of "the pump is
                # working", and is what it corrects)
                if note["facts"] or note["fixes"]:
                    kept.append(note)
                else:
                    stats["rejected"].append(f"{note['slug']}: already in memory")
            notes = kept
            abouts = {n["slug"]: self._about(n) for n in notes}
        for note in notes:
            stats["routed"].append(note["slug"])
            others = [f"{n['slug']} \u2014 {abouts[n['slug']]}" for n in notes
                      if n["slug"] != note["slug"] and n["facts"]]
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
                text, summary, used = update(
                    self.llm, slug, current, title, window, forgotten, facts=note["facts"],
                    fixes=note["fixes"], dump=self._dump(f"{sid}-w{k}-rewrite-{slug}.txt"),
                    correct_dump=self._dump(f"{sid}-w{k}-correct-{slug}.txt"),
                    wait=self._wait_quiet, about=about, others=others, elsewhere=elsewhere)
            except Rejected as exc:
                stats["rejected"].append(f"{slug}: {exc.reason}")
                return
            stats["tokens"] += used
            if slug != CORE:
                title = text.splitlines()[0][2:].strip()  # may carry a casing fix
            with self.lock:
                now = (self.vault.note_hash(slug), (self.vault.proposal(slug) or {}).get("updated"))
                if now == seen and self.vault.forgotten_lines() == forgotten:
                    self.vault.save_proposal(slug, title, text, summary, sid, k,
                                             window_tokens=self.window_tokens,
                                             facts=note["facts"], fixes=note["fixes"])
                    stats["proposals"] += 1
                    self._auto_commit(slug)
                    return
            # the note, its proposal or what's forgotten changed meanwhile: redo it once
        stats["rejected"].append(f"{slug}: kept changing during the rewrite")


class Worker:
    """Runs the consolidator in a background thread whenever it's kicked (a new log) and,
    after an error, again every `retry_seconds`. Never dies on an exception."""

    def __init__(self, consolidator: Consolidator, retry_seconds: float = 300, on_done=None):
        import threading

        self.consolidator = consolidator
        self.retry_seconds = retry_seconds
        self.on_done = on_done  # called when it used the model (warm.py)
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
            used = False
            try:
                while True:
                    with self._refresh_lock:
                        slug = self._refresh[0] if self._refresh else None
                    if slug is None:
                        break
                    used = True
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
                used = bool(self.consolidator.run_pending()) or used
                retry = False
            except LLMError as exc:
                print(f"[consolidator] LLM unavailable ({exc}); retrying in "
                      f"{int(self.retry_seconds)} s", flush=True)
                retry = True
            except Exception:
                print("[consolidator] crashed:\n" + traceback.format_exc(), flush=True)
                retry = True
            if self.on_done and (used or retry):  # a failed pass may have used it too
                self.on_done()
