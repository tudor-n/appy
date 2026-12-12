# Appy 4.4 PR 2: spoken timed reminders — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A reminder with a time ("remind me at 3pm") is said out loud when it comes due, in banter and focus mode, while Tudor is in the room.

**Architecture:** `alarms.py` is taken from the unmerged 4 Dec `feat/alarms` draft (`git show feat/alarms:alarms.py`). It polls the desk agenda every 30 s. Any open item whose `remind` time has come is queued as a self-started `alarm` turn, and what fired is remembered per remind time in `~/.local/share/appy/alarms.json`. Changes from the draft: it speaks in focus mode too, and it covers tasks that have a `remind` as well as reminders. `main.py` never drops an `alarm` turn as stale; it waits behind his turn.

**Tech Stack:** Python 3, unittest; LM Studio/Gemma for the live check.

**Spec:** `docs/superpowers/specs/2026-12-12-proactivity-design.md` ("PR 2").

**Branch:** `feat/proactivity-2-alarms`, stacked on `feat/proactivity` (PR 1). `PY` = `~/dev/appy/.venv/bin/python`, run from `~/dev/appy-44`.

## Global Constraints

- Spoken in **banter and focus** mode (Tudor, 12 Dec): in focus, one short line.
- Only while he's in the room (`presence.is_present()`; with the cameras off he's present). Due ones wait while he's out, and are said together when he's back.
- Never dropped as stale: an `alarm` waits behind his turn.
- Each fires once per remind time; a pushed reminder (new `remind`) fires again; ticking off stays Tudor's job (no tool calls in the alarm turn's instructions).
- Date-only reminders are due from 09:00.
- `APPY_ALARMS=0` turns it off.
- The release bumps `VERSION` to `jv4.4.1` with a `WHATS_NEW.md` section (PR 1's test enforces it).
- Greeting-style lines: no "Tudor" by name (Tudor, 12 Dec); the alarm prompt says "Don't call him by name."

## Review Focus

1. **The agenda can't be reached** (Mac down, `agenda()` returns None or raises). Expected: nothing queued, nothing marked, and the next poll retries. → test in Task 1.
2. **A reminder comes due while he's out of the room.** Expected: not marked; said once he's back. → test in Task 1.
3. **A reminder is pushed to a new time after firing.** Expected: it fires again at the new time. → test in Task 1.
4. **Several come due at once.** Expected: one turn naming them all, oldest first. → test in Task 1.
5. **`alarms.json` missing or broken.** Expected: treated as empty, no crash. → test in Task 1.

---

### Task 1: `alarms.py`

**Files:** Create `alarms.py` (from the draft) and `tests/test_alarms.py`.

**Interfaces:**
- `alarm_turn(due: list[tuple[str, str | None, str]], now: datetime, mode: str) -> str`: as in the draft, plus "Don't call him by name.". With `mode == "focus"`: "One short line." replaces the two-line allowance.
- `class Alarms(agenda, is_present, mode, queue, store=STORE, clock=datetime.now)`, with `check()`, `start()` and `stop()` as in the draft. `check()` fires for **any** item with a `remind` (not only `kind == "reminder"`), in banter or focus.

- [ ] Step 1: Write `tests/test_alarms.py`, with a fake agenda, clock, presence and mode and a tmp store. Tests:
  - `test_due_reminder_is_queued_once`
  - `test_not_yet_due_is_not`
  - `test_date_only_is_due_from_nine`
  - `test_focus_mode_still_says_it` (and the text says "One short line")
  - `test_out_of_the_room_waits_then_says_it`
  - `test_pushed_reminder_fires_again`
  - `test_several_due_are_one_turn_oldest_first`
  - `test_a_task_with_a_remind_time_counts`
  - `test_agenda_unreachable_queues_nothing` (None, a raise, `{"error": ...}`)
  - `test_broken_store_is_empty`
  - `test_ticked_off_items_are_forgotten`
  - `test_turn_says_not_by_name_and_no_tools`
- [ ] Step 2: Run `PY -m unittest tests.test_alarms`. Expected: ImportError.
- [ ] Step 3: Implement.
- [ ] Step 4: Run it again. Expected: OK.
- [ ] Step 5: Commit `feat(alarms): say due reminders, in focus too (4.4 PR 2)`.

### Task 2: wiring, version and live check

**Files:** Modify `main.py`, `README.md`, `VERSION`, `WHATS_NEW.md`. Create `dev/check_alarms.py`. Test `tests/test_startup.py` (wiring).

- `main.py`:
  - Build `Alarms(agenda=desk_client.agenda, is_present=presence.is_present, mode=tools.current_mode, queue=lambda t: queue_self_started("alarm", t))` when there's a desk client and `APPY_ALARMS` isn't `0`.
  - Start it after the startup greeting is queued, and stop it in `finally`.
  - The stale check skips `source == "alarm"`.
- `VERSION` → `jv4.4.1`. Its `WHATS_NEW.md` section: reminders with a time are now said out loud when they come due, in focus mode too.
- [ ] Step 1: Failing test in `tests/test_startup.py`: `main.self_started_is_stale` keeps an alarm (a new `source` first parameter). The test asserts `self_started_is_stale("alarm", 0, 10, 100) is False` and `self_started_is_stale("remark", 0, 10, 100) is True`.
- [ ] Step 2: Run. Expected: TypeError.
- [ ] Step 3: Implement the wiring, the version bump and the README paragraph.
- [ ] Step 4: Full suite. Expected: OK (the known preheat flake aside).
- [ ] Step 5: `dev/check_alarms.py`, live, modelled on `dev/check_startup.py`. Cases: one due now (banter); one due now (focus); two due; one from yesterday. Checks:
  - names each reminder;
  - no tool call;
  - no "Tudor";
  - focus is at most 15 words, banter at most 30;
  - "missed" or "late" appears only for yesterday's.

  Run 3×; expected ≥ 11/12.
- [ ] Step 6: Commit `feat: spoken timed reminders wired in, jv4.4.1 (4.4 PR 2)`.
