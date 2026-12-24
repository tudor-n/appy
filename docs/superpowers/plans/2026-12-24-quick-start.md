# Quick start Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Appy's first word within 3 s in at least 19 of 20 launches, whatever changed in memory, version or projects.

**Architecture:** The prompt is split into a fixed part (system message, then the tools) and the facts (memory, version, projects), which the agent adds as one message after the tools each time it sends a request. The Mac's memory service keeps a copy of the fixed part and has the model read it again whenever other work may have pushed it out of the cache.

**Tech Stack:** Python 3.12 on the laptop, Python 3.9 + FastAPI + httpx on the Mac, LM Studio's OpenAI-compatible API, unittest.

**Spec:** `docs/superpowers/specs/2026-12-23-quick-start-design.md`

## Global Constraints

- `appy_memory/` runs on Python 3.9 and imports nothing from the laptop's modules; no new dependencies.
- The repo is public: no addresses, host names, user names, private notes or conversation text.
- Tests never touch the real desk, Mac, model, devices or home folders.
- Never worse than today: any failure in the new parts leaves Appy starting as he does now.
- `APPY_FACTS_LAST=0` gives today's prompt back byte for byte. Default is on.
- The warm-up copy holds the fixed part only: never memory, notes, projects or chat.
- Warm-up: not within 120 s of a turn, never two at once, dropped when `/activity` is pinged, every 1800 s otherwise, model checked every 60 s.
- No version stamp, push, PR or Mac deploy without Tudor's go.
- Subagents send nothing to the model; the controller runs every live check, and only while Tudor isn't using Appy.

## Review Focus

- The Mac is unreachable at start: the fixed part is the same as when it's reachable, so the cache still holds; he just has no facts.
- Something is forgotten: its text isn't in the warm-up copy or on the Mac's disk because of it.
- A long session is summarised, or the lite Appy trims its chat: the facts are still sent, once, and never end up in the summary.
- Tudor starts Appy while a warm-up is running: the warm-up stops, and the start isn't slower than today.
- Fifi or the cameras are off at start: only the end of the tool list changes.

---

### Task 1: The agent sends the facts after the tools

**Files:** Modify `agent.py`; Test `tests/test_agent.py`

**Interfaces:**
- Produces: `Agent(..., facts: str = "")`; `Agent.set_facts(facts: str) -> None`; `Agent.request_messages() -> list[dict]`; constants `FACTS_HEAD = "[Background for you, not something Tudor said]\n"`, `FACTS_ACK = "Noted."`

- [ ] **Step 1: Failing tests** (class `FactsAfterTools`), with the fake client already used in this file:
  - `test_facts_go_right_after_the_system_message`: `request_messages()[1:3] == [{"role": "user", "content": FACTS_HEAD + "F"}, {"role": "assistant", "content": FACTS_ACK}]`, and `agent.messages` has neither.
  - `test_no_facts_sends_the_history_as_it_is`: `request_messages() == agent.messages`.
  - `test_every_request_of_a_turn_has_them_once`: a turn with a tool call; each request's messages hold `FACTS_HEAD` exactly once.
  - `test_preheat_and_first_turn_share_their_start`: the preheat's messages without its last one equal the first turn's messages up to there; same `tools`.
  - `test_facts_survive_a_summary_and_never_reach_it`: after `maybe_compact(force=True)` the next request has them, and the summary request's text doesn't contain `"F"`'s marker.
  - `test_the_ring_counts_them_as_fixed`: `fixed_tokens()` grows with the facts, `conversation_tokens()` doesn't.
- [ ] **Step 2:** `python -m unittest tests.test_agent.FactsAfterTools` → fails, no `facts`.
- [ ] **Step 3: Implement.** `request_messages()` is `messages[:1] + pair + messages[1:]`. Use it in `_stream_round` (request and estimate), `preheat`, `_estimate_now` and `fixed_tokens`. `self.messages` never holds the pair.
- [ ] **Step 4:** the class passes, then all of `tests.test_agent`.
- [ ] **Step 5:** Commit `feat(agent): facts go after the tools, outside the history`.

### Task 2: One builder for both Appys' prompts

**Files:** Create `prompt_parts.py`, `tests/test_prompt_parts.py`; Modify `memory_client.py`, `main.py`, `lite.py`, `tests/test_memory_client.py`, `tests/test_lite.py`

**Interfaces:**
- Consumes: Task 1's `facts=`, `set_facts`.
- Produces: `Prompt(fixed: str, facts: str)` (frozen dataclass) with `fingerprint() -> tuple[str, str]` (first 8 hex digits of each part's SHA-256); `build(base: str, *, memory_on: bool, context: dict | None, version_line: str, self_block: str, projects: str, extra: str = "", facts_last: bool = True) -> Prompt`; `facts_last(env) -> bool`; `tool_order(steady: list[dict], varying: list[dict]) -> list[dict]`

- [ ] **Step 1: Failing tests**
  - `test_fixed_part_ignores_memory_version_and_projects`: two builds differing in all three have equal `fixed`, different `facts`.
  - `test_fixed_part_is_the_same_with_the_mac_away`: `context=None` with `memory_on=True` keeps `fixed`, `MEMORY_RULES` included.
  - `test_memory_rules_only_with_memory`: `memory_on=False` leaves them out.
  - `test_nothing_is_lost`: core, index, version line and projects are all in `facts`; base, self block, rules and extra in `fixed`.
  - `test_off_switch_is_todays_prompt`: for workstation and lite, `facts_last=False` equals the string built by the code this replaces (kept in the test as a literal), `facts == ""`.
  - `test_varying_tools_come_last`: `tool_order` keeps each list's own order.
- [ ] **Step 2:** `python -m unittest tests.test_prompt_parts` → fails, no module.
- [ ] **Step 3: Implement** and use it in `main.py` and `lite.py`. In `main.py`, `varying` is the presence tools and `robots.schemas()`. The lite Appy's `lite_prompt(...)` text goes in `facts`, since it changes with why the workstation is away; `_say_why` calls `set_facts`. `APPY_DUMP_PROMPT` writes both parts.
- [ ] **Step 4:** `python -m unittest tests.test_prompt_parts tests.test_memory_client tests.test_memory_tools tests.test_lite tests.test_self_block tests.test_startup` passes, then the full suite.
- [ ] **Step 5:** Commit `feat(prompt): what changes between launches comes after the tools`.

### Task 3: Does he answer as well? (controller)

**Files:** Modify `dev/stale_status/run.py`, `tests/test_stale_status_harness.py`

- [ ] **Step 1: Failing test** `test_facts_last_arm_sends_the_new_order`: with `--facts-last`, the request has the facts after the system message; without it, today's prompt. The header names which.
- [ ] **Step 2:** Implement through `prompt_parts.build`; commit `Stale status comparison: an arm with the new prompt order`.
- [ ] **Step 3:** Run both orders on the same code, 5 runs a row: replies, correct rows, new questions, openers. Grade blind as before.
- [ ] **Step 4: Gate.** Go on if no part's share of right runs is more than 5 points lower, and no correct row is lost that today's order keeps. Otherwise run the parts in question 5 more times; if it holds, stop and tell Tudor.
- [ ] **Step 5:** Everyday checks (`dev/check_*`), 3 runs each, both orders: no case that passed fails in 2 of 3.

### Task 4: The Mac's warm-up

**Files:** Create `appy_memory/warm.py`, `tests/test_warm.py`; Modify `appy_memory/server.py`, `appy_memory/consolidator.py`, `appy_memory/threads.py`, `appy_memory/deploy/deploy.sh`, `tests/test_memory_server.py`

**Interfaces:**
- Produces: `Warmer(path, send, loaded, idle_seconds=120, last_activity=..., clock=time.time, every_s=1800, check_s=60)` with `keep(body: dict) -> bool`, `ask() -> None`, `run_once() -> bool`, `cancel() -> None`, `start()`, `stop()`. `send(body, cancelled: threading.Event) -> None` posts to `/chat/completions`; `loaded() -> bool`. Endpoint `POST /warm` with `{"model", "system", "tools"}` → `{"kept": bool}`. `Worker` and `Threads` take `on_done: Callable[[], None] = lambda: None`, called after a pass that used the model.

- [ ] **Step 1: Failing tests**, with a fake clock, `send` and `loaded`:
  - `test_sends_the_fixed_part_with_one_token`: body has the system message, a `"."` user message, the tools, `max_tokens == 1`, `reasoning_effort == "none"`.
  - `test_waits_for_quiet`: nothing within 120 s of activity, then once.
  - `test_after_a_pass`: `ask()` makes the next `run_once()` send; without it, not before 1800 s.
  - `test_after_the_model_was_away`: `loaded()` false, then true → sends.
  - `test_activity_cancels_it`: `cancel()` sets the event `send` was given, and it counts as still due.
  - `test_never_two_at_once`, `test_a_failure_is_tried_again_and_never_raises`.
  - `test_same_copy_isnt_written_again` and `test_a_new_copy_replaces_the_old`: one file, mode 0600.
  - `test_a_broken_file_is_ignored`.
  - In `test_memory_server.py`: `/warm` needs the token; a body over 256 KB or with unknown fields → 422 and nothing kept; `/activity` cancels.
- [ ] **Step 2:** `python -m unittest tests.test_warm` → fails, no module.
- [ ] **Step 3: Implement.** `send` streams, so closing the response drops the request. `APPY_WARM=0` in the Mac's `.env` turns it off. One log line per warm-up: seconds taken and why.
- [ ] **Step 4:** both test files pass on 3.12 and 3.9; add `tests/test_warm.py` to `deploy.sh`'s copy and run lists.
- [ ] **Step 5:** Commit `feat(memory): the Mac keeps Appy's fixed prompt warm`.

### Task 5: Appy's side, and the launch log

**Files:** Modify `memory_client.py`, `agent.py`, `main.py`, `session_log.py`, `README.md`, `CLAUDE.md`; Test `tests/test_memory_client.py`, `tests/test_agent.py`, `tests/test_startup.py`

**Interfaces:**
- Produces: `MemoryClient.keep_warm(model: str, system: str, tools: list[dict]) -> bool` (never raises); `Agent.on_preheated: Callable[[], None] | None`; `Agent.on_first_word: Callable[[float], None] | None` (once, seconds from the turn's start, any wait for the preheat included); `SessionLogger.launch(first_word_s, fixed, facts)`.

- [ ] **Step 1: Failing tests**
  - `test_keep_warm_sends_only_the_fixed_part`; `test_an_older_service_or_no_service_is_fine`: 404, timeout → False.
  - `test_on_preheated_only_after_it_worked`; `test_first_word_is_told_once`; `test_a_callback_that_fails_doesnt_break_the_turn`.
  - `test_start_pings_before_the_prompt_is_built`: in `main.py`, the activity ping comes before `memory.context()`.
- [ ] **Step 2:** run them → fail.
- [ ] **Step 3: Implement.** The ping and `keep_warm` run on background threads. The launch line is also printed: `[start] first word 1.2 s, fixed 1a2b3c4d, facts 5e6f7a8b`.
- [ ] **Step 4:** the full suite passes. README and CLAUDE.md: the order and why, the switches, the launch line, what stays slow.
- [ ] **Step 5:** Commit `feat(start): Appy hands the Mac his fixed prompt and logs each launch's wait`.

### Task 6: Launches on the real Mac (controller)

Needs Tudor's go for the Mac deploy, and a time when he isn't using Appy.

- [ ] **Step 1:** Back up the service's state on the Mac, then deploy.
- [ ] **Step 2:** Check that closing the request really stops the model reading: start a cold one, close it after 2 s, time the next request.
- [ ] **Step 3:** 20 launches' worth of requests, timed to the first word: nothing changed, version changed, one memory line changed, all of memory changed, projects changed, and after 6 GB of other work followed by a warm-up.
- [ ] **Step 4:** One model reload (Tudor's go), wait for the warm-up, one more launch.
- [ ] **Step 5:** Pass: 19 of 20 within 3 s. Report the numbers, the slow ones with their reason, and what a warm-up costs a turn that lands on it.
- [ ] **Step 6:** After a week, read the launch lines from the session logs and report.
