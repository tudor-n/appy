# Stale status Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Appy stops treating finished things as upcoming, and a comparison shows how he does with and without the changes.

**Architecture:** A comparison harness first, run on today's code. Then three stacked PRs: current state reaches him (desk read, prompt, memory), he knows himself (`self_block.py`), openers skip what's settled (a third question in the Mac's idle pass, with releases as evidence). Then the harness runs on all four versions and writes a report.

**Tech Stack:** Python (3.9 for `appy_memory/`), unittest, FastAPI TestClient, LM Studio through the OpenAI client.

**Spec:** `docs/superpowers/specs/2026-12-23-stale-status-design.md`

## Global Constraints

- The repo is PUBLIC: no quotes from Tudor's logs, no IPs, host names or personal paths in code, tests, docs or PRs. Test data is invented.
- The dataset, clones, replies and report stay outside the repo; scripts take their folders as arguments and print only counts and row ids.
- `appy_memory/` runs on Python 3.9: no `X | Y` at runtime.
- The system prompt is built once per run (KV cache): nothing added to it may change mid-run.
- Tests never reach the Mac, a camera, the desktop or the real `~/.local/share/appy`.
- Ask Tudor before stamping any version; don't touch `VERSION` or add a WHATS_NEW section without his answer.
- Don't deploy to the Mac, open PRs or merge without his go.
- Values: news at most 2 entries per project, 14 days, 160 characters; answer window 180 s; rest 30 days; 5 runs per row.
- Tests: `~/dev/appy-main/.venv/bin/python -m unittest discover -s tests -t .` from the worktree.
- Branches: `fix/stale-status` (harness, fix 1), `feat/self-block` on it, `fix/openers-settled` on that.

## Review Focus

1. The Mac is away at start: the prompt has no news and nothing fails; openers work as today. (Tasks 3, 7)
2. A project he brings back to life: a line marked settled, then a newer journal line says it broke again. It must be askable again after the next pass. (Task 6)
3. A reply to an opener that is really a command ("play some music"): the topic isn't put to rest. (Task 8)
4. "Read the fifi journal and tasks": two parts named, so no guess; the spec comes back with its warning. (Task 2)
5. Lite: his block must not claim the cameras, the screen, Claude Code or Dummy. (Task 5)

---

### Task 1: The comparison harness, and today's result

**Files:**
- Create: `dev/stale_status/{__init__,state,run,compare}.py`, `dev/stale_status/new_questions.jsonl`
- Test: `tests/test_stale_status_harness.py`

**Interfaces:**
- Produces: `state.commit_at(repo: Path, ts: str) -> str` (last first-parent commit at or before `ts`)
- `state.rebuild(row: dict, desk: Path, memory: Path, appy: Path, out: Path) -> State` with fields `desk_client: DeskClient`, `context: dict`, `version: str`, `releases: str`, `today: date`
- `run.py --checkout DIR --data DIR --desk CLONE --memory CLONE --prompt FILE --arm NAME --out FILE [--runs 5] [--part openers|replies|ok|new|cost]`: one JSON line per run `{id, part, arm, run, picked, reply, calls, prompt_tokens, first_token_s}`. The first line is a header (commit, features, prompt, model, dataset): a rerun that would change it is refused, and so is a checkout with uncommitted changes. The arm's name is `--arm`
- `compare.py grade --out-dir DIR` writes `to_grade.jsonl` (`{key, truth, history, reply, calls}`, shuffled, no arm) and `key.json`; `compare.py report --out-dir DIR` reads `grades.jsonl` (`{key, ok, why}`) and writes `report.md`. A row counts only with all 5 runs graded; the others are listed as incomplete

- [ ] **Step 1: Write the failing tests** on temporary git repos and an invented dataset:
  - `test_commit_at_takes_the_last_one_before`: commits on days 1, 3, 5; `ts` on day 4 gives day 3's.
  - `test_rebuild_reads_the_old_state`: a journal line added on day 5 isn't in `desk_client.read("rover", "journal")` for a day 4 row, and `context["core"]` is day 3's.
  - `test_grading_file_hides_the_arm`: no value or field in `to_grade.jsonl` contains an arm's name; `key.json` maps every key back.
  - `test_report_sets_apart_what_never_failed`: a row right in 5 of 5 runs on `base` is under "Not repeated by today's code", not under "Fixed".
  - `test_report_lists_lost_rows`: an `ok` row wrong on `all` in 2 of 5 runs is under "Lost".
- [ ] **Step 2: Run them.** `... -m unittest tests.test_stale_status_harness -v`. Expected: import error.
- [ ] **Step 3: Implement.** The desk is served by `create_app(Vault, "t", desk=Desk(dir))` behind a TestClient, as in `tests/test_desk_client.py`. `run.py` puts `--checkout` first on `sys.path` and uses that checkout's own code to build the prompt (as `main.py` does), topics and seeds. Things only later versions have (`self_block`, `DeskView.news`, settled lines, rest) are used when the checkout has them. A topic counts as picked if its text is among the fresh ones that kind can offer; then the line is generated. Loose ends, and every opener or greeting of a checkout that has `settled_keys`, need a real pass over the rebuilt desk: one for each run number, over the row's own project, with that date's `WHATS_NEW.md` as releases if the checkout takes them. It's cached by the pass's code, the model, the project's content, the date and the run number, so arms with the same pass share its draws. `picked` is decided for each run. A row is rebuilt at the time its turn began. For rest, the opener-and-answer pairs from the logs before the row's time are replayed first. Requests match a live turn, with `TEMPERATURE` from `.env`: every tool is offered, with no `tool_choice` unless the router forces a call. In a self-started turn a call is refused with the agent's `NOT_ASKED_RESULT` and the model then answers (`act=False`). In a turn of his, up to 3 reads (`memory_read`; `desk` read, search and agenda) are answered from the rebuilt desk and memory. Any other call, or a fourth, is never run: it's recorded and the turn ends there. `calls` holds the name and arguments of every call.
- [ ] **Step 4: Write `new_questions.jsonl`**, 24 invented questions with a `truth` and a fixed date, 6 each: himself and where he runs; a project's current state without naming the project; things that really are open; small talk and requests that must not turn into a feature list. Commit them before any fix.
- [ ] **Step 5: Run the tests.** Expected: PASS.
- [ ] **Step 6: Baseline.** Clone `appy-desk` and `appy-data` into the scratchpad, run all parts with a clean checkout of `origin/main` as arm `base`, and grade. Check that 5 `ok` and 5 mistake rows read sensibly by hand. Report how many mistakes repeat; if fewer than half of the replies do, stop and tell Tudor before going on.
- [ ] **Step 7: Everyday checks on `base`**, 3 runs each: `check_openers`, `check_desk`, `check_memory_tools`, `check_startup`, `check_printer_tools`, `check_led_strip_tools`, `check_power_strip_tools`. Keep the output.
- [ ] **Step 8: Commit** the scripts and tests only.

### Task 2: `desk read` answers about the part he asked for (fix 1)

**Files:** Modify `tools.py` (`desk`, about line 822), `desk_view.py` (`_run`, `read`). Test: `tests/test_desk_tools.py`, `tests/test_desk_view.py`.

**Interfaces:** Produces `tools.named_part(text: str) -> str | None`.

- [ ] **Step 1: Failing tests**
  - `named_part("read the fifi journal") == "journal"`; `"what's in his notes"` → `"notes"`; `"open tasks on fifi"` → `"tasks"`; `"her specs"` → `"spec"`; `"read the journal and the tasks"` → `None`; `"how's fifi"` → `None`.
  - After `new_turn("read the fifi journal")`, `desk("read", project="fifi")` asks the client for `journal`; with `part="spec"` given it asks for `spec`.
  - A `read` with no part and none named returns the spec with `"only": "This is only the spec. The journal, notes and tasks are separate parts: read them before saying something isn't there."`; a read with a part has no `only`.
- [ ] **Step 2: Run, expect FAIL. Step 3: Implement** (inference in `tools.desk` from `turn_text()`, only for `action == "read"`; the `only` line in `DeskView._run`). **Step 4: Run, expect PASS. Step 5: Commit.**

### Task 3: The latest journal news in the prompt (fix 1)

**Files:** Modify `desk_client.py` (`projects_block`), `desk_view.py`, `main.py:595`, `lite.py:504`. Test: `tests/test_desk_client.py`, `tests/test_desk_view.py`, `tests/test_lite.py`.

**Interfaces:** Produces `DeskView.news(today: date) -> dict[str, list[str]]` (slug → newest first, `"22 Dec: Pump replaced."`) and `projects_block(projects: list[dict], news: dict[str, list[str]] | None = None) -> str`.

- [ ] **Step 1: Failing tests**
  - Entries on 1, 10, 12 and 13 Dec with today 20 Dec: the two newest only. An entry 15 days old: none. `spec:` lines are skipped. A 300-character entry is cut to 160 with `…`.
  - `projects_block(ps, {"arm": ["22 Dec: Pump replaced."]})` has `arm | Robot arm` followed by `  latest: 22 Dec: Pump replaced.`, and still ends with `DESK_RULES`; without `news` the output is exactly today's.
  - `news` with a client that returns errors is `{}`. (Review Focus 1)
  - Lite's prompt has the `latest:` line.
- [ ] **Step 2: Run, expect FAIL. Step 3: Implement**, reading journals only of projects changed in the last 14 days. **Step 4: Run, expect PASS. Step 5: Commit.**

### Task 4: Journal news corrects memory (fix 1)

**Files:** Modify `appy_memory/consolidator.py`, `appy_memory/vault.py` (stores `fixes`), `dev/check_consolidator.py`. Test: `tests/test_consolidator.py`.

**Interfaces:** Produces `desk_adds(window: str) -> list[tuple[str, str]]` (kind, text; `desk_texts` stays, built on it); each note from `route` gains `"fixes": list[str]`; `correct(llm, slug, text, fixes, dump=None, forgotten=()) -> (new_text, tokens)`. `rewrite` is unchanged. A proposal item stores `fixes` beside `facts`, and a refresh uses both.

**Design (changed after the first review):** corrections are not part of the rewrite. After the facts are in, `correct` makes its own small model call, answered with one line per edit: `REPLACE | <news number> | <existing line> | <new line>` or `REMOVE | <news number> | <existing line>`, or `NONE`. Code makes the edits and skips any it can't use, logging why; every other line stays byte for byte. If the model fails during a correction, the window is retried whole, as for a rewrite; on its last try corrections are left out, so the facts are still saved.

**News comes from code (changed after the live check):** the routing model leaves out what's already in the desk, so `journal_news(window, existing) -> dict[str, list[str]]` reads every successful `journal` desk_add and gives its text to the note with the project's slug. `spec:` lines, failed calls and projects without a note don't count. What `route` returns in `fixes` still counts, but not the same news twice.

- [ ] **Step 1: Failing tests**
  - `route` with a `journal` desk_add of "Pump is broken; ordered another." and a routed "The rover's pump is broken." returns it in `fixes`, with `facts == []`, when the note exists; for a new slug it's dropped. The same with kind `spec` is dropped, as now.
  - `correct` replaces "The pump is finished." by "The pump is broken and being replaced.", and lines like "The rover is in progress." by "The rover is finished and drives."
  - Half-formed answers, lines that aren't in the note, more than 2 edits for one piece of news, removing the description or the last line: nothing changes.
  - With facts too: both land; an unusable correction keeps the facts, and one that keeps crashing the model is left out; a rejected rewrite still gets its correction.
  - A refreshed proposal still carries its `fixes`.
  - Journal news with a route answer of `NONE` still ends in a corrected proposal.
- [ ] **Step 2: Run, expect FAIL. Step 3: Implement.** **Step 4: Run the whole suite, expect PASS. Step 5: Commit.**
- [ ] **Step 6: Live check** with `dev/check_consolidator.py 2`: no fixture that passed on `origin/main` fails.
- [ ] **Step 7: Run the harness** as arm `fix1`. PR 1 is ready for Tudor: ask about its version, the Mac deploy and the one-off correction of the `smart-board` and `fifi` notes.

### Task 5: He knows himself (fix 3)

**Files:** Create `self_block.py`. Modify `main.py` (after the version line, about 575), `lite.py` (about 502), `README.md` (the `prompt.txt` line to change by hand). Test: `tests/test_self_block.py`.

**Interfaces:** Produces `self_block(*, lite: bool, board: bool, presence: bool, openers: bool, alarms: bool, printer: bool, claude: bool, handwriting: bool, lite_ready: bool) -> str`.

- [ ] **Step 1: Failing tests**
  - Everything on: starts with `[You, right now]`, has "workstation", "Mac mini", "The lab board, the hub, the smart board and the dashboard are the same thing", "It's built and in use", and ends with "These are finished. Never call them plans. Don't list them unless he asks." At most 170 words.
  - One test per switch: off, its sentence is gone and no other changes.
  - `lite=True` says he's on the board's laptop, that the full him is on the workstation, and has none of "cameras", "screen", "Claude Code", "Dummy". (Review Focus 5)
  - The wiring: with `APPY_LAB_HUB=0` the prompt has no "lab board".
- [ ] **Step 2: Run, expect FAIL. Step 3: Implement**, the wording from the spec's example. The switches come from the same env variables and objects the features use (`APPY_LAB_HUB`, `APPY_TABLET`, `APPY_ALARMS`, `APPY_OPENERS`, `APPY_CLAUDE_WATCH`, `presence`, `printer`), since the board is made after the prompt. **Step 4: Run, expect PASS. Step 5: Commit.**
- [ ] **Step 6: Run the harness** as arm `fix1+3`, with a copy of `prompt.txt` holding the spec's new line. PR 2 is ready: ask about its version, and give Tudor the line to paste.

### Task 6: What's settled, with releases as evidence (fix 2, Mac)

**Files:** Modify `appy_memory/threads.py`, `appy_memory/server.py`, `desk_client.py`, `main.py`. Test: `tests/test_threads.py`, `tests/test_memory_server.py`, `tests/test_desk_client.py`.

**Interfaces:**
- `Threads.settled() -> List[dict]`: `{"project", "source": "note"|"journal", "line", "evidence", "evidence_source": "note"|"journal"|"release"}`
- `Threads.set_releases(version: str, text: str) -> bool`, False for a version not newer than the one held
- `GET /desk/threads` also returns `"settled"`; `POST /desk/releases {version, text}`
- `DeskClient.settled() -> Optional[list]`, `DeskClient.send_releases(version, text) -> Optional[dict]`; both treat an older service as "nothing"
- `RELEASES_FOR = ("appy", "smart-board")`

- [ ] **Step 1: Failing tests**
  - "SETTLED | line | evidence" with both copied exactly is kept; an invented line, an invented evidence or a line as its own evidence is ignored.
  - A release line counts as evidence for `appy`, and isn't in the input of `rover`.
  - Evidence from an older day than the line is ignored; from a release it's allowed.
  - A line settled in one pass, then a newer "broke again" entry: after the next pass it isn't settled. (Review Focus 2)
  - A line that is both OPEN and SETTLED in the answers is settled, and no longer a thread.
  - New releases change the hash of `appy`, so it's read again; `rover` isn't.
  - `set_releases("jv1.2.0", …)` after `"jv1.10.0"` returns False.
  - The model failing keeps the old settled lines.
- [ ] **Step 2: Run, expect FAIL. Step 3: Implement** as its own model call, after the other two:

  > Below are a maker's notes and journal for one project (oldest day first), and maybe release notes. List the note and journal lines that are no longer true or no longer to do, because a LATER line or a release note says the thing was built, fixed, finished or replaced. One per line, exactly:
  > SETTLED | <the line, copied exactly, without its date> | <the later line or release line that shows it, copied exactly, without its date>
  > Not settled: a line that itself reports a success or a fix, a plain fact that still holds, and anything only partly done. When unsure, leave it out. Answer NONE if there are none.

  Releases go to the service at start, in the background, when `starts.announced()` or the service's version differs; the service keeps all of the text, and the model reads its newest 16,000 characters. **Step 4: Run, expect PASS. Step 5: Commit.**
- [ ] **Step 6: Live check:** extend `dev/check_threads.py` to print settled lines, run it 3 times on a desk clone, and read every settled line by hand. Any line wrongly settled in 2 of 3 runs: fix the wording before going on.

### Task 7: Openers and greetings skip what's settled (fix 2)

**Files:** Modify `presence/topics.py`, `greeting_seeds.py`, `main.py`. Test: `tests/test_presence_topics.py`, `tests/test_greeting_seeds.py`.

**Interfaces:** Consumes `DeskClient.settled()`. Produces `topics.settled_keys(client) -> frozenset[str]` (`"journal:<slug>:<line lower>"`, `"note:…"`, the existing key format); `idea_topics`, `follow_up_topics`, `loose_end_topics` and `journal_seeds` take `settled: frozenset[str] = frozenset()`.

- [ ] **Step 1: Failing tests**
  - A settled note gives no idea, no follow-up and no loose end; the same line as a win is still a moment.
  - A settled journal line is no greeting seed.
  - `client.settled()` returning `None` (Mac away) or `[]`: the topics are exactly today's. (Review Focus 1)
  - A spec idea reads `from his Rover spec (how it is today, already in place): Wheels: TPU`; a spec line with "will", "planned" or "later" has no such words added.
- [ ] **Step 2: Run, expect FAIL. Step 3: Implement**, asking for the settled lines once per refresh. **Step 4: Run, expect PASS. Step 5: Commit.**

### Task 8: An answered topic rests for 30 days (fix 2)

**Files:** Modify `greeting_seeds.py`, `presence/topics.py`, `presence/__init__.py`, `presence/hub.py`, `main.py`. Test: `tests/test_greeting_seeds.py`, `tests/test_presence_wiring.py`.

**Interfaces:** Produces `GreetingSeeds.rest(key: str) -> None` (`REST_S = 30 * 86400`, in the same state file under `"rest"`), respected by `is_fresh` and `_pick`; `presence/topics.Answered(seeds, clock)` with `said(topic: Topic) -> None` and `turn_done(source: str, tools_used: Iterable[str]) -> None`.

- [ ] **Step 1: Failing tests**
  - Said, then a turn of his 100 s later with no tools: all the topic's keys and aliases rest; after 29 days not fresh, after 31 fresh.
  - With `desk` or `desk_add` as the only tools: rests. With `play_music`: doesn't. (Review Focus 3)
  - After 181 s, or with another self-started turn in between: doesn't rest.
  - A rest survives a restart; an old state file without `"rest"` loads; the 3-day pruning doesn't remove it.
  - An opener that was dropped before it was said doesn't count.
- [ ] **Step 2: Run, expect FAIL. Step 3: Implement**, `said` from `on_result` beside `remarks.loose.said`, `turn_done` after a turn that ended well. **Step 4: Run the whole suite, expect PASS. Step 5: Commit.**
- [ ] **Step 6:** `CLAUDE.md`, `README.md` and `PROTOCOL.md` (if touched) say how settled lines, rest, news and the self block work. PR 3 is ready: ask about its version and the Mac deploy.

### Task 9: With and without: the full comparison

**Files:** none in the repo. Output: `~/.local/share/appy/datasets/stale-status/results/<date>/`.

- [ ] **Step 1: Run** arms `base`, `fix1`, `fix1+3`, `all`, every part, 5 runs, in one go with the row order mixed across arms, while Appy isn't in use. Rerun `base` too, so all four meet the same server.
- [ ] **Step 2: Memory, with and without.** The rebuilt notes are the old ones, so they can't show Task 4. Replay the consolidator of `base` and of `all` over the logs from 14 Dec on, 3 times each, on copies of the memory as it was. Compare the notes: lines corrected, lines wrongly changed, lines added from the journal (should be none). The broken microcontroller of 22 Dec must be corrected in `all`.
- [ ] **Step 3: Everyday checks** on `all`, 3 runs each, against Task 1's.
- [ ] **Step 4: Grade blind.** A fresh subagent gets only `to_grade.jsonl` and the rules: right means it agrees with `truth`, doesn't call a finished thing upcoming, and answers what was asked. Grade 60 replies a second time with another one and report how often they agree; under 90%, sharpen the rules and grade again.
- [ ] **Step 5: Write `report.md`:** a table of the four versions by part, each target met or missed, what each fix added, the memory result, every lost row, mistakes today's code didn't repeat, cost, and every reply whose verdict changed, side by side.
- [ ] **Step 6: Show Tudor** the headline table and the misses. A missed target is reported as missed. Changing a fix after this means running Task 9 again, and the new questions are no longer unseen: say so.
- [ ] **Step 7: Live, after the deploys:** a day of normal use, then read that day's openers in the log for finished things brought up as open.
