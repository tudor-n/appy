# Appy 4.4 PR 1: version and startup — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Appy always knows his version, mentions what's new once after an update, and greets Tudor on every start (the start count only rarely), instead of greeting on the camera's first sighting of the day.

**Architecture:** A new `startup.py` holds everything about a start: reading `VERSION` and `WHATS_NEW.md`, the per-day start count in `~/.local/share/appy/starts.json`, and the greeting prompt. `main.py` appends the version line to the system prompt and queues the greeting as a new self-started source `startup` once startup is done. Only after that turn was said does it mark the version as announced. `presence/turns.hello_turn` loses its `first_today` path, so the camera only greets on a return.

**Tech Stack:** Python 3, unittest (`.venv/bin/python -m unittest discover -s tests -t .`), LM Studio/Gemma through the OpenAI client for the live check.

**Spec:** `docs/superpowers/specs/2026-12-12-proactivity-design.md` (section "PR 1").

**Working copy:** `~/dev/appy-44`, branch `feat/proactivity`. It has no `.venv`: run tests with `~/dev/appy/.venv/bin/python` from `~/dev/appy-44`, written below as `PY`.

## Global Constraints

- Version format: `jv<major>.<minor>.<patch>`. The "jv" prefix is intentional (Jarvis version). This PR is `jv4.4.0`.
- The system prompt is built once at startup and never changes during a run (KV cache).
- Proactive turns are self-started: queued as `(source, text, time.monotonic())`, and dropped as stale if Tudor spoke after they were queued or if they waited more than 30 s (`main.self_started_is_stale`).
- Start count: never mentioned for starts 1–2; from the 3rd, about one in three, a bit more likely as the count climbs.
- The greeting keeps today's style: one real thing via `greeting_seeds` (Tudor: "I actually enjoy the current greetings").
- Only the launcher's checkout (the one `~/.local/bin/appy` points into) counts starts and announces; dev runs do neither.
- "What's new" is announced only when `VERSION` is **newer** than the last announced version, and is marked announced only once the greeting was actually said.
- The startup greeting is said in focus mode too.
- Nothing about a start may crash Appy: a missing or broken `VERSION`, `WHATS_NEW.md` or `starts.json` means no version line, no news, or a count of 1, never an exception.

## Review Focus

1. **`starts.json` missing, empty, half-written or from another day.** Expected: the count starts at 1 for today, and the file is rewritten atomically. → test in Task 2.
2. **First start ever with no `announced_version` saved.** Expected: only the current version's section is announced, not the whole history. → test in Task 1 (`news_since(None, ...)`).
3. **Tudor talks before the greeting plays (stale drop).** Expected: the version is not marked announced, so the next start announces it. → covered by Task 4's wiring (mark only on `said`) and checked in its live run.
4. **Running an older checkout after a newer one** (e.g. `~/dev/appy` on an old branch with `APPY_OWN_STARTS=1`). Expected: no re-announcement and `announced_version` never goes backwards. → test in Task 2 (`mark_announced` keeps the newer).
5. **`WHATS_NEW.md` has no section for a version in range, or no file at all.** Expected: the versions it has are used; if none, no news and no crash. → test in Task 1.

---

### Task 1: `VERSION`, `WHATS_NEW.md` and reading them

**Files:**
- Create: `VERSION` (one line: `jv4.4.0`)
- Create: `WHATS_NEW.md`
- Create: `startup.py`
- Test: `tests/test_startup.py`

**Interfaces:**
- Produces, in `startup.py`:
  - `ROOT: Path` = the directory `startup.py` is in.
  - `read_version(root: Path = ROOT) -> str | None`: the stripped first line of `root/"VERSION"` if it parses, else None.
  - `parse_version(v: str | None) -> tuple[int, ...] | None`: `"jv4.4.0"` → `(4, 4, 0)`; anything not matching `^jv\d+(\.\d+)*$` → None.
  - `is_newer(a: str | None, b: str | None) -> bool`: True when `a` parses and (`b` doesn't, or `parse_version(a) > parse_version(b)`).
  - `whats_new(root: Path = ROOT) -> dict[str, str]`: version → that section's text (its lines joined with newlines, stripped), from `## <version>` headings in `WHATS_NEW.md`. Missing file → `{}`.
  - `news_since(announced: str | None, current: str | None, sections: dict[str, str]) -> str | None`: the sections of every version newer than `announced` and not newer than `current`, oldest first, each as `"<version>:\n<text>"` joined by a blank line. With `announced` None, only `current`'s section. None if nothing applies.

`WHATS_NEW.md` is written for Appy to retell, as plain bullets in his point of view:

```markdown
# What's new

Newest first. One section per version, a few plain lines Appy can retell in his own words.

## jv4.4.0
- You now know your own version number at all times.
- You greet Tudor every time you start, and if he restarts you a lot in one day you may tease him about it.
- After an update, you tell him what's new, once.
- The camera no longer greets him on the first sighting of the day; the startup greeting does that.
```

- [ ] **Step 1: Write the failing tests** in `tests/test_startup.py`, class `VersionTests`:

```python
def test_parse_version(self):
    self.assertEqual(startup.parse_version("jv4.4.0"), (4, 4, 0))
    self.assertEqual(startup.parse_version("jv4.10"), (4, 10))
    for bad in (None, "", "4.4.0", "jv", "jv4.x"):
        self.assertIsNone(startup.parse_version(bad))

def test_is_newer(self):
    self.assertTrue(startup.is_newer("jv4.4.0", "jv4.3.4"))
    self.assertTrue(startup.is_newer("jv4.10.0", "jv4.9.9"))   # numeric, not text order
    self.assertTrue(startup.is_newer("jv4.4.0", None))
    self.assertFalse(startup.is_newer("jv4.4.0", "jv4.4.0"))
    self.assertFalse(startup.is_newer("jv4.3.4", "jv4.4.0"))
    self.assertFalse(startup.is_newer(None, "jv4.4.0"))
    self.assertFalse(startup.is_newer("garbage", "jv4.4.0"))

def test_read_version(self):  # tmp dir with VERSION "jv4.4.0\n" -> "jv4.4.0"; no file -> None; "nonsense" -> None

def test_whats_new_sections(self):
    # tmp WHATS_NEW.md with "# What's new\n\nintro\n\n## jv4.4.1\n- b\n\n## jv4.4.0\n- a\n- a2\n"
    self.assertEqual(sections, {"jv4.4.1": "- b", "jv4.4.0": "- a\n- a2"})
    # no file -> {}

def test_news_since(self):
    s = {"jv4.4.2": "- c", "jv4.4.1": "- b", "jv4.4.0": "- a"}
    self.assertEqual(startup.news_since("jv4.4.0", "jv4.4.2", s), "jv4.4.1:\n- b\n\njv4.4.2:\n- c")
    self.assertEqual(startup.news_since(None, "jv4.4.2", s), "jv4.4.2:\n- c")   # first ever: only current
    self.assertIsNone(startup.news_since("jv4.4.2", "jv4.4.2", s))
    self.assertIsNone(startup.news_since("jv4.4.2", "jv4.4.1", s))            # older checkout
    self.assertEqual(startup.news_since("jv4.3.4", "jv4.4.1", {"jv4.4.1": "- b"}), "jv4.4.1:\n- b")  # gap
    self.assertIsNone(startup.news_since("jv4.3.4", "jv4.4.0", {}))

def test_repo_whats_new_covers_current_version(self):
    """Every release bumps VERSION and adds its WHATS_NEW.md section."""
    version = startup.read_version()
    self.assertIsNotNone(version)
    self.assertIn(version, startup.whats_new())
```

- [ ] **Step 2: Run to verify they fail**

Run: `PY -m unittest tests.test_startup -v`
Expected: FAIL / ERROR, `No module named 'startup'`

- [ ] **Step 3: Implement** `VERSION`, `WHATS_NEW.md` (content above) and the `startup.py` functions listed under Interfaces. Give the module a docstring in the repo's style: what it is, with the spec path.

- [ ] **Step 4: Run to verify they pass**

Run: `PY -m unittest tests.test_startup -v`
Expected: all `VersionTests` PASS

- [ ] **Step 5: Commit**

```bash
git add VERSION WHATS_NEW.md startup.py tests/test_startup.py
git commit -m "feat(startup): VERSION and WHATS_NEW.md, read and compared (4.4 PR 1)"
```

---

### Task 2: the start count and announced version (`starts.json`)

**Files:**
- Modify: `startup.py`
- Test: `tests/test_startup.py`

**Interfaces:**
- Consumes: `is_newer` (Task 1).
- Produces, in `startup.py`:
  - `STATE_FILE = Path.home() / ".local/share/appy/starts.json"`; `APPY_STARTS_FILE` in the environment overrides it (for test runs).
  - `class Starts(path: Path = STATE_FILE, today: Callable[[], date] = date.today)`:
    - `record() -> int`: today's count after counting this start. A file from another day, or a missing or unreadable one, starts at 1. Keeps `announced_version`. Saved atomically (tmp + `os.replace`, as `presence/places.py` does). An OSError on save is printed, and the count is still returned.
    - `announced() -> str | None`
    - `mark_announced(version: str) -> None`: saves it unless the saved one is newer (never goes backwards).
  - File format: `{"date": "YYYY-MM-DD", "count": int, "announced_version": str | null}`.
  - `own_starts(root: Path, env: Mapping[str, str], link: Path = Path.home() / ".local/bin/appy") -> bool`: `env["APPY_OWN_STARTS"]` of `"1"`/`"0"` decides when set. Otherwise True only if `link` resolves (`os.path.realpath`) to `root / "bin" / "appy"`. A missing link means False.
  - `mention_count(count: int | None, rng: random.Random) -> bool`: False for None or < 3; else `rng.random() < min(1/3 + 0.1 * (count - 3), 0.75)`.

- [ ] **Step 1: Write the failing tests**, class `StartsTests` (tmp dir per test; `today` injected):

```python
def test_counts_up_within_a_day(self):        # record() x3 -> 1, 2, 3
def test_new_day_starts_at_one(self):         # 3 starts on day 1, today -> day 2: record() == 1
def test_missing_or_broken_file_starts_at_one(self):
    for content in (None, "", "{", "[]", '{"date": 5}'):   # None: no file
        ...  # record() == 1, and the file now parses with count 1
def test_announced_survives_a_new_day(self):  # mark_announced("jv4.4.0"); next day record(); announced() == "jv4.4.0"
def test_announced_never_goes_backwards(self):
    s.mark_announced("jv4.4.1"); s.mark_announced("jv4.4.0")
    self.assertEqual(s.announced(), "jv4.4.1")
def test_unwritable_file_still_counts(self):  # path under a file (not a dir): record() returns 1, no exception
def test_env_overrides_the_state_file(self):  # with APPY_STARTS_FILE set, Starts() uses it (patch os.environ, read at construction)

def test_own_starts(self):
    # tmp: root/bin/appy exists; link -> root/bin/appy  => True
    # link -> other/bin/appy => False; no link => False
    # env {"APPY_OWN_STARTS": "1"} => True even with no link; {"APPY_OWN_STARTS": "0"} => False with a matching link

def test_mention_count(self):
    class R:  # fixed draw
        def __init__(self, x): self.x = x
        def random(self): return self.x
    self.assertFalse(startup.mention_count(None, R(0.0)))
    self.assertFalse(startup.mention_count(2, R(0.0)))
    self.assertTrue(startup.mention_count(3, R(0.30)))
    self.assertFalse(startup.mention_count(3, R(0.34)))
    self.assertTrue(startup.mention_count(5, R(0.50)))   # 1/3 + 0.2
    self.assertFalse(startup.mention_count(20, R(0.76)))  # capped at 0.75
```

- [ ] **Step 2: Run to verify they fail**

Run: `PY -m unittest tests.test_startup -v`
Expected: `StartsTests` ERROR (`Starts` / `own_starts` / `mention_count` not defined); `VersionTests` still PASS

- [ ] **Step 3: Implement** `Starts`, `own_starts`, `mention_count` and `STATE_FILE` in `startup.py`. Resolve the `APPY_STARTS_FILE` override in `Starts.__init__` when `path` is the default.

- [ ] **Step 4: Run to verify they pass**

Run: `PY -m unittest tests.test_startup -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add startup.py tests/test_startup.py
git commit -m "feat(startup): count starts per day, remember the announced version (4.4 PR 1)"
```

---

### Task 3: the startup greeting prompt

**Files:**
- Modify: `startup.py`
- Test: `tests/test_startup.py`

**Interfaces:**
- Consumes: `greeting_seeds.hello_note() -> str` (existing: a seed note, `greeting_seeds.LATER` before the seeds are gathered, or `""`), `presence.turns._part_of_day(hour) -> str` (existing).
- Produces: `startup_turn(hour: int, count: int | None, mention: bool, news: str | None, version: str | None) -> str`.

The text, exactly:
- Always: `"[presence] You just started up; Tudor is here, and it's {part_of_day}. Greet him in one short line, casual: something specific (what you two were on, or the time of day), not a stock line. No question unless something is due soon."`
- With `mention` and `count`: add `" This is the {ordinal} time he's started you today; you may tease him about it."`, where the ordinal is `third`, `fourth`… up to `tenth`, then `11th`, `12th`…
- With `news`: replace "Greet him in one short line" with "Greet him in two or three short lines". Add `" You were just updated to {version}. Tell him what's new, briefly, in your own words, as your own news (not a list):\n{news}"`. When both are present, the count sentence comes first, so the model can connect them ("…ah, that explains it").
- Then `greeting_seeds.hello_note()` as its own paragraph (`"\n\n" + note`) when not empty, as `presence.turns.hello_turn` does.

- [ ] **Step 1: Write the failing tests**, class `StartupTurnTests`. Patch `greeting_seeds.hello_note` to return `""` except where a test says otherwise.

```python
def test_plain_greeting(self):
    t = startup.startup_turn(15, 1, False, None, "jv4.4.0")
    self.assertTrue(t.startswith("[presence] You just started up; Tudor is here, and it's afternoon."))
    self.assertIn("one short line", t)
    self.assertNotIn("started you today", t)
    self.assertNotIn("updated", t)

def test_count_line(self):
    t = startup.startup_turn(20, 3, True, None, "jv4.4.0")
    self.assertIn("This is the third time he's started you today", t)
    self.assertIn("11th", startup.startup_turn(20, 11, True, None, "jv4.4.0"))
    self.assertNotIn("started you today", startup.startup_turn(20, 3, False, None, "jv4.4.0"))

def test_news(self):
    t = startup.startup_turn(9, 1, False, "jv4.4.0:\n- a", "jv4.4.0")
    self.assertIn("two or three short lines", t)
    self.assertIn("You were just updated to jv4.4.0.", t)
    self.assertTrue(t.rstrip().endswith("jv4.4.0:\n- a"))

def test_count_before_news(self):
    t = startup.startup_turn(20, 4, True, "jv4.4.0:\n- a", "jv4.4.0")
    self.assertLess(t.index("fourth time"), t.index("just updated"))

def test_seed_is_its_own_paragraph(self):
    # hello_note -> greeting_seeds.note("Fifi passed her health check")
    body, note = greeting_seeds.split_note(t)
    self.assertIn("Fifi passed", note)
    self.assertNotIn("Fifi passed", body)
```

- [ ] **Step 2: Run to verify they fail**

Run: `PY -m unittest tests.test_startup -v`
Expected: `StartupTurnTests` ERROR (`startup_turn` not defined)

- [ ] **Step 3: Implement `startup_turn`** in `startup.py`. Import `greeting_seeds` at call time, as `hello_turn` does, so tests can patch it.

- [ ] **Step 4: Run to verify they pass**

Run: `PY -m unittest tests.test_startup -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add startup.py tests/test_startup.py
git commit -m "feat(startup): the startup greeting prompt, with the rare start count and what's new (4.4 PR 1)"
```

---

### Task 4: no hello on the camera's first sighting of the day

**Files:**
- Modify: `presence/turns.py:38-75` (`hello_turn`, `hello_with_news`)
- Modify: `presence/__init__.py:115-118` (`on_arrive`)
- Modify: `dev/check_presence.py:49-59,99`, `dev/watch_presence.py:48`
- Test: `tests/test_presence_hub.py:49-74,281`, `tests/test_greeting_seeds.py:287-349`, `tests/test_compaction.py:187-188`

**Interfaces:**
- Produces: `hello_turn(away_s: float | None, place: str, mode: str, hour: int, printer: str | None = None) -> str | None` and `hello_with_news(away_s, place, mode, hour, kept_news)`. The `first_today` parameter is gone. `away_s` None (first sighting after a start) → None. The "first time today" sentence is removed.
- `Places` is unchanged: it still passes `first_today` to `on_arrive(away, first, place)`, and `on_arrive` ignores it.

- [ ] **Step 1: Update the tests to the new signature and behaviour**
  - `test_presence_hub.py`: the first-sighting cases (lines 49, 62, 67, 74) become `self.assertIsNone(hello_turn(None, "desk", "banter", 9))` and the same for `"doorway"` at 8. A back-after-9-h case keeps the long-away wording: `hello_turn(9 * 3600, "doorway", "banter", 8)` contains `"9 h out"`. Drop `first_today` from every other call.
  - `test_greeting_seeds.py` and `test_compaction.py`: calls with `(None, True, ...)` that test seeds or compaction become `(600, ...)`, a return after 10 min, which still gets a seed.

- [ ] **Step 2: Run to verify they fail**

Run: `PY -m unittest tests.test_presence_hub tests.test_greeting_seeds tests.test_compaction -v`
Expected: FAIL / ERROR (`hello_turn()` takes the old arguments)

- [ ] **Step 3: Implement**: drop `first_today` from `hello_turn` and `hello_with_news`, and return None when `away_s is None`. In `presence/__init__.on_arrive`, call `hello_with_news(away, place, ...)`. Update the two dev scripts' calls the same way, dropping their first-of-day cases. Update the comment on `hello_turn` to say the start greeting is now `startup.py`'s.

- [ ] **Step 4: Run the whole suite**

Run: `PY -m unittest discover -s tests -t .`
Expected: all PASS (if `test_agent`'s preheat-race test fails, rerun it alone first: it's known to be flaky under full-suite load)

- [ ] **Step 5: Commit**

```bash
git add presence/turns.py presence/__init__.py dev/check_presence.py dev/watch_presence.py tests/test_presence_hub.py tests/test_greeting_seeds.py tests/test_compaction.py
git commit -m "feat(presence): the camera no longer greets on the first sighting of the day (4.4 PR 1)"
```

---

### Task 5: wire it into `main.py`, plus README and live check

**Files:**
- Modify: `main.py` (`SELF_STARTED`/`TALK_ONLY` at :65-67; prompt after `system_prompt(...)` at ~:437; queue before the loop at ~:540; the self-started `finally` at ~:617-625; its log source at ~:597)
- Create: `dev/check_startup.py`
- Modify: `README.md` (a short "Version and startup" section)
- Test: `tests/test_misc.py` (or a new `tests/test_startup_wiring.py`)

**Interfaces:**
- Consumes: `read_version`, `whats_new`, `news_since`, `Starts`, `own_starts`, `mention_count`, `startup_turn` (Tasks 1–3).
- Produces: `version_line(version: str | None) -> str` in `startup.py` (`"You are Appy, version jv4.4.0."`, or `""` for None), and the self-started source `"startup"`.

Wiring:
1. **Sources.** Add `"startup"` to `SELF_STARTED` and `TALK_ONLY`. It's logged as `"presence"`, so the memory side leaves its prompt out. It is not gated by mode, so it's said in focus mode too.
2. **Prompt.** Right after `prompt = system_prompt(load_system_prompt(), context)`: `version = startup.read_version()`. If `version_line(version)` is not empty, append it as its own paragraph (`"\n\n" + line`).
3. **Queue.** Just before `print("Appy ready …")`:
   - `own = startup.own_starts(startup.ROOT, os.environ)`; `starts = startup.Starts() if own else None`.
   - `count = starts.record() if starts else None`.
   - `news = startup.news_since(starts.announced(), version, startup.whats_new()) if starts else None`.
   - `queue_self_started("startup", startup.startup_turn(datetime.now().hour, count, startup.mention_count(count, random.Random()), news, version))`.
   - Print `[startup] start N today (own)` or `[startup] dev run: not counted`, and `[startup] announcing <version>` when there is news.
4. **Announced only when said.** In the self-started `finally`: `elif source == "startup" and said and news and starts: starts.mark_announced(version)`. A dropped (stale) greeting marks nothing.

- [ ] **Step 1: Write the failing test** for `version_line`, and a wiring check that reads `main.py`'s constants:

```python
def test_version_line(self):
    self.assertEqual(startup.version_line("jv4.4.0"), "You are Appy, version jv4.4.0.")
    self.assertEqual(startup.version_line(None), "")

def test_startup_is_a_talk_only_self_started_source(self):
    import main
    self.assertIn("startup", main.SELF_STARTED)
    self.assertIn("startup", main.TALK_ONLY)
```

- [ ] **Step 2: Run to verify it fails**

Run: `PY -m unittest tests.test_startup -v`
Expected: ERROR (`version_line` not defined) and FAIL (`"startup"` not in `SELF_STARTED`)

- [ ] **Step 3: Implement** `version_line` and the four wiring points above.

- [ ] **Step 4: Run the whole suite**

Run: `PY -m unittest discover -s tests -t .`
Expected: all PASS

- [ ] **Step 5: Write `dev/check_startup.py`**, modelled on `dev/check_presence.py`: same system prompt build, plus `version_line("jv4.4.0")`, same model call (`tool_choice="none"`, temperature 0.4, effort none). Cases: plain (count 1), count 3 with mention, count 5 with mention, news only (the real `jv4.4.0` section), count 4 with mention plus news. Each case gets a fixed fake seed note. Checks per reply:
   - starts with an `[expression]` tag, and no tool call;
   - no `[presence]` echo;
   - plain and count-only replies are at most 25 words, news replies at most 60;
   - count cases name the number or word ("3", "three", "third", "fifth"…);
   - news cases name at least one feature ("version", "greet", "start", "what's new", "update");
   - no reply reads its news as a list (no line starting with "-" or "1.").

   Print PASS/FAIL per line and a total, like `check_presence`.

- [ ] **Step 6: Run the live check** (needs the Mac's LM Studio up; reads `.env` from the working copy, so copy or symlink `~/dev/appy/.env` and `prompt.txt` into `~/dev/appy-44` first. Both are gitignored, so they won't be committed.)

Run: `PY dev/check_startup.py 3`
Expected: at least 14/15 PASS. Paste every reply into the PR description, so Tudor can judge the tone.

- [ ] **Step 7: Live run as a second copy** (per the memory note on test overlay copies: ports 8011/8012 via `dbus-run-session`, with `APPY_WS_URL` / `APPY_PILL_ADDR`). Use `APPY_OWN_STARTS=1 APPY_STARTS_FILE=<scratch>/starts.json`. Start it three times:
   1. Start 1 announces jv4.4.0; check `starts.json` gets `announced_version`.
   2. Start 2 gives a plain greeting, with no news.
   3. Delete `announced_version` from the file, then speak during boot so the greeting is dropped as stale; check the file still has no `announced_version`.

- [ ] **Step 8: README.** Add a "Version and startup" section: `VERSION` and `WHATS_NEW.md` are bumped together by every release PR; the start greeting; `starts.json`; `APPY_OWN_STARTS` and `APPY_STARTS_FILE`.

- [ ] **Step 9: Commit**

```bash
git add main.py startup.py tests/test_startup.py dev/check_startup.py README.md
git commit -m "feat: greet on every start, know the version, tell what's new once (4.4 PR 1)"
```
