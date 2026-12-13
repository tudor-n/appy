# Appy 4.4 PR 3: conversation openers — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task, under superpowers:test-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** In quiet moments Appy starts conversations on his own, about the room, things that just changed, moments and follow-ups from project journals, ideas on project notes, and memory. Openers come at random, growing gaps, and he backs off with one dry line when ignored twice.

**Architecture:** Openers are new kinds of line in the existing remark scheduler, `presence/remarks.Remarks` (approach A, picked by Tudor). It already owns pending lines, the busy and quiet state, offers, and the "said or dropped" report from `main.py`. Three new kinds are added to what `Remarks._check` can return: `event`, `opener` and `backoff`. The `say()` closure in `presence/__init__.remarks_for` builds their text and queues them as the existing (unused) self-started source `"proactive"`. Topics are gathered in the background by `presence/topics.py`, the greeting-seeds pattern, and share the greeting seeds' cooldown. Prompts live in `presence/turns.py`, beside `remark_turn`.

**Tech Stack:** Python 3, unittest; LM Studio/Gemma for the live check.

**Spec:** `docs/superpowers/specs/2026-12-12-proactivity-design.md`, section "PR 3", plus "Constraints" and "Anti-goals". Read both before starting.

**Branch / tree:** `~/dev/appy-44`, branch `feat/proactivity-3-openers` (stacked on PR 2). Run with `PY` = `~/dev/appy/.venv/bin/python` from `~/dev/appy-44`. The suite is `PY -m unittest discover -s tests -t .`. `tests.test_agent...test_preheat_racing_a_turn_keeps_the_turns_ratio` is a known flake that also fails on `main`; if it fails, rerun it alone.

## Global Constraints

- Banter mode only. Only while the cameras run: `Remarks` exists only then, so no cameras means no openers. `APPY_OPENERS=0` turns PR 3 off: `Remarks` is built with `openers=None`.
- **Event lines** can come mid-conversation, after the existing `quiet_s` pause (LIVELY: 30 s). Events: the music stopped and stayed off for 10 minutes; "late", the first quiet moment after 21:00 and the first after 00:00, once each per night.
- **Openers** come after a **random** quiet stretch. The first wait is drawn uniformly from 240–900 s. After each opener, the next wait is the previous one × uniform(1.5, 2.5). Anything Tudor says resets it to a fresh 240–900 s draw.
- **What breaks the quiet:** any speech the ear hears, *except while music is playing*. Then only Tudor's own turns count, because lyrics wake the ear. Appy's self-started lines don't reset the stretch.
- **Backing off:** an opener or event line Tudor doesn't answer within `REPLY_S` (180 s) counts as ignored, and any turn of his within that window counts as an answer. After 2 ignored in a row, the next due line is the `backoff` line, e.g. "Alright, you're in no mood for conversation." in Appy's own words, with no question. After it, no openers and no event lines for 3600 s, or until Tudor speaks first, whichever comes first. Only the new lines count; existing remarks, back lines, breaks, hellos and printer news are untouched and never silenced.
- **Opener kinds:** `room`, `moment`, `follow_up`, `idea`, `memory`. They rotate the way `presence.turns.Angles` does: every kind that has material gets a turn before any repeats, and never the same kind twice in a row. A kind with no material is skipped. If nothing at all is available, there's no opener; the clock treats that as said, so it doesn't re-fire every tick.
- **Topics:** one real thing per line, picked by code. Cooldown about 3 days, **shared with greeting seeds**: the same key format, through one `GreetingSeeds` instance's used-map.
- Every new prompt says "Don't call him by name." (Tudor, 12 Dec: "less name calling, more sir/boss"). Proactive turns get a title hint like other turns (`titles.pick(mode)`, not `greeting=True`).
- **Offers** (room and music-stopped lines) use the existing machinery: one yes/no question for everything offered, and a bare yes does all of it (`Offers.said` / `replied` / `yes_note`).
- **USB knowledge:** the words for the power/USB offer include what's plugged in, read from the strip's `usb` outlet `location`. If that `location` has a `:` after "(one switch)", the part after the `:` is the list of things, e.g. `"all USB ports (one switch): Dummy's tablet charger and the magnifying glass light"`. Without it, the words are unchanged.
- The release bumps `VERSION` to `jv4.4.2` and adds a `WHATS_NEW.md` section (PR 1's test enforces it).

## Review Focus

1. **Music plays for an hour with nobody talking.** Lyrics trigger `on_speech_start` constantly. Expected: openers still come, on the random gap, because lyrics don't reset the opener clock while music plays. → test in Task 1.
2. **Tudor answers an opener, then goes quiet for 3 hours.** Expected: not counted as ignored, and gaps grow (no line every few minutes). → simulated-afternoon test in Task 3.
3. **An opener comes due while a remark, back line, break or printer line is pending.** Expected: nothing doubles up; the opener waits. → test in Task 3.
4. **Focus mode while an opener is due.** Expected: nothing said, nothing consumed; the opener still comes later in banter. → test in Task 3.
5. **The topic gatherer fails** (Mac down, malformed journal). Expected: no crash, and fewer kinds rotate. → test in Task 2.

---

### Task 1: the opener clock (`presence/openers.py`)

**Files:** Create `presence/openers.py` and `tests/test_presence_openers.py`.

**Interfaces (produces):**
- `class OpenerClock(clock: Callable[[], float] = time.monotonic, rng: random.Random | None = None, first=(240.0, 900.0), grow=(1.5, 2.5), reply_s=180.0, backoff_s=3600.0, ignored_max=2)`
  - `heard(music: bool) -> None`: speech heard by the ear. When `music` is False it resets the quiet, with a fresh first-range gap.
  - `his_turn() -> None`: one of Tudor's turns. Resets the quiet with a fresh gap, counts as the answer to an awaited line (ignored count back to 0), and lifts a back-off.
  - `opener_due() -> bool`: not backed off, and `now - quiet_from >= gap`.
  - `event_ok() -> bool`: not backed off.
  - `backoff_due() -> bool`: `ignored >= ignored_max` and not already backed off.
  - `said(kind: str) -> None`, with kind one of `"opener"`, `"event"`, `"backoff"`:
    - `opener`: `quiet_from = now`, `gap *= uniform(*grow)`, then await a reply.
    - `event`: await a reply (the gap is unchanged).
    - `backoff`: `backed_off_until = now + backoff_s`, `ignored = 0`, nothing awaited.
  - `skip_opener() -> None`: no topic was available; acts like a said opener without awaiting a reply.
  - Ignored is evaluated lazily on each query: an awaited line older than `reply_s` with no `his_turn` makes `ignored += 1` and stops awaiting.
- `class Kinds(rng=None)`: `pick(available: list[str]) -> str | None`, rotating like `presence.turns.Angles` (a full round before any repeats, never the same kind twice in a row, None if `available` is empty).
- `KINDS = ("room", "moment", "follow_up", "idea", "memory")`.

- [ ] Step 1: Tests (fake clock, seeded rng):
  - `test_first_gap_is_within_4_to_15_min`
  - `test_gap_grows_after_each_opener`
  - `test_his_turn_resets_to_a_fresh_first_gap`
  - `test_speech_resets_without_music_not_with_it`
  - `test_two_ignored_make_backoff_due`
  - `test_an_answer_resets_the_ignored_count`
  - `test_backoff_silences_openers_and_events_for_an_hour`
  - `test_speaking_first_lifts_the_backoff`
  - `test_skip_opener_waits_the_grown_gap_without_awaiting`
  - `test_kinds_rotate_without_repeats`
  - `test_kinds_skip_missing_material`
- [ ] Step 2: Run. Expected: ImportError.
- [ ] Step 3: Implement.
- [ ] Step 4: Run. Expected: OK.
- [ ] Step 5: Commit `feat(openers): the opener clock and kind rotation (4.4 PR 3)`.

### Task 2: topics and prompts

**Files:**
- Create `presence/topics.py`.
- Modify `greeting_seeds.py`: two small public methods.
- Modify `presence/turns.py`: prompts, plus a refactor that pulls `remark_turn`'s facts into a helper.
- Tests: `tests/test_presence_topics.py`, `tests/test_presence_turns.py`.

**Interfaces:**
- `GreetingSeeds.is_fresh(key: str) -> bool` and `GreetingSeeds.use(key: str) -> None`: the same `_hash(key)` / `COOLDOWN_S` / `_save` used-map that `pick` uses, shared by openers.
- In `presence/topics.py`:
  - `Topic(key: str, kind: str, text: str, day: date | None = None)`, frozen. `text` may contain `{ago}`, rendered like `greeting_seeds.Seed`.
  - Sources, each `(desk, today) -> list[Topic]`. `desk` is a `DeskView`; parts are read with `json.loads(desk.client.read(slug, part))["text"]`, as `greeting_seeds.journal_seeds` does.
    - `moment_topics`: journal entries ≤ 30 days old that read as a win or an event. Win: `greeting_seeds._WIN`. Event: `\b(fell|broke|crash\w*|first|record|finally)\b`. Not `_TODO` lines, not `spec:` lines. Key `journal:{slug}:{entry.lower()}`, the same key format as greeting seeds, so the cooldown is shared.
    - `follow_up_topics`: journal (≤ 30 days) and note lines that describe a change or fix. `_CHANGE = \b(glue[d]?|hot glue|replac\w+|swap\w*|switch\w*|reprint\w*|solder\w*|fix\w*|redesign\w*|rewir\w*|upgrad\w*|install\w*|added|mounted|spacers?)\b`. Journal keys as in `moment_topics`; note key `note:{slug}:{line.lower()}`.
    - `idea_topics`: note lines and spec lines (`- ` bullets of the `notes` and `spec` parts) that don't match `_CHANGE`. Key `idea:{slug}:{line.lower()}`.
    - `memory_topics(context)`: `greeting_seeds.memory_seeds(context)` mapped to `Topic(seed.key, "memory", seed.text)`.
  - `class OpenerTopics(seeds: GreetingSeeds | None, sources: dict[str, Callable[[], list[Topic]]], today=date.today)`:
    - `refresh()`: each source is wrapped in try/except, and a failing source adds nothing.
    - `start(every_s=1200)`: background thread.
    - `kinds() -> list[str]`: the kinds that have a fresh topic.
    - `pick(kind) -> Topic | None`: random among the fresh ones of that kind, and calls `seeds.use(key)`.
    - `render(topic) -> str`.
- In `presence/turns.py`:
  - `_room_facts(place: str, state: dict) -> list[str]`: extracted from `remark_turn` with no change in behaviour; `remark_turn` uses it.
  - `opener_turn(kind: str, topic: str, place: str, hour: int) -> str`. Per-kind angles:
    - `moment`: "bring it back up as a shared memory, in your own words (a 'remember when…')".
    - `follow_up`: "ask how it's holding up or how it turned out".
    - `idea`: "share an idea or opinion of your own about it, then ask what he thinks".
    - `memory`: "bring it up casually, to get a chat going".

    Text: `"[presence] It's been quiet for a while; he's {where}, and it's {part_of_day}. Start a conversation in one short, spoken line: {angle}. The thing: {topic}. At most one question. Don't read it out like a note. Don't call him by name."`
  - `room_turn(place: str, hour: int, state: dict, offer: bool, skip=frozenset()) -> str`: "It's been quiet for a while; he's {where}, and it's {part}." plus "Right now: {facts}." plus "Say one short, spoken line reacting to what's on right now, in your own words." plus the same offering sentences as `remark_turn` (refactor them into `_offering(place, state, offer, skip, extra="")`), plus "Don't call him by name."
  - `event_turn(event: str, place: str, hour: int, offer_music: bool) -> str`:
    - `"music_stopped"`: "The music stopped a while ago and it's been quiet since; he's {where}…". With `offer_music`: "You can offer music, as one yes/no question; no other question."
    - `"late"`: "It's {HH:00}-ish and getting late; he's still {where}. One short, dry line about the hour, in your own words. No offer." It's given the real clock time as `HH:MM` via a `clock` param; the signature is `event_turn(event, place, hour, offer_music, clock_text="")`.

    Both end with "Don't call him by name."
  - `backoff_turn() -> str`: "[presence] He didn't answer your last two lines. Say one short, dry line that you'll leave him to it (e.g. that he's in no mood for conversation), in your own words. No question, no offer. Don't call him by name."
  - USB: `set_usb_things(text: str | None)`, a module-level setter. With things set:
    - the workbench `power` offer words become `"powering up Dummy and the USB ports ({things})"`;
    - the desk gets a `("usb", "turning on the USB ports ({things})")` offer, with `"usb"` added to `READS["desk"]`;
    - `_SAID["power"]` and `_SAID["usb"]` also match `\btablet\b|\bmagnif\w*`.

    `yes_note` must read the current words (make `OFFERS` words computed through a function, or rebuild on set).
  - `usb_things(location: str) -> str | None`: parses the strip location as in Global Constraints.
- [ ] Step 1: Tests:
  - topics, from a fake desk, using the real Fifi and Dummy journal lines in the spec as fixtures:
    - "Completed her first test" → moment
    - "Voltage drop issue was caused by a cold joint" → follow_up
    - "Control panel interface built for an old Samsung tablet" → idea
    - a failing source → no crash
    - a used key is not fresh for the greeting either, and the other way round
  - turns:
    - every new prompt contains "Don't call him by name." and no "Tudor".
    - `remark_turn` output is unchanged for a fixed angle (golden test against the pre-refactor text).
    - `usb_things` parses with and without the `:`.
    - the power offer words include the things.
    - a bare yes's `yes_note` names them.
- [ ] Step 2: Run. Expected: fail.
- [ ] Step 3: Implement.
- [ ] Step 4: Run, then the full suite. Expected: OK.
- [ ] Step 5: Commit `feat(openers): opener topics and prompts; USB things in offers (4.4 PR 3)`.

### Task 3: the scheduler (`Remarks`) and `presence/__init__`

**Files:**
- Modify `presence/remarks.py`, `presence/__init__.py` and `presence/hub.py`.
- Tests: `tests/test_presence_remarks.py` (new test class) and `tests/test_presence_openers.py` (simulated afternoon).

**Interfaces:**
- `Remarks.__init__(..., openers: OpenerClock | None = None, hour: Callable[[], int] = lambda: datetime.now().hour)`.
- `Remarks.music(playing: bool)`: tracks `music_stopped_at`; a stop counts once per stop.
- `Remarks.heard_speech(music: bool)` and `Remarks.his_turn()`: forwarded to the clock. `Remarks.replied(text)` already runs for every turn of his; call `openers.his_turn()` from it.
- `_check` order:
  1. break
  2. back
  3. remark
  4. event, if `openers` is set and `openers.event_ok()`:
     - `("event", place, 0, "music_stopped")` when the music has been off ≥ 600 s since a stop;
     - `("event", place, 0, "late")` the first time after 21:00, and after 00:00, per night.
  5. backoff: `("backoff", place, 0)` if `backoff_due()`.
  6. opener: `("opener", place, 0)` if `opener_due()` and he has settled at a spot in `SPOTS`.

  All of these still sit behind the existing `pending` / busy / `quiet_s` gates. In focus, these kinds are **not** marked: they simply aren't returned. Only the existing kinds are marked in focus as today.
- `still_wanted()`: for `event`, `opener` and `backoff`, any place counts, the same way `break` does.
- `result(said, line)`: for the new kinds, `openers.said(kind)` (an opener whose topic was missing calls `skip_opener` via `say`), and the offers get `offers.said(self._offering, line)` for `room` openers and `music_stopped` events.
- `presence/__init__.remarks_for(..., topics_box: dict | None = None, openers_on: bool = True)`. Its `say()` handles:
  - `opener`: `kind = kinds.pick(available)`, where `available` = `["room"]` (when the place has facts or offers) + `topics.kinds()`.
    - `room`: `room_turn` with `offers.plan()` and `remarks.offering(...)`.
    - any other kind: `topic = topics.pick(kind)`, then `opener_turn`.
    - No kind at all: `remarks.result(False)` and `clock.skip_opener()`; nothing is queued.
  - `event`: `event_turn`. For `music_stopped`, `offer_music` follows `offers.plan()` and `"music"` isn't in skip; `remarks.offering(["music"])`.
  - `backoff`: `backoff_turn()`.

  All three are queued as `queue("proactive", text)`.
- `Hub.heard_speech(music: bool)`, `Hub.music(playing: bool)` and `Hub.set_topics(topics)` forward to `remarks` (no-ops without it).
- [ ] Step 1: Tests (fake clock, mode, `on_due` collector):
  - `test_opener_comes_after_the_quiet_gap`
  - `test_no_opener_in_focus_and_nothing_consumed`
  - `test_opener_waits_behind_a_pending_remark`
  - `test_music_stopped_event_after_10_min`
  - `test_late_event_once_after_21_and_once_after_midnight`
  - `test_backoff_after_two_ignored_then_quiet_for_an_hour`
  - `test_existing_lines_ignore_the_backoff` (a remark is still due during the back-off)
  - `test_lyrics_do_not_stop_openers` (`heard_speech(True)` every 10 s for an hour, and openers still come)
  - `test_simulated_afternoon`: 4 h with no speech, every due line reported said, Tudor answers the first 2 lines. Asserts: at most 8 openers, no two openers within 240 s, and a back-off happens after 2 ignored lines.
- [ ] Step 2: Run. Expected: fail.
- [ ] Step 3: Implement.
- [ ] Step 4: Run, then the full suite. Expected: OK.
- [ ] Step 5: Commit `feat(openers): openers, events and back-off in the remark scheduler (4.4 PR 3)`.

### Task 4: `main.py` wiring, version, README and live check

**Files:**
- Modify `main.py`, `VERSION`, `WHATS_NEW.md` and `README.md`.
- Create `dev/check_openers.py`.
- Test: `tests/test_startup.py` (wiring, by source, as existing wiring tests do).

Wiring:
1. `TALK_ONLY` gains `"proactive"`. Log `"proactive"` turns as source `"presence"` (the memory side leaves those out).
2. The self-started stale / `remark_wanted` / result handling treats `"proactive"` exactly like `"remark"`: `presence.remark_result(said, agent.last_reply() if said else "")`.
3. `on_speech_start`: `presence.heard_speech(music_playing())`. `music_playing()` reads a `music_now = {"playing": False}` dict that `on_player_tick` updates (`own_playing or riff_playing`). `on_player_tick` also calls `presence.music(playing)`.
4. Topics, after `desk_view` and memory exist:
   - `topics = OpenerTopics(seeds, {"moment": ..., "follow_up": ..., "idea": ..., "memory": ...})`, then `topics.start()` and `presence.set_topics(topics)`;
   - skipped when `APPY_OPENERS=0`.
5. USB: after `power_strip` exists, `presence.turns.set_usb_things(usb_things(location of the outlet named "usb"))`.
6. `VERSION` becomes `jv4.4.2`. `WHATS_NEW` section: he starts conversations on his own in quiet moments (journal moments, follow-ups, ideas, the room); after being ignored twice he leaves Tudor alone for a while.
7. README: an "Openers" paragraph under Presence, with `APPY_OPENERS`.

- [ ] Step 1: Failing wiring tests:
  - `"proactive" in main.TALK_ONLY`;
  - `inspect.getsource(main.main)` contains `presence.heard_speech(` and `presence.set_topics(`.
- [ ] Step 2: Run. Expected: fail.
- [ ] Step 3: Implement.
- [ ] Step 4: Full suite. Expected: OK.
- [ ] Step 5: `dev/check_openers.py`, live, modelled on `dev/check_alarms.py` (`tool_choice="none"`, as talk-only).
  - Cases:
    - moment: "Fifi … edge run … didn't fall like the first time";
    - follow_up: "hot glue holding the modules";
    - idea: "old Samsung tablet for Dummy's control panel";
    - memory: one core fact;
    - room: the workbench, all off, with USB things;
    - `music_stopped`;
    - `late` at 23:40;
    - backoff.
  - Checks:
    - no tool call, and an `[expression]` tag;
    - no "Tudor";
    - at most 35 words;
    - at most one "?";
    - mentions the topic keyword;
    - the backoff line has no "?";
    - the late line has no offer.

  Run 3×; expected ≥ 22/24. Paste the replies into the commit body.
- [ ] Step 6: Commit `feat: conversation openers wired in, jv4.4.2 (4.4 PR 3)`.
