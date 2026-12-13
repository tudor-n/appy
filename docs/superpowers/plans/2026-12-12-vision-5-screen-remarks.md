# Appy 4.5 PR 5: screen remarks. Implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task, under superpowers:test-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Appy sometimes brings up what Tudor is doing on the laptop on his own: three screen event lines (a long stretch in one app or project, opening a notable app, coming back to a project after days away) and a `screen` opener kind. All of it runs inside 4.4's opener machinery: its spacing, rotation, cooldowns and back-off.

**Architecture:** A new `presence/screen.py` holds `ScreenWatch`. It reads PR 2's `activity.Activity` and decides which screen event is due (`event()`) and what the `screen` opener can talk about (`topic()`). It's pure rules over a fake-able activity and a clock. `presence/remarks.Remarks` gets a `screen` attribute, as it has `topics`. Its `_event_due` returns the event `"screen"` (the `ScreenEvent` is kept on the side) only while he's settled at the desk. `presence/__init__.remarks_for`'s `say()` turns a screen event into `turns.screen_turn(...)`, and adds `"screen"` to the opener kinds `Kinds.pick` rotates. Both are queued as `"proactive"`, as 4.4's event lines are, so `main.py` (`REMARK_LIKE`), the back-off and the stale-drop rules need no change. `main.py` builds the watch after `activity`, with the greeting seeds' `is_fresh`/`use` as its cooldown.

**Tech Stack:** Python 3 stdlib, unittest; LM Studio/Gemma for the live check.

**Spec:** `docs/superpowers/specs/2026-12-12-vision-design.md` §2c (and §2b, anti-goals), on top of `docs/superpowers/specs/2026-12-12-proactivity-design.md` "PR 3" and `docs/superpowers/plans/2026-12-12-proactivity-3-openers.md`.

## Global Constraints

- **Event lines (spec 2c):**
  - a long stretch in one app or project, **≥ 90 min** (`activity.stretch()`; going away for under 120 s doesn't reset it);
  - opening a notable app (default: **Bambu Studio, KiCad, Dummy's app**, configurable with `APPY_SCREEN_APPS`, a comma-separated list of friendly names). Bambu Studio's line also gets the printer's state when one is known;
  - coming back to a Claude Code project after **≥ 3 days** away (`activity.days_away`).
- **The opener kind `screen`:** one real fact about what he's on now: the place and its stretch, or today's total for it when that's the bigger fact. It rotates with 4.4's kinds through `presence.openers.Kinds`.
- **Only while presence has him settled at the desk.** Banter only. The same spacing and back-off: `OpenerClock.event_ok()` and `opener_due()`, `REPLY_S`, and two ignored lines bring the dry line and an hour of quiet.
- Never on a window switch: no `subscribe` callbacks, only polled state with thresholds. Nothing taken from window titles: only `place` strings (app names, "Claude Code on <repo>") and durations.
- **Off switches:**
  - `APPY_SCREEN_REMARKS=0`;
  - nothing at all when `APPY_ACTIVITY=0` (no activity), `APPY_OPENERS=0` (no opener clock) or the cameras are off (no `Remarks`).
- One fact per line, from code. The prompts say not to guess at what he's doing in the app.
- **Cooldown keys** are shared with the greeting seeds (`GreetingSeeds.is_fresh` / `use`, ~3 days, saved across restarts). They carry the effective day, so in practice each is once per day:
  - `screen:<day>:<place>` (the opener, plus every event about that place);
  - `screen-opened:<day>:<app>`;
  - `screen-back:<day>:<project>`.
- No `VERSION`/`WHATS_NEW.md` change. What's-new lines go in `docs/whats-new-4.5.md` under "PR 5".

## Decisions made here (Tudor away; for review)

1. **Messengers are left out of screen lines entirely** (Discord, WhatsApp, Signal…, i.e. `activity.MESSENGERS` by window class): talking about his chats is nosy even by app name. Browsers are allowed, by app name only.
2. **"Opened" needs the app to be in front now**, and opened within the last 10 min (`recent_opened(600)`). He opened it and is using it; a quick open-and-close says nothing.
3. **"Back to a project" needs 5 min settled on it** (the stretch's place is that project). A glance isn't coming back. `days_away` (it reads files) is looked up once per project per day, not on every tick.
4. **A stretch line is said once per stretch.** A new stretch at the same place needs the old one to end (≥ 120 s away).
5. **The screen opener needs ≥ 10 min in the place.** Its fact is today's total ("2 h 10 min in Claude Code on appy today") when that's ≥ 60 min and at least twice the stretch, and otherwise the stretch ("Claude Code on appy, for the last 40 min").
6. **`remarks_for` gets keyword-only `clock`, `hour`, `rng` and `sync`** (defaults as today), so the simulated afternoon can drive the real `say()` and kind rotation synchronously on a fake clock.

## Review Focus

1. **He flips between the terminal and Firefox every few minutes for hours.** Expected: no line per switch; at most one stretch line. → simulated afternoon (Task 3) counts switches against screen lines.
2. **He's at the workbench while the laptop still shows Claude Code on appy for 2 h.** Expected: no screen line until he's settled back at the desk. → `test_screen_events_only_settled_at_the_desk` (Task 2).
3. **A screen event comes due, then he walks to the workbench before it's said.** Expected: `still_wanted()` is False and the line is dropped, still due later. → `test_a_screen_line_isnt_wanted_away_from_the_desk` (Task 2).
4. **Activity raises (a broken /proc read, a bad day file).** Expected: no crash in the camera thread's tick; no screen line. → `test_a_broken_activity_says_nothing` (Task 2).
5. **Appy restarts at 16:00 on a day he already got the "back to fifi" line.** Expected: not said again (shared cooldown keys are on disk). → `test_cooldown_keys_are_dated_and_shared` (Task 1).

---

### Task 1: `presence/screen.py` (the rules)

**Files:** Create `presence/screen.py` and `tests/test_presence_screen.py`.

**Interfaces (produces):**
- Constants: `STRETCH_S = 5400`, `AWAY_DAYS = 3`, `OPENED_WITHIN_S = 600`, `BACK_SETTLE_S = 300`, `OPENER_MIN_S = 600`, `NOTABLE = ("Bambu Studio", "KiCad", "Dummy's app")`.
- `ScreenEvent(kind: str, place: str, fact: str, keys: tuple[str, ...])`: frozen dataclass; `kind` in `"stretch" | "opened" | "back"`.
- `ScreenWatch(activity, notable=NOTABLE, fresh: Callable[[str], bool] | None = None, use: Callable[[str], None] | None = None, today: Callable[[], date] | None = None)`:
  - `event() -> ScreenEvent | None`, in priority back > opened > stretch;
  - `told(ev: ScreenEvent) -> None`: marks its keys used, and remembers a told stretch;
  - `topic() -> presence.topics.Topic | None`: kind `"screen"`, key `screen:<day>:<place>`, only when fresh;
  - `used(topic) -> None`.
  - Without `fresh`/`use`, it uses an in-memory map.
- `notable_apps(text: str) -> tuple[str, ...]`: parses `APPY_SCREEN_APPS` (empty means `NOTABLE`).
- `build(activity, env=os.environ, fresh=None, use=None) -> ScreenWatch | None`: None when `activity` is None, or `APPY_SCREEN_REMARKS=0` or `APPY_OPENERS=0`, with a log line.

- [ ] Step 1: Tests, with a `FakeActivity` (its `place`, `since`, `project`, `cls`, `opened`, `days`, `totals` set by the test; `stretch()`, `current()`, `recent_opened()`, `days_away()`, `today()` computed from a fake clock):
  - `test_stretch_after_90_min_once_per_stretch`: 89 min → None; 90 min → stretch, fact contains "Claude Code on appy" and "1 h 30 min"; after `told`, None at 3 h; a new stretch (since reset) → due again at 90 min.
  - `test_opened_notable_app_in_front`: Bambu opened 2 min ago and current → "opened"; KiCad opened but terminal in front → None; Firefox opened → None; told → not again that day.
  - `test_back_after_three_days_settled`: fifi, days 5, 4 min in → None; 5 min → "back", fact contains "fifi" and "5 days"; days 2 → None; `days_away` called once per project per day.
  - `test_messengers_say_nothing` (stretch of 2 h in Discord → None, topic None).
  - `test_screen_topic`: 5 min → None; 40 min → text "Claude Code on appy, for the last 40 min"; a total of 2 h 10 min with a 40 min stretch → text "2 h 10 min in Claude Code on appy today"; after `used`, None; an event told about the place makes its topic stale.
  - `test_cooldown_keys_are_dated_and_shared`: with `fresh`/`use` fakes over one dict, keys are `screen-back:2026-12-12:fifi` and `screen:2026-12-12:Claude Code on fifi`; a pre-used back key → no event.
  - `test_build_switches`: activity None → None; `APPY_SCREEN_REMARKS=0` → None; `APPY_OPENERS=0` → None; `notable_apps("KiCad, FreeCAD")`.
- [ ] Step 2: Run `PY -m unittest tests.test_presence_screen`. Expected: ImportError.
- [ ] Step 3: Implement.
- [ ] Step 4: Run. Expected: OK.
- [ ] Step 5: Commit `feat(screen): the screen remark rules (4.5 PR 5)`.

### Task 2: the scheduler, prompts and `say()`

**Files:**
- Modify `presence/remarks.py`, `presence/__init__.py`, `presence/hub.py`, `presence/turns.py` and `presence/openers.py` (`KINDS` gains `"screen"`).
- Tests: `tests/test_presence_remarks.py`, `tests/test_presence_wiring.py`, `tests/test_presence_turns.py`, `tests/test_presence_openers.py` (rotation test uses `len(KINDS)`).

**Interfaces:**
- `Remarks.screen` attribute (None).
- `Remarks._event_due(now, place, settled)`: after the 4.4 events, `"screen"` when `place == "desk"` and settled and `screen.event()`. Exceptions are logged, and the result is None.
- `Remarks.screen_event() -> ScreenEvent | None`: the pending one. `_told("screen")` calls `screen.told(ev)`. `still_wanted()` for a pending screen event needs `self._place == "desk"`.
- `Hub.set_screen(screen)`.
- `turns.screen_turn(kind: str, fact: str, place: str, hour: int, also: str = "") -> str`: says one short spoken line, gives the angle per kind, says "Only what's given: don't guess what he's working on or what's in it", allows at most one question, makes no offer and no list, and ends with `NO_NAME`.
- `turns.printer_now(p: dict | None) -> str | None`: `_printer_fact`, else "the 3D printer is idle" or "off".
- `_OPENER_ANGLES["screen"]`.
- `remarks_for(..., *, clock=time.monotonic, hour=None, rng=None, sync=False)`.
- In `say()`:
  - event `screen`: `screen_turn`, with the printer for Bambu Studio;
  - opener: `"screen"` is available when `remarks.screen` has a `topic()` at the desk; picked, it's `used` and `opener_turn("screen", ...)`.
- [ ] Step 1: Tests:
  - `test_screen_event_comes_due_at_the_desk_as_an_event`;
  - `test_screen_events_only_settled_at_the_desk`;
  - `test_a_screen_line_isnt_wanted_away_from_the_desk`;
  - `test_no_screen_event_in_focus_or_backed_off`;
  - `test_a_broken_activity_says_nothing`;
  - `test_said_screen_event_is_told`;
  - wiring:
    - `test_a_due_screen_event_is_queued_as_proactive` (the text contains the fact and "don't guess");
    - `test_bambu_line_gets_the_printer`;
    - `test_screen_opener_kind_in_rotation`;
  - turns: `screen_turn` for each kind has `NO_NAME`, no "Tudor", and the fact.
- [ ] Step 2: Run. Expected: fail.
- [ ] Step 3: Implement.
- [ ] Step 4: Run, then the full suite. Expected: OK.
- [ ] Step 5: Commit `feat(screen): screen event lines and the screen opener in the remark scheduler (4.5 PR 5)`.

### Task 3: the simulated afternoon with screen events

**Files:** `tests/test_presence_openers.py` (a new class).

- [ ] Step 1: Write `ScreenAfternoonTests`. It runs 4 h through `remarks_for(..., sync=True)` with a fake clock, fake topics (moment and idea always fresh) and a scripted `FakeActivity`:
  - Claude Code on appy with a 1-min Firefox detour every 7 min (~25 switches);
  - Bambu Studio opened at 100 min;
  - fifi (5 days away) from 125 min;
  - 30 min at the workbench while the screen stays on fifi.

  Asserts, over 20 seeds:
  - he answers everything: each screen event kind is said exactly once, no line while at the workbench, at most 6 proactive lines in any hour, no opener kind twice in a row, screen lines ≪ switches;
  - he answers nothing: the back-off comes after 2 ignored lines, then nothing proactive for an hour.
- [ ] Step 2: Run. Expected: OK (the behaviour exists from Task 2; fix anything it finds).
- [ ] Step 3: Commit `test(screen): screen events in the simulated afternoon`.

### Task 4: `main.py` wiring, docs, live check

**Files:**
- Modify `main.py`, `README.md`, `CLAUDE.md`, `docs/whats-new-4.5.md` and `tests/test_screen_wiring.py`.
- Create `dev/check_screen_remarks.py`.

- [ ] Step 1: Failing wiring test: `main.main`'s source contains `screen_pkg.build(activity` and `presence.set_screen(`.
- [ ] Step 2: Wire in after `activity` is built: `presence.set_screen(screen_pkg.build(activity, fresh=seeds.is_fresh, use=seeds.use))`, only when `presence.remarks` exists.
- [ ] Step 3: Docs:
  - README: a "Screen remarks" bullet in Screen sight, with `APPY_SCREEN_REMARKS` and `APPY_SCREEN_APPS`;
  - CLAUDE.md: `presence/screen.py`;
  - what's new: "PR 5".
- [ ] Step 4: `dev/check_screen_remarks.py`: the `check_openers.py` pattern (talk-only, the real system prompt). `APPY_ENV_ROOT` points at the folder with `.env`/`prompt.txt`.
  - Cases: stretch, Bambu opened (printer idle), KiCad opened, back to fifi, screen opener (stretch), screen opener (today's total).
  - Checks: no tool call, an `[expression]` tag, no "Tudor", ≤ 35 words, ≤ 1 "?", no list, on topic (a keyword), no number that isn't in the fact, no app or project named that wasn't given.
  - Run 3×.
- [ ] Step 5: Both full suites. Commit `feat(screen): screen remarks wired in; docs and live check (4.5 PR 5)`.

## As built (notes for review)

- Built as planned. `Remarks._event_due` returns `"screen"` last, after music stopped, late and devices idle. `Remarks.screen_event()` gives the pending `ScreenEvent`. A failure reading the activity is logged once and changes nothing else.
- **The simulated afternoon caught a bug:** a detour after the stretch line cleared its "told" mark, so the line came again after every Firefox detour. A stretch now counts as over only when he's back at that place with a fresh one (`test_a_detour_after_the_stretch_line_doesnt_say_it_again`).
- **Simulated afternoon, 20 seeds, 4 h, 48 window switches:**
  - Answering everything: 5 screen lines in all (each event once, one screen opener); 5.5–6.6 proactive lines an hour on average (max 9). That's 4.4's rule: each answer starts the gap over.
  - Answering nothing: the back-off after the 2nd line, 2–3 back-offs in 4 h, ≤ 4 lines an hour, and none in the hour after a back-off, screen lines included.
- **Live wording** (`dev/check_screen_remarks.py`, Gemma on the Mac): the first run was 10/18. "Opening the slicer already? Is something finally ready to print?" asked two questions; "Welcome back to the terminal" didn't name the project; the screen opener talked about the quiet instead (4 of 6). Fixes in the prompts code builds:
  - the screen opener's fact reads "on the laptop, he's been in X for the last 40 min";
  - each angle says to name the thing;
  - "at most one question, only at the end".

  After the fixes: 18/18, then 18/18 again.

## Review fixes

A review of the PR found seven problems; each got a failing test, then the fix, then a commit.

1. **"N h straight" counted time he wasn't at the laptop** (high). `Activity.stretch()` was wall-clock time since the window came to the front: an hour out of the room or an overnight suspend counted, and so did half an hour at the workbench (the simulated afternoon said "Claude Code on fifi, 1 h 30 min straight" at ~210 min, after the bench break).
   - `activity.py`: the stretch starts over when presence has him away (`counting` False) longer than the 120 s grace, or no tick came for that long (the laptop slept). `stretch()` and the hint are honest now; today's totals are unchanged.
   - The workbench isn't "away" for Activity (he's in the room, and PR 2 counts that time), so `Remarks.tick` tells `ScreenWatch.where(place, now)`, and a stretch is capped at his time at the desk (a trip under 120 s keeps it). After a restart, a stretch counts from when the cameras first see him at the desk.
2. **Place and totals from different readings** (high). The place came from `stretch()`, the project from `current()`, in two lock acquisitions; a Konsole tab switch changed the project on a tick without moving the stretch ("3 h in Claude Code on appy today", from fifi's total), and "the terminal" stayed the stretch's name after `claude` started. `Activity.on_screen()` returns place, stretch, its start, `current` and the place's total today under one lock; `tick()` moves the stretch when the place changes (the time since the last tick counts for the old place).
3. **The stretch line ignored the shared key** (medium). It now checks `screen:<day>:<place>`. That alone left the 90-min line almost never said (the screen opener, 10 min in, had the place first: 0 of 20 simulated afternoons), so **the screen opener now has its own key, `screen-opener:<day>:<place>`, and takes a place only under an hour in** (`OPENER_MAX_S`). It still skips a place an event already had today. The stretch line comes at least half an hour after an opener about the same place, and nothing follows an event line about it. The afternoon names each screen opener's place now (it logged a plain "screen") and checks this; 20 of 20 runs have the appy stretch line.
4. **A queued screen opener could be said after he left the desk** (low-medium). `say()` tells the rules the opener's kind (`Remarks.opener_is`); `still_wanted()` holds a screen opener to the desk as it does a screen event.
5. **`printer_now` said "idle" with a print maybe on the bed** (low). Finished or failed (already told) and cancelled now say "the 3D printer isn't printing"; idle and off are mapped explicitly; another state gives None.
6. **Repeats across 05:00** (low). Each said line leaves a mark in memory: the stretch's (place, start) or the open's (when, app). Nothing is said again about a marked stretch or open when the keys' day turns. This replaces the `_stretch_told` place and its reset rule.
7. **`APPY_SCREEN_APPS`** (low). `none`, `-`, `0` or `off` means no notable apps (no "opened" lines; the rest stays on). The README says the names are the ones Appy gives apps. KiCad's editors and tools (`pcbnew`, `eeschema`, … and `org.kicad.*`) are "KiCad" in `activity.FRIENDLY`.

**After the fixes:** 2,395 Python tests and 125 Rust tests pass. In the simulated afternoon (20 seeds, answering everything) each run has the appy stretch line, Bambu opened and back to fifi once each, no fifi stretch, and any second line about a place comes ≥ 30 min after an opener. `dev/check_screen_remarks.py 2` against the Mac: 12/12.
