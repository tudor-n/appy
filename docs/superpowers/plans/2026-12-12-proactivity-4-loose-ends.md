# Appy 4.4 PR 4: loose-end questions — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans, under superpowers:test-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Appy asks, as a partner and not a secretary, about unresolved tasks, bugs, ideas and journal threads. Tudor's answer updates the desk.

**Architecture:**
- **Mac:** a background pass, `appy_memory/threads.py`, reads each desk project's open tasks, notes and journal and asks Gemma which lines are still open. It also asks which open tasks a later line suggests are done. Every answer is checked against the real lines, and the result is kept in `MEMORY_DIR/threads.json`. Two endpoints serve it: `GET /desk/threads` and `POST /desk/threads/{id}` (`asked` / `dismiss`). `desk_client` gets matching methods.
- **Laptop:** `loose_end` becomes one more opener kind in PR 3's rotation. Its topics come from `/desk/threads`, with the same cooldown as other topics. After a loose-end line is said, `LooseEnds.replied(text)` reads Tudor's answer:
  - "drop it" dismisses the thread in code;
  - "done" or "fixed" adds a hint naming the thread's source, so the model ticks the task off or writes a journal line with the existing desk tools;
  - "not yet" leaves it to its cooldown.

**Tech Stack:** Python 3 (the Mac service must stay **Python 3.9 compatible**: `from __future__ import annotations`, no `X | Y` outside annotations, no `match`), FastAPI, unittest; LM Studio/Gemma.

**Spec:** `docs/superpowers/specs/2026-12-12-proactivity-design.md`, "PR 4".

**Branch:** `feat/proactivity-4-loose-ends`. The Mac half (Tasks 1–2) is built on PR 2 and needs nothing from PR 3. The branch is rebased onto PR 3 before the laptop half (Tasks 3–4), which extends PR 3's `presence/topics.py` and the opener rotation.

## Global Constraints

- What counts (Tudor): unresolved tasks; feature ideas, bugs and "need to look into" items in notes; journal lines left unresolved.
- Every line the model returns must match a real line in that project's notes or journal after whitespace and case normalization, and every task id must exist. Anything else is dropped (no made-up threads).
- Thread id = `sha1(slug + "\n" + source + "\n" + normalized line)[:10]`, which is stable across passes. `asked_at` and `dismissed` carry over by id.
- **When the pass runs:** when the desk's git HEAD changed since the last pass, or 3 hours have passed. Only when the service has been idle ≥ `CONSOLIDATOR_IDLE_SECONDS` (it yields to live chat, as the consolidator does), and never two passes at once. It runs only when `BASE_URL` is set; `APPY_THREADS=0` turns it off.
- `threads.json` lives in `MEMORY_DIR`, **not** in the desk's git repo. Ruling against the spec's "in the desk repo": the desk's Undo works by commit, and a background writer committing there would put commits in the Undo history that Tudor never made.
- Each thread is asked about at most once every 3 days. The shared `GreetingSeeds` used-map handles this, keyed `thread:{id}`.
- Prompts say "Don't call him by name." and tell Appy to ask one natural question that could close the item, never to read a list.
- Laptop off switch: part of `APPY_OPENERS`.

## Review Focus

1. **Gemma returns a line that is almost but not exactly a desk line, or invents one.** Expected: dropped, never asked about. → Task 1 test.
2. **The Mac is down or the endpoint errors.** Expected: no loose-end kind in the rotation, and no crash. → Task 3 test.
3. **Tudor answers something unrelated after a loose-end question.** Expected: no desk change; the reply is a normal conversation. → Task 3 test.
4. **A thread whose line was edited or deleted on the desk.** Expected: it disappears at the next pass; no stale question. → Task 1 test.
5. **"Drop it" for a task.** Expected: the thread is dismissed in code, and the hint lets the model remove the task. → Task 3 test.

---

### Task 1: the thread pass (`appy_memory/threads.py`)

**Files:** Create `appy_memory/threads.py` and `tests/test_threads.py`.

**Interfaces:**
- `PROMPT`: the system prompt. The answer is plain lines, one per thread:
  - `OPEN | <line copied exactly>`
  - `DONE? | <task id> | <the later line that suggests it's done>`

  It says what counts as open (a bug or problem, an idea not built yet, "need to look into", a planned test or fix, with nothing later in the journal saying it was resolved). It also says what doesn't count: wins, plain facts, specs, things later entries resolve.
- `project_input(slug, tasks_text, notes_text, journal_text) -> str`: the user message, laid out as:

  ```
  Project: <slug>
  Open tasks:
  - <id>: <text>
  Notes:
  - <date> · <text>
  Journal:
  ## <date>
  - <entry>
  ```

  Journal days are oldest first, so "later" reads down the page.
- `parse_answer(answer: str, lines: dict[str, tuple[str, str]], task_ids: dict[str, str]) -> list[dict]`. `lines` maps a normalized line to `(source, date)`, where source is `"note"` or `"journal"`; `task_ids` maps an id to its text. It returns thread dicts `{id, project, source, line, date, status, evidence}`. Open tasks are always threads (status `open`, source `task:<id>`). `DONE?` turns one into `maybe_done` with its evidence, but only if the evidence line is a real line.
- `class Threads(desk: Desk, llm: Optional[LLM], path: Path, idle_seconds: float, last_activity: Callable[[], float], clock=time.time, every_s=3*3600)`:
  - `run_once() -> bool`: does a pass if it's due and idle. Per project it calls `llm.chat`, the same way the consolidator does (temperature 0.2, `max_tokens` 800, no schema), then merges with the saved state and writes atomically. A failure on one project keeps that project's old threads.
  - `threads() -> list[dict]`: everything not dismissed.
  - `mark(id: str, action: str) -> dict`: `asked` sets `asked_at`; `dismiss` sets `dismissed=True`; an unknown id gives `VaultError(404)`.
  - `start()` / `stop()`: a thread that wakes every 600 s and calls `run_once`.
- [ ] Step 1: Tests with a fake LLM and a tmp `Desk`, seeded with the real Fifi and Dummy lines from the spec:
  - `test_parse_keeps_only_real_lines`
  - `test_open_tasks_are_always_threads`
  - `test_done_needs_a_real_evidence_line`
  - `test_ids_stable_and_state_carries_over` (`asked_at` and `dismissed` survive a pass)
  - `test_edited_line_drops_its_thread`
  - `test_runs_on_desk_change_or_after_3h_only_when_idle`
  - `test_one_project_failing_keeps_its_old_threads`
  - `test_mark_asked_and_dismiss`; `test_mark_unknown_404`
  - `test_dismissed_not_listed`
- [ ] Step 2: Run; expect ImportError.
- [ ] Step 3: Implement.
- [ ] Step 4: Run; expect OK.
- [ ] Step 5: Commit `feat(threads): the loose-end pass on the Mac (4.4 PR 4)`.

### Task 2: endpoints, the client and a live check

**Files:**
- Modify `appy_memory/server.py`, `desk_client.py` and `README.md`.
- Create `dev/check_threads.py`.
- Tests: `tests/test_memory_server.py` and `tests/test_desk_client.py`.

- Server:
  - `create_app(..., threads: Optional[Threads] = None)`;
  - `GET /desk/threads` → `{"threads": [...]}` (`[]` without a pass);
  - `POST /desk/threads/{id}` with body `{action}` → `mark`;
  - `main()` builds `Threads` beside the consolidator when `BASE_URL` is set and `APPY_THREADS` isn't `0`, then starts it.
- Client: `DeskClient.threads() -> Optional[list]` and `DeskClient.thread(id, action) -> Optional[dict]`, following the existing `_data` pattern.
- `dev/check_threads.py`: runs the pass prompt against the real model on a copy of the live desk, read-only (from `ssh macmini` or a local fixture copy), and prints the threads.
  - Expected for the 12 Dec desk:
    - Fifi "drive a bit to the side; need to look into a software fix" → open;
    - "Fifi fell off the table… diagnostic planned" → open;
    - Dummy task t-9c5e "Look into Dummy's hearing and glare issues" → maybe_done, with the "Glare issues are mostly resolved" evidence.
  - Pass mark: no invented lines, and at least 2 of those 3.
- [ ] Step 1: Failing endpoint and client tests.
- [ ] Step 2: Run them; they fail.
- [ ] Step 3: Implement.
- [ ] Step 4: Full suite.
- [ ] Step 5: Live check, then paste its output into the commit.
- [ ] Step 6: Commit `feat(threads): /desk/threads endpoints and client (4.4 PR 4)`.

### Task 3 (after the rebase onto PR 3): loose ends on the laptop

**Files:**
- Modify `presence/topics.py`, `presence/turns.py`, `presence/__init__.py` and `presence/openers.py` (`KINDS`).
- Create `loose_ends.py`.
- Tests: `tests/test_loose_ends.py` and `tests/test_presence_topics.py`.

**Interfaces:**
- `loose_end_topics(client, today) -> list[Topic]`: from `client.threads()`. Key `thread:{id}`, kind `loose_end`. The text carries the project, where it came from (task, note, journal), the date as `{ago}`, the line, and the evidence when it's `maybe_done`.
- `KINDS` gains `"loose_end"`. At the workbench, `OpenerTopics.pick("loose_end", prefer_project="dummy")` prefers Dummy's threads when there are any.
- `opener_turn("loose_end", ...)` angle: "ask about it in one short, natural question that could close it ('did you ever sort out…, or is it still on the list?'). You're his partner checking in, not a secretary reading a list. If it may be done already, ask whether it sorted itself out."
- `class LooseEnds(client)`:
  - `said(topic)`: remembers the thread (id, source, project, line, task id) and calls `client.thread(id, "asked")`.
  - `replied(text) -> str`: the hint for his turn. It only applies to the first turn of his within `REPLY_S` (180 s) of the question, and only if the reply reads as an answer:
    - `_DROP`: `drop it|forget (about )?it|doesn't matter|not worth it|scrap it|remove it`. Calls `client.thread(id, "dismiss")`. Hint: for a task, "[He wants that loose end dropped: task {id} '{text}' in {project}. Remove it with the desk tool.]"; otherwise "[He dropped it: don't bring it up again.]".
    - `_DONE`: `\b(done|fixed|sorted|solved|works( now)?|finished|handled|took care)\b` and no `not`. Hint: for a task, "[His answer is about the loose end you just asked: task {id} '{text}' in {project}. If he says it's done, tick it off with the desk tool.]"; otherwise "[...: '{line}' from his {project} {source}. If he says it's sorted, add a short journal line saying so with desk_add.]".
    - `_NOT_YET`: `not yet|still|no(t)? |haven't|working on it`. No hint.
    - Anything else: no hint, and the thread is forgotten.
- [ ] Step 1: Tests:
  - topics from a fake client (the Mac being down gives `[]`, no crash);
  - workbench prefers Dummy;
  - `LooseEnds`: the drop, done and not-yet cases, an unrelated reply, a reply too late;
  - the prompt has no "Tudor".
- [ ] Step 2: Run them; they fail.
- [ ] Step 3: Implement.
- [ ] Step 4: Full suite.
- [ ] Step 5: Commit `feat(openers): loose-end questions that close items (4.4 PR 4)`.

### Task 4: wiring, version and live check

- `main.py`:
  - `loose = LooseEnds(desk_client)` when openers are on;
  - the topics sources get `"loose_end": lambda: loose_end_topics(desk_client, date.today())`;
  - `presence` gets `loose` (so `say()` calls `loose.said(topic)` once the line is said; use the remark result path, or store it as pending and confirm it on a said result);
  - his turn: `hint=address.join(..., loose.replied(user_input))`.
- `VERSION` → `jv4.4.3` + `WHATS_NEW`: "you now ask about loose ends in his projects (unfixed bugs, ideas, open tasks), and his answer updates the desk".
- README paragraph.
- `dev/check_openers.py` gets 2 loose-end cases: Fifi drifting, and the Dummy glare `maybe_done`. Checks: one question, names the thing, no "Tudor", no list. A follow-up case: "yeah, fixed it last week" after the Dummy one must call the desk tool.
- Full suite, live check, then commit `feat: loose-end questions wired in, jv4.4.3 (4.4 PR 4)`.
