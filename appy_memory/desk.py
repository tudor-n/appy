"""The desk on the Mac: tasks, reminders, notes, and a spec and journal per project.

Layout under DESK_DIR (its own git repo, apart from the memory vault):
  general/tasks.md, general/notes.md          things that belong to no project
  projects/<slug>/tasks.md|spec.md|journal.md|notes.md
  log/YYYY-MM.md                              raw record of every add (gitignored, never rewritten)

Only code writes here. Every change is a commit whose subject starts with "desk: " and whose
body names the session; undo is `git revert`. Files are read fresh on every call and written
only when their text changed; lines this code can't parse are left where they are.
The server serialises calls (there is no locking here).
"""
from __future__ import annotations

import datetime
import os
import re
import unicodedata
import secrets
from pathlib import Path

from . import desk_files as df
from .gitrepo import GitError, GitRepo
from .vault import VaultError, _same_commit, _write_atomic

KINDS = ("task", "reminder", "note", "spec", "journal")
PARTS = ("spec", "tasks", "journal", "notes")
PRIOS = ("high", "normal", "low")
GENERAL = "general"
READ_CAP = 4800
MAX_HITS = 15
MAX_TEXT = 500
MAX_BODY = 20000
MAX_SAID = 2000
GITIGNORE = "log/\n"
NO_TIME_NOTE = "no time given: put it on the list as a task"
_SLUG = re.compile(r"^[a-z0-9-]{1,64}$")
_SESSION = re.compile(r"^[\w.-]{1,64}$")
_CHANGE_FIELDS = ("due", "remind", "prio", "text", "move_to")
# Words that can follow a project's name and still mean that project ("dummy arm"); any
# other suffix ("fifi-v2") is a sibling project of its own
_GENERIC_SUFFIX = ("arm", "robot", "bot", "project", "app", "tech")
# Dropped from a new project's name: "dummy-tech" is the memory note about Dummy, not a
# project of its own (seen live, with an empty desk)
_META_SUFFIX = ("tech", "project")


def _clean(text) -> str:
    """One line: any whitespace (newlines too) becomes a space, and the field separator
    can't be smuggled in, so text can't break the line format or add lines."""
    return re.sub(r"\s+", " ", str(text if text is not None else "")).strip().replace(" · ", " - ")


def _session(sid) -> str:
    sid = str(sid or "")
    return sid if _SESSION.match(sid) else "unknown"


def _when(value):
    if value is None or str(value).strip() == "":
        return None
    try:
        return df.check_when(value)
    except ValueError as exc:
        raise VaultError(400, str(exc))


def _prio(value) -> str:
    value = "normal" if value in (None, "") else str(value)
    if value not in PRIOS:
        raise VaultError(400, "prio must be high, normal or low")
    return value


def _check_text(text) -> str:
    text = _clean(text)
    if not text:
        raise VaultError(400, "the text is empty")
    if len(text) > MAX_TEXT:
        raise VaultError(400, "that's too long (max %d characters)" % MAX_TEXT)
    return text


def _check_body(body) -> "list[str] | None":
    """A note's body as its indented lines, or None when there's none. Multi-line on purpose
    (a whiteboard's Markdown and Mermaid), so it isn't _clean'ed; it sits indented under the
    note's line, where the one-line formats can't mistake it for a note or an item."""
    text = str(body if body is not None else "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return None
    if len(text) > MAX_BODY:
        raise VaultError(400, "the body is too long (max %d characters)" % MAX_BODY)
    lines = text.strip("\n").split("\n")
    return [df.BODY_INDENT + l.rstrip() if l.strip() else "" for l in lines]


def _phrase(when: str, today: datetime.date) -> str:
    day = df.when_date(when)
    delta = (day - today).days
    if delta == 0:
        out = "today"
    elif delta == 1:
        out = "tomorrow"
    elif 1 < delta < 7:
        out = day.strftime("%a")
    else:
        out = "%d %s" % (day.day, day.strftime("%b"))
    return out + (" " + when[11:] if len(when) > 10 else "")


def _append_line(text: str, title: str, line: str) -> str:
    lines = text.split("\n") if text else []
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines or not lines[0].startswith("# "):
        lines.insert(0, "# " + title)
    lines.append(line)
    return "\n".join(lines) + "\n"


def _title_from_slug(slug: str) -> str:
    return slug.replace("-", " ").capitalize()


class _Tx:
    """Files staged in memory and written (and committed) together."""

    def __init__(self, desk: "Desk"):
        self.desk = desk
        self.staged: dict = {}
        self.removed: set = set()  # files to delete (a renamed project's old files)

    def read(self, rel: str) -> str:
        if rel in self.staged:
            return self.staged[rel]
        path = self.desk.root / rel
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def commit(self, subject: str, body: str):
        root = self.desk.root
        old = {}
        for rel, new in self.staged.items():
            path = root / rel
            before = path.read_text(encoding="utf-8") if path.exists() else None
            if before != new:
                old[rel] = before
        gone = {rel: (root / rel).read_text(encoding="utf-8")
                for rel in self.removed if (root / rel).exists()}
        try:
            for rel in old:
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                _write_atomic(path, self.staged[rel])
            for rel in gone:
                (root / rel).unlink()
            for folder in {(root / rel).parent for rel in gone}:
                try:
                    folder.rmdir()  # only once it's empty
                except OSError:
                    pass
            return self.desk.git.commit(subject, body, paths=(".",)) if old or gone else None
        except (GitError, OSError) as exc:
            for rel, text in gone.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                _write_atomic(root / rel, text)
            for rel, before in old.items():
                path = root / rel
                if before is None:
                    path.unlink(missing_ok=True)
                    try:
                        path.parent.rmdir()
                    except OSError:
                        pass
                else:
                    _write_atomic(path, before)
            raise VaultError(500, "saving to the desk failed: %s" % exc)


class Desk:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.git = GitRepo(self.root, prefix="desk: ", init_subject="desk: init")

    # -- setup -----------------------------------------------------------------------

    def open(self) -> "Desk":
        for d in (self.root / "general", self.root / "projects", self.root / "log"):
            d.mkdir(parents=True, exist_ok=True)
        self.git.init()
        ignore = self.root / ".gitignore"
        if not ignore.exists() or "log/" not in ignore.read_text(encoding="utf-8").split():
            text = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
            if text and not text.endswith("\n"):
                text += "\n"
            ignore.write_text(text + GITIGNORE, encoding="utf-8")
        self.git.commit("desk: init")
        return self

    # -- projects ----------------------------------------------------------------------

    @staticmethod
    def _rel(slug: str, part: str) -> str:
        return "%s/%s.md" % (GENERAL if slug == GENERAL else "projects/" + slug, part)

    def _project_slugs(self) -> list:
        base = self.root / "projects"
        if not base.is_dir():
            return []
        return sorted(p.name for p in base.iterdir() if p.is_dir() and _SLUG.match(p.name))

    def _title(self, slug: str, tx=None) -> str:
        if slug == GENERAL:
            return "General"
        rel = self._rel(slug, "tasks")
        text = tx.read(rel) if tx else (self.root / rel).read_text(encoding="utf-8") \
            if (self.root / rel).exists() else ""
        first = text.split("\n", 1)[0]
        if first.startswith("# ") and first[2:].strip():
            return first[2:].strip()
        return _title_from_slug(slug)

    @staticmethod
    def _normalise(project) -> str:
        if project is None or str(project).strip() == "":
            return GENERAL
        slug = re.sub(r"\s+", "-", str(project).strip().lower())
        if not _SLUG.match(slug):
            raise VaultError(400, "bad project %r: use lowercase letters, digits and dashes" % str(project)[:40])
        return slug

    def _match(self, slug: str):
        """The existing project `slug` means, or None: the same slug (any case), an existing
        title written with dashes, or an existing slug followed only by generic words
        ("dummy-arm" -> "dummy", but "fifi-v2" is not "fifi")."""
        if slug == GENERAL:
            return GENERAL
        existing = self._project_slugs()
        if slug in existing:
            return slug
        # Dashes and punctuation aside: "mark-2-ninurta" is "mark-2---ninurta" ("Mark 2 - Ninurta")
        def plain(text: str) -> str:
            return "-".join(re.findall(r"[^\W_]+", text.lower()))
        for named in ({plain(self._title(s)): s for s in existing}, {plain(s): s for s in existing}):
            if plain(slug) in named:
                return named[plain(slug)]
        prefixed = [s for s in existing if slug.startswith(s + "-") and all(
            w in _GENERIC_SUFFIX for w in slug[len(s) + 1:].split("-"))]
        return max(prefixed, key=len) if prefixed else None

    def _resolve(self, project, tx: _Tx):
        """(slug, created): the project to use, staging a new one when nothing matches."""
        slug = self._normalise(project)
        found = self._match(slug)
        if found:
            return found, False
        words = slug.split("-")
        while len(words) > 1 and words[-1] in _META_SUFFIX:
            words.pop()
        slug = "-".join(words)
        for part in PARTS:  # a new project starts with all four files, each just a title
            tx.staged.setdefault(self._rel(slug, part), "# %s\n" % _title_from_slug(slug))
        return slug, True

    def _existing(self, project) -> str:
        slug = self._normalise(project)
        found = self._match(slug)
        if not found:
            raise VaultError(404, "no project '%s'" % slug)
        return found

    def rename(self, project, to, session: str = "", now=None) -> dict:
        """Give a project a new name: its folder moves to the new name's slug and every
        file's title changes, in one commit (undo brings it all back). Refuses a name
        another project has: merging two projects isn't a rename."""
        old = self._existing(project)
        if old == GENERAL:
            raise VaultError(400, "General isn't a project: it can't be renamed")
        title = _clean(to).strip()
        if not title:
            raise VaultError(400, "rename needs the new name")
        title = title[0].upper() + title[1:]
        # the slug keeps what a slug can hold ("Fifi 2.0" -> fifi-20, "Fifi's arm" -> fifis-arm,
        # "Mașină" -> masina)
        plain = unicodedata.normalize("NFKD", title.lower()).encode("ascii", "ignore").decode()
        plain = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s-]", "", plain)).strip(" -")
        if not plain:
            raise VaultError(400, "a name needs a letter or a digit")
        new = re.sub(r"-{2,}", "-", self._normalise(plain))
        if new == GENERAL:
            raise VaultError(400, "General is taken: pick another name")
        if new != old and new in self._project_slugs():
            raise VaultError(409, "there's already a project '%s': pick another name" % new)
        was = self._title(old)
        if new == old and title == was:
            # no commit, so no pill: a pill's plain Undo would revert an unrelated change
            raise VaultError(400, "it's already called %s" % title)
        known = {self._rel(old, part).rsplit("/", 1)[-1] for part in PARTS}
        folder = self.root / "projects" / old
        others = sorted(p.name for p in folder.iterdir()
                        if p.name not in known and not p.name.startswith(".")) if new != old else []
        if others:
            raise VaultError(409, "projects/%s has other files (%s): move them first"
                             % (old, ", ".join(others[:3])))
        tx = _Tx(self)
        for part in PARTS:
            path = self.root / self._rel(old, part)
            text = path.read_text(encoding="utf-8") if path.exists() else ""
            lines = text.split("\n")
            if lines and lines[0].startswith("# "):
                lines[0] = "# " + title
            else:
                lines.insert(0, "# " + title)
            tx.staged[self._rel(new, part)] = "\n".join(lines) if text else "# %s\n" % title
            if new != old:
                tx.removed.add(self._rel(old, part))
        if new != old:  # a Finder .DS_Store: gone in this commit (undo brings it back)
            for p in folder.iterdir():
                if p.is_file() and p.name.startswith("."):
                    p.unlink()
        sha = tx.commit("desk: rename %s: %s" % (old, title), "session=" + _session(session))
        return {"project": new, "title": title, "was": old, "commit": sha,
                "summary": "Renamed %s → %s" % (was, title)}

    def delete_project(self, project, session: str = "") -> dict:
        """Delete a project and everything in it (its four files), in one commit: undo
        brings it all back. Refuses General, and a folder holding files of its own (they
        can't come back through an undo of text files)."""
        slug = self._existing(project)
        if slug == GENERAL:
            raise VaultError(400, "General isn't a project: it can't be deleted")
        known = {self._rel(slug, part).rsplit("/", 1)[-1] for part in PARTS}
        folder = self.root / "projects" / slug
        others = sorted(p.name for p in folder.iterdir()
                        if p.name not in known and not p.name.startswith("."))
        if others:
            raise VaultError(409, "projects/%s has other files (%s): move them first"
                             % (slug, ", ".join(others[:3])))
        title, left = self._title(slug), len(self._open_items(slug))
        tx = _Tx(self)
        for part in PARTS:
            tx.removed.add(self._rel(slug, part))
        for p in folder.iterdir():  # a Finder .DS_Store: gone in this commit too
            if p.is_file() and p.name.startswith("."):
                p.unlink()
        sha = tx.commit("desk: delete project %s: %s" % (slug, title), "session=" + _session(session))
        return {"project": slug, "title": title, "open": left, "commit": sha,
                "summary": "Deleted the project %s" % title}

    def remove_spec(self, project, which, session: str = "") -> dict:
        """Take a line out of a project's spec: by its key ("Power"), or a plain bullet by
        its text. 404 when no line matches."""
        slug = self._part(project, "spec")
        rel = self._rel(slug, "spec")
        tx = _Tx(self)
        text, gone = df.remove_spec_line(tx.read(rel), _clean(which))
        if not gone:
            raise VaultError(404, "no spec line '%s' in %s" % (_clean(which)[:60], self._title(slug)))
        tx.staged[rel] = text
        title = self._title(slug)
        sha = tx.commit("desk: remove spec %s: %s" % (slug, gone[0][:50]), "session=" + _session(session))
        return {"project": slug, "title": title, "removed": gone, "commit": sha,
                "summary": "Removed from %s's spec: %s" % (title, "; ".join(gone))}

    def projects(self) -> list:
        seen: dict = {}
        for date, files in self.git.recent_touches():
            for f in files:
                parts = f.split("/")
                if len(parts) > 2 and parts[0] == "projects" and parts[1] not in seen:
                    seen[parts[1]] = date
        out = []
        for slug in self._project_slugs():
            items = [it for it, _ in self._open_items(slug)]
            out.append({"slug": slug, "title": self._title(slug), "open": len(items),
                        "changed": seen.get(slug, "")})
        order = list(seen)
        return sorted(out, key=lambda p: (order.index(p["slug"]) if p["slug"] in order else len(order),
                                          p["slug"]))

    # -- items -------------------------------------------------------------------------

    def _slugs(self) -> list:
        return [GENERAL] + self._project_slugs()

    def _open_items(self, only=None) -> list:
        """[(Item, slug)] for open items, in file order (general first)."""
        found = []
        for slug in self._slugs():
            if only and slug != only:
                continue
            path = self.root / self._rel(slug, "tasks")
            if not path.exists():
                continue
            for line in path.read_text(encoding="utf-8").split("\n"):
                item = df.parse_item(line)
                if item and not item.done:
                    found.append((item, slug))
        return found

    def _entry(self, item: df.Item, slug: str, today: datetime.date) -> dict:
        text, overdue = df.label(item, today)
        return {"id": item.id, "text": item.text, "kind": item.kind, "label": text,
                "prio": item.prio, "overdue": overdue,
                "project": None if slug == GENERAL else slug,
                "due": item.due, "remind": item.remind}

    def _new_id(self, kind: str) -> str:
        taken = set()
        for slug in self._slugs():
            path = self.root / self._rel(slug, "tasks")
            if path.exists():
                for line in path.read_text(encoding="utf-8").split("\n"):
                    item = df.parse_item(line)
                    if item:
                        taken.add(item.id)
        prefix = "t-" if kind == "task" else "r-"
        while True:
            new = prefix + secrets.token_hex(2)
            if new not in taken:
                return new

    def agenda(self, project=None, today=None) -> dict:
        today = today or datetime.date.today()
        only = self._existing(project) if project else None
        items = self._open_items(only)
        ranked = sorted(((df.agenda_key(it, today, pos), it, slug)
                         for pos, (it, slug) in enumerate(items)), key=lambda r: r[0])
        return {"items": [self._entry(it, slug, today) for _, it, slug in ranked],
                "total": len(items)}

    # -- add ---------------------------------------------------------------------------

    def add(self, kind, text, project=None, due=None, remind=None, prio=None, section=None,
            said="", session="", now=None, body=None) -> dict:
        """`body`: only for a note, its extra lines (a whiteboard's Markdown), kept indented
        under the note's line."""
        now = now or datetime.datetime.now()
        today = now.date()
        if kind not in KINDS:
            raise VaultError(400, "kind must be one of %s" % ", ".join(KINDS))
        # a spec's facts are its lines, so they're split before the text is made one line
        facts = ([_check_text(f) for f in df.spec_lines(str(text or ""))]
                 if kind == "spec" else [])
        text = _check_text(text)
        body_lines = _check_body(body)
        if body_lines and kind != "note":
            raise VaultError(400, "only a note takes a body")
        due, remind, prio = _when(due), _when(remind), _prio(prio)
        note = ""
        if kind == "reminder" and not remind:
            kind, note = "task", NO_TIME_NOTE
        tx = _Tx(self)
        slug, created = self._resolve(project, tx)
        if kind in ("spec", "journal") and slug == GENERAL:
            raise VaultError(400, "spec and journal need a project")
        title = self._title(slug, tx)
        replaced = None
        if kind in ("task", "reminder"):
            item = df.Item(id=self._new_id(kind), kind=kind, text=text, done=False,
                           due=due, remind=remind, prio=prio)
            rel, line = self._rel(slug, "tasks"), df.format_item(item)
            tx.staged[rel] = _append_line(tx.read(rel), title, line)
            when = ("due " + _phrase(due, today)) if due else ("remind " + _phrase(remind, today) if remind else "")
            summary = "Filed under %s%s" % (title, " · " + when if when else "")
        elif kind == "note":
            rel = self._rel(slug, "notes")
            new = df.append_dated(tx.read(rel), title, today, text, journal=False)
            line = new.rstrip("\n").rsplit("\n", 1)[-1]
            if body_lines:
                new = new.rstrip("\n") + "\n" + "\n".join(body_lines) + "\n"
            tx.staged[rel] = new
            summary = "Noted in %s" % title
        elif kind == "journal":
            rel = self._rel(slug, "journal")
            tx.staged[rel] = df.append_dated(tx.read(rel), title, today, text, journal=True)
            line, summary = "- " + text, "Journal: %s" % title
        else:  # spec: one list, a `key: value` fact per line (`section` is ignored)
            rel, jrel = self._rel(slug, "spec"), self._rel(slug, "journal")
            keys = []
            for fact in facts:
                key, sep, value = fact.partition(":")
                key, value = key.strip(), value.strip()
                if sep and (not key or not value):
                    raise VaultError(400, "a spec line looks like 'key: value'")
                tx.staged[rel], old = df.set_spec_line(tx.read(rel), title, fact)
                keys.append(key if sep else fact)
                if old is not None and old != value:
                    replaced = replaced or old
                    tx.staged[jrel] = df.append_dated(
                        tx.read(jrel), title, today, "spec: %s %s → %s" % (key, old, value),
                        journal=True)
            line = "\n".join("- " + f for f in facts)
            if len(facts) > 1:
                summary = "Spec: %s · %s" % (title, ", ".join(keys))
            else:
                key, sep, value = facts[0].partition(":")
                summary = ("Spec: %s · %s → %s" % (title, key.strip(), value.strip()) if sep
                           else "Spec: %s · %s" % (title, facts[0]))
        sid = _session(session)
        sha = tx.commit("desk: %s %s: %s" % (kind, slug, text[:60]), "session=" + sid)
        self._log(now, sid, said, rel, line)
        out = {"id": item.id if kind in ("task", "reminder") else None, "kind": kind,
               "project": None if slug == GENERAL else slug, "title": title, "file": rel,
               "line": line, "created_project": created, "replaced": replaced,
               "commit": sha, "summary": summary, "note": note}
        if body_lines:
            out["body_lines"] = len(body_lines)  # the laptop knows this Mac kept the body
        return out

    def _log(self, now: datetime.datetime, sid: str, said, rel: str, line: str) -> None:
        path = self.root / "log" / (now.strftime("%Y-%m") + ".md")
        entry = "<!-- %s session=%s -->\nsaid: %s\nfiled: %s · %s\n\n" % (
            now.isoformat(timespec="seconds"), sid, _clean(said)[:MAX_SAID], rel, line)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(entry)
        except OSError:
            pass  # the raw log is a courtesy; the filed change already stands

    # -- changing items ------------------------------------------------------------------

    def item(self, item_id: str, action: str, now=None, session: str = "", **fields) -> dict:
        now = now or datetime.datetime.now()
        today = now.date()
        if action not in ("done", "undone", "change", "delete"):
            raise VaultError(400, "action must be done, undone, change or delete")
        unknown = [k for k in fields if k not in _CHANGE_FIELDS]
        if unknown or (fields and action != "change"):
            raise VaultError(400, "can't set %s" % ", ".join(unknown or sorted(fields)))
        tx = _Tx(self)
        found = None
        for slug in self._slugs():
            rel = self._rel(slug, "tasks")
            lines = tx.read(rel).split("\n")
            for i, line in enumerate(lines):
                it = df.parse_item(line)
                if it and it.id == item_id:
                    found = (slug, rel, lines, i, it)
                    break
            if found:
                break
        if not found:
            raise VaultError(404, "no item %s" % item_id)
        slug, rel, lines, i, it = found
        new_slug = slug
        if action == "done":
            it.done, it.done_on = True, it.done_on or today.isoformat()
            word = "Done"
        elif action == "undone":
            it.done, it.done_on = False, None
            word = "Reopened"
        elif action == "delete":
            word = "Deleted"
        else:
            word = "Changed"
            if fields.get("text") is not None:
                it.text = _check_text(fields["text"])
            for name in ("due", "remind"):
                if fields.get(name) is not None:
                    setattr(it, name, _when(fields[name]))
            if fields.get("prio") is not None:
                it.prio = _prio(fields["prio"])
            if fields.get("move_to") not in (None, ""):
                new_slug, _ = self._resolve(fields["move_to"], tx)
        if action == "delete":
            del lines[i]
            tx.staged[rel] = "\n".join(lines)
        elif new_slug != slug:
            del lines[i]
            tx.staged[rel] = "\n".join(lines)
            drel = self._rel(new_slug, "tasks")
            tx.staged[drel] = _append_line(tx.read(drel), self._title(new_slug, tx), df.format_item(it))
        else:
            lines[i] = df.format_item(it)
            tx.staged[rel] = "\n".join(lines)
        subject = "desk: %s %s: %s" % (word.lower(), item_id, it.text[:50])
        sha = tx.commit(subject, "session=" + _session(session))
        out = self._entry(it, new_slug, today)
        out["done"] = it.done
        return {"item": out, "commit": sha, "summary": "%s: %s" % (word, it.text)}

    # -- reading -------------------------------------------------------------------------

    def _part(self, project, part):
        if part not in PARTS:
            raise VaultError(400, "part must be one of %s" % ", ".join(PARTS))
        slug = self._existing(project)
        if slug == GENERAL and part in ("spec", "journal"):
            raise VaultError(400, "spec and journal need a project")
        return slug

    def _file(self, slug: str, part: str) -> str:
        path = self.root / self._rel(slug, part)
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def search(self, q: str, project=None) -> dict:
        needle = _clean(q).lower()
        if not needle:
            raise VaultError(400, "say what to search for")
        only = self._existing(project) if project else None
        hits = []
        for slug in self._slugs():
            if only and slug != only:
                continue
            for part in PARTS:
                day = ""
                for raw in self._file(slug, part).split("\n"):
                    line = raw.rstrip("\r").strip()
                    if part == "journal" and line.startswith("## "):
                        day = line[3:].strip()
                    if not line or line.startswith("#"):
                        continue
                    date = day if part == "journal" else (
                        line[2:12] if part == "notes" and re.match(r"^\d{4}-\d{2}-\d{2}$", line[2:12]) else "")
                    if needle in line.lower():
                        hits.append({"file": self._rel(slug, part), "date": date, "line": line[:200]})
        hits.reverse()  # later lines first, then newest day first (the sort is stable)
        hits.sort(key=lambda h: h["date"], reverse=True)
        return {"hits": hits[:MAX_HITS], "more": max(0, len(hits) - MAX_HITS)}

    def read(self, project: str, part: str) -> dict:
        slug = self._part(project, part)
        text = self._file(slug, part)
        if part == "journal":
            lines = []
            for day in df.parse_journal(text):
                lines.append("## " + day["date"])
                lines += ["- " + e for e in reversed(day["entries"])]
        elif part == "notes":
            lines = []
            for n in df.parse_notes(text, with_body=True):
                lines.append("- %s%s%s" % (n["date"], df.SEP, n["text"]))
                lines += [df.BODY_INDENT + l if l else "" for l in n.get("body", "").split("\n")
                          if "body" in n]
        else:
            lines = text.splitlines()
        kept, size = [], 0
        for line in lines:  # newest first for journal and notes, so the cap drops the oldest
            if size + len(line) + 1 > READ_CAP:
                break
            kept.append(line)
            size += len(line) + 1
        return {"project": slug, "part": part, "text": "\n".join(kept), "more": len(lines) - len(kept)}

    def view(self, project: str, part: str, today=None) -> dict:
        slug = self._part(project, part)
        out = {"slug": slug, "title": self._title(slug), "part": part}
        text = self._file(slug, part)
        if part == "spec":
            out["sections"] = df.parse_spec(text)
        elif part == "journal":
            out["days"] = df.parse_journal(text)
        elif part == "notes":
            out["lines"] = df.parse_notes(text)
        else:
            out["items"] = self.agenda(slug, today=today)["items"]
            out["more"] = 0
        return out

    # -- undo ----------------------------------------------------------------------------

    def undo(self, expect=None, session: str = "") -> dict:
        """Revert the newest desk change. With `expect` (a commit), only if that is still
        the newest one: the overlay's Undo names exactly what it shows."""
        target = self.git.undo_target()
        if expect and (target is None or not _same_commit(target[0], expect)):
            raise VaultError(409, "the desk changed since: a newer change has to be undone first")
        if target is None:
            return {"undone": None, "commit": None}
        sha, subject = target
        try:
            new = self.git.revert(sha, "session=" + _session(session))
        except GitError as exc:
            raise VaultError(500, "undo failed: %s" % exc)
        return {"undone": subject, "commit": new}
