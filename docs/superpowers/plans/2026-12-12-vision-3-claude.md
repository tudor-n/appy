# Appy 4.5 PR 3: Claude Code sessions and usage — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Appy hears Claude Code's hooks and status line, says when a session needs Tudor or has
finished (option A), and shows the plan usage on a card when asked or when it runs hot.

**Architecture:** `bin/appy-hook` (stdlib, `python -I -S`) posts hook JSON and the status line's
`rate_limits` to a small loopback-only HTTP server (`claude_server.py`, 127.0.0.1:8004). The
server feeds a session tracker (`claude_sessions.py`) and a usage store (`claude_usage.py`).
`claude_news.py` decides what is said when, like `printer_news.py`: it queues self-started
`"claude"` turns, merges lines that arrive together, keeps them while Tudor is out, and puts a
line dropped as stale back (needs-you, the while-you-were-out summary, hot usage) or lets it go
(finished). "Show my usage" and "put it away" are forced routes done in code before the model
(no new tool: the schemas are already over budget). The overlay gets a `usage` widget kind.

**Tech Stack:** Python 3 stdlib (`http.server`, `http.client`), the existing jeepney-free
activity API, Rust/GTK4 (`appy-ui`), glib `DateTime` for local times on the card.

**Spec:** `docs/superpowers/specs/2026-12-12-vision-design.md`, Piece 3 (3a–3c).

## Global Constraints

- `bin/appy-hook`: standard library only, run with `python -I -S`; ~1 s timeout; always exits 0;
  says nothing when Appy is down (event mode prints nothing at all).
- The endpoints are loopback-only: `/api/claude/event` and `/api/claude/usage`.
- States: `running` from a prompt, `waiting` from a `Notification` of `permission_prompt`,
  `elicitation_dialog` or `agent_needs_input`, `finished` from `Stop`, `failed` from
  `StopFailure`, gone at `SessionEnd`.
- Untrusted payload text (cwd, message) never goes into a prompt; only project, branch, state.
- "Needs you": always said, focus mode too, one short line; once more after ~10 min still
  waiting, never a third time; never dropped as stale, waits behind his turn.
- "Finished": only when he isn't looking at that session (active window via
  `activity.is_looking_at`, and presence at the desk) and the turn ran over ~1 min.
- Lines within a few seconds merge into one; while out they wait and come as one when back.
- Tablet APPY tile: "1 Claude waiting". Off: `APPY_CLAUDE_WATCH=0`.
- Usage: a newer window replaces an older one; a window whose `resets_at` passed shows as reset;
  the card shows its age when over ~10 min.
- Card: `widget: "usage"` with `five_hour`, `seven_day` (each `{pct, resets_at}` or null),
  `updated_at`, `sticky`; `usage_card_close` mirrors `desk_card_close`.
- Hot: crossing **80%** says one line and brings the card up with a fade (~14 s); once per window
  per threshold; a last warning at **95%**; not while out (said when back if still relevant);
  in focus mode as one short line.
- Never touch `~/.claude/settings.json`; give Tudor the replacement JSON in the README.
- Tests never touch the real `~/.claude`, Klipper, D-Bus, or the network beyond localhost.

## Decisions (my calls, where the spec leaves a choice)

- **Separate server, port 8004** (`APPY_CLAUDE_PORT`), so Claude hooks work with
  `APPY_TABLET=0`. It refuses any non-loopback peer, a non-IP `Host` (other than `localhost`),
  any request with an `Origin`, and non-JSON POSTs.
- **No `usage_card` tool.** The startup schemas measure ~3.4k tokens (10.9k chars) before the
  printer and strips, over the ~2.9k budget, so it's a forced route alone, done in code with a
  ready-made line (like "pair the tablet"): fast, and nothing for the model to get wrong.
- **UI → backend `usage_card_closed`** when the card is clicked away, so "put it away" never
  thinks a clicked-away card is still up (and doesn't steal the phrase later).
- **"Put it away" while both the usage and the desk card are up** closes the usage card (the
  newer, smaller one); saying it again closes the desk.
- **Project** = the worktree's top folder name ("appy-44"), as in the spec's examples; the main
  repo's name is kept too. Names and branches are cut to `[\w.\-/ ]`, 40 chars.
- **Answered** (changed in the review fixes; the transcript-mtime check this plan first had was
  unreliable both ways and is gone): `PostToolUse` is hooked again (async). A PostToolUse of the
  same thread (`agent_id`), or a prompt, Stop or StopFailure, moves a waiting session on and
  withdraws its "needs you" line wherever it is (pending, kept, queued). A first "needs you"
  settles 5 s first (also the merge window), so a prompt he answers at once isn't announced.
- **The repeat** is for `waiting` only; a failure is said once.
- **Without the window watcher** (`APPY_ACTIVITY=0` or a second Appy) he counts as not looking,
  so "finished" is said as ATLAS did. Presence blind or off counts as "at the desk".
- **Finished lines in focus mode** wait for banter while the session is still finished.
- **Hot warnings are dropped-as-stale safe** (put back); `APPY_CLAUDE_WATCH=0` also silences
  them (it's everything Appy says on his own about Claude); the server and the card still run.
- **The hello takes the kept lines** like printer news (`kept_news` joins both); in focus (no
  hello) they come on their own after 10 s as "while you were out".

## Review Focus

- A permission prompt answered at the terminal within a second or two: no line, no repeat
  (its PostToolUse → running; Task 3: settle).
- Readings out of order from several sessions (an older, lower one after a newer one): never
  moves the card backwards (Task 2 usage test).
- Appy restarted mid-window at 85%: no second 80% warning (warned set persisted, Task 2).
- A hook payload with junk (no session_id, a list, 100 KB, odd cwd): 400/413, no crash; a
  session event for a cwd that isn't a repo: project = folder name (Task 4, Task 1).
- Appy down: `appy-hook` exits 0 within ~1 s with no output in event mode, and the status line
  still prints (Task 5).

---

### Task 1: The session tracker

**Files:** Create `claude_sessions.py`; Test `tests/test_claude_sessions.py`

**Interfaces — Produces:**
- `WAIT_NOTIFICATIONS = ("permission_prompt", "elicitation_dialog", "agent_needs_input")`
- `clean_name(text: str | None) -> str` (`[\w.\-/ ]` only, ≤ 40 chars, "" for None)
- `find_git(cwd) -> tuple[Path, Path, str] | None` (worktree top, git dir, repo name);
  `read_branch(cwd) -> str | None`; `project_of(cwd) -> tuple[str, str]` (project, repo).
- `@dataclass Session`: `id, cwd, project, repo, branch, state, since (wall s), kind,
  turn_started (wall s | None), pid (int | None), transcript (str | None), last_event`.
  (Review fixes: `transcript`, `claude_root` and `.answered()` are gone; `agent` added.)
- `Sessions(on_change=None, clock=time.time, claude_root=Path.home()/".claude")`:
  `.event(payload: dict) -> bool` (ValueError for missing `session_id`/`hook_event_name`),
  `.get(sid) -> Session | None` (a copy), `.all() -> list[Session]`, `.needing() -> list[Session]`
  (waiting or failed), `.answered(sid) -> bool` (transcript written after `since + 3 s`; flips
  the session to `running` silently), `.prune(max_age_s=12*3600)`.
  `on_change(session: Session, before: str | None)` runs on every state change (also new ones).

- [ ] **Step 1: Failing tests:** prompt → running with `turn_started`; Notification
  permission_prompt → waiting with kind; `idle_prompt` → no change; Stop → finished,
  `turn_started` kept for the duration; StopFailure → failed; SessionEnd → gone and
  `on_change(.., before)` with state "gone"; SessionStart source `resume` keeps state; a
  waiting session's Stop is finished; repo/worktree resolution on a temp repo with a `.git`
  file worktree ("appy-44", repo "appy", branch "feat/x"); a non-repo cwd → folder name;
  `clean_name("appy; rm -rf /\n" + "x"*80)` keeps only allowed chars, 40 long; `answered`
  with a transcript under a temp `claude_root` touched later → True and state running; a
  transcript outside `claude_root` → False; pid taken from `claude_pid` only if a positive int.
- [ ] **Step 2: Run** `python -m unittest tests.test_claude_sessions` → fails.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → passes. **Step 5: Commit** `feat(claude): the Claude Code session tracker`.

### Task 2: The usage store and card

**Files:** Create `claude_usage.py`; Test `tests/test_claude_usage.py`

**Interfaces — Produces:**
- `WINDOWS = ("five_hour", "seven_day")`, `HOT = (80, 95)`, `STALE_S = 600`, `SAME_WINDOW_S = 3600`.
- `UsageStore(path=DATA/"claude-usage.json", now=time.time)`: `.update(payload) -> bool`
  (ATLAS's `_clean`/`_stale` rules; ValueError without a `rate_limits` object),
  `.windows() -> dict` (`{"five_hour": {"pct", "resets_at"} | None, ...}`; pct None once
  `resets_at` passed), `.updated_at -> float | None`, `.has_data() -> bool`,
  `.hot() -> list[tuple[str, int, float, int]]` (window, threshold, pct, resets_at) not yet warned:
  only the highest crossed threshold per window, `.warned(window, threshold, resets_at)`
  (marks it and lower thresholds; persisted), `.still_hot(window, threshold, resets_at) -> bool`.
- `card(store, sticky: bool) -> dict` → `{"widget": "usage", "five_hour", "seven_day",
  "updated_at" (int epoch | None), "sticky"}`.
- `usage_line(store, now=None) -> str`: "Five hours: 81%, resets at 16:40. The week: 43%, resets
  Monday 09:00." / "The five-hour window has reset." / "No numbers yet: they come from Claude
  Code's status line, so open a session first." + " Those are from 25 minutes ago." when stale.
- `route(text, store, card_open: bool) -> str | None`: `"show"` / `"close"` / None.

- [ ] **Step 1: Failing tests:** a newer window replaces (different resets, later), an older
  window ignored, lower pct in the same window ignored, out-of-range pct ignored, the file
  survives a reload, a passed `resets_at` → pct None; `hot()` at 82 → (five_hour, 80); at 96 first
  → only 95; after `warned(.., 95, r)` nothing for 80 either; a new window → 80 again; reload keeps
  warned; `card()` fields; `usage_line` with stale data names the age.
  `route`: "show my usage", "how's my Claude usage?", "what's my claude usage", "Appy, show me my
  Claude usage please", "how much Claude have I got left" → show; "put it away", "close it",
  "hide the usage card" with the card open → close; "put it away" with it closed → None;
  "how's my usage of the printer" → None; "show my tasks" → None.
- [ ] **Step 2–4:** run, implement, run.
- [ ] **Step 5: Commit** `feat(claude): the plan usage store, its card and route`.

### Task 3: What Appy says

**Files:** Create `claude_news.py`; Test `tests/test_claude_news.py`

**Interfaces — Consumes:** Task 1 `Sessions`, `Session`; Task 2 `UsageStore.hot/warned/still_hot`.
**Produces:** `ClaudeNews(queue, mode, present, sessions, usage=None, looking=lambda s: False,
clock=time.monotonic, quiet_s=5.0)`:
`.changed(session, before)` (Sessions' on_change), `.usage_changed()`, `.tick()`, `.start()`,
`.stop()`, `.turn_started()`, `.turn_done()`, `.result(said)`, `.take_kept() -> str | None`,
`.hello_result(said)`, `.in_flight_hot() -> bool`. Constants `SETTLE_S = 5.0`, `MERGE_S = 3.0`,
`MERGE_MAX_S = 15.0`, `REPEAT_S = 600.0`, `FINISH_MIN_S = 60.0`, `HELLO_WAIT_S = 10.0`,
`IN_FLIGHT_S = 120.0`. `claude_turn(items, away: bool) -> str` (prompt, `[claude] …`),
`kept_line(items) -> str`.

- [ ] **Step 1: Failing tests** (fake clock, fake sessions/usage, a list as the queue):
  waiting → one turn after SETTLE_S naming the project, "permission"; answered meanwhile →
  nothing; two finishes 2 s apart → one turn naming both; a finish after 30 s → nothing; a
  finish he's looking at → nothing; in focus: waiting said, finished held until banter; out
  of the room: nothing, then back → after HELLO_WAIT_S one "while you were out" turn; with
  `take_kept()` called by a hello → that text, nothing else queued, `hello_result(False)` puts
  them back; `result(False)` puts a waiting line back and drops a finished one; said waiting
  still waiting at REPEAT_S → one more turn ("still"), never a third; a state change resets
  it; a hot reading → a turn with the pct and `in_flight_hot()` True; `result(True)` marks it
  warned; while queued and busy (turn_started) nothing goes out; the prompt never contains a
  payload's `message`.
- [ ] **Step 2–4:** run, implement, run.
- [ ] **Step 5: Commit** `feat(claude): what Appy says about Claude Code sessions and usage`.

### Task 4: The loopback server and `bin/appy-hook`

**Files:** Create `claude_server.py`, `bin/appy-hook`; Test `tests/test_claude_server.py`,
`tests/test_appy_hook.py`

**Interfaces — Produces:**
- `claude_server.PORT = 8004`; `guard(method, path, peer, host, origin, content_type) ->
  tuple[int, str] | None`; `serve(on_event, on_usage, host="127.0.0.1", port=PORT) ->
  ThreadingHTTPServer` (started on a daemon thread; `server.shutdown()` stops it).
  `POST /api/claude/event` → `on_event(dict)` → 200 `{"ok": true}`; ValueError → 400;
  `POST /api/claude/usage` → `on_usage(dict)`; body > 64 KB → 413; else 404.
- `bin/appy-hook event|statusline [--port N]` (`APPY_CLAUDE_PORT` too). Event payload:
  `hook_event_name, session_id, cwd, source, reason, notification_type, transcript_path` (str
  only) + `claude_pid`. Status line: posts `{"rate_limits", "session_id"}`, prints
  `"<folder> · <model> · 5h 42% ↻16:40 · 7d 13%"` (parts only when known; "Claude Code" alone).
  Functions for tests: `filter_event(d) -> dict`, `claude_pid(start: int, read=...) -> int | None`,
  `statusline_text(d) -> str`, `main(argv, stdin=..., stdout=...) -> int`.

- [ ] **Step 1: Failing tests:** guard: LAN peer 403, `Host: evil.com` 403, an Origin 403,
  text/plain 415; real server on port 0: event and usage reach their callbacks, bad JSON 400,
  ValueError 400, oversize 413, unknown path 404. Hook: `filter_event` drops `message`/`prompt`
  and non-strings; `claude_pid` walks a fake process table to the `claude` comm (and a `node`
  whose argv[1] basename is `claude`), None after 12 steps; `main(["event"])` with nothing
  listening exits 0, prints nothing, returns in < 2 s; against a test server posts the payload;
  `main(["statusline"])` prints the line (Appy down too); bad JSON on stdin → still exit 0.
- [ ] **Step 2–4:** run, implement, run.
- [ ] **Step 5: Commit** `feat(claude): appy-hook and the loopback endpoint`.

### Task 5: The usage card in appy-ui

**Files:** Modify `appy-ui/src/protocol.rs` (`Widget::Usage(UsageCard)`, `UsageWindow`,
`BackendEvent::UsageCardClose`, `ClientEvent::UsageCardClosed`), Create `appy-ui/src/usage.rs`,
Modify `card.rs` (`CardKind::Usage`, index 3), `state.rs` (`cards: [Option<Card>; 4]`,
`Card.sticky`), `ui.rs`, `tick.rs` (slot clear of the column and the desk card; sticky cards
don't expire), `events.rs`, `controls.rs` (click closes it and sends `usage_card_closed`),
`style.css`, `main.rs`; Python `ui_bridge.py` (`usage_card(card)`, `usage_card_close()`,
`on_usage_card_closed`), `tests/test_protocol.py`, `tests/test_ui_bridge.py`.

**Interfaces — Produces:** Rust `UsageCard { five_hour: Option<UsageWindow>, seven_day:
Option<UsageWindow>, updated_at: Option<i64>, sticky: bool }`, `UsageWindow { pct: Option<f64>,
resets_at: Option<i64> }`; pure helpers in `usage.rs`: `pct_text(Option<f64>) -> String`
("81%", "reset"), `reset_text(resets_at, now) -> String` ("resets 16:40" today, "resets Mon
09:00" otherwise, "" when None), `age_text(updated_at, now) -> Option<String>` ("updated 12 min
ago" past 10 min, hours past 90 min).

- [ ] **Step 1: Failing tests:** Rust parse of a full and a null-window usage widget,
  `usage_card_close`, `usage_card_closed` serialises; the three helpers. Python: `card()` keys ==
  Rust `UsageCard` fields; `UsageWindow` fields == the window dict keys; `usage_card_close` and
  `usage_card_closed` named in protocol.rs; `UiBridge.usage_card` keeps a sticky card for replay,
  not a non-sticky one; a `usage_card_closed` message calls the callback.
- [ ] **Step 2–4:** run `cargo test` and the Python tests, implement, run; `cargo build` clean.
- [ ] **Step 5: Commit** `feat(ui): the Claude usage card`.

### Task 6: Wiring, docs, dev scripts

**Files:** Modify `main.py`, `presence/hub.py` (`Hub.place() -> str | None`), `README.md`,
`PROTOCOL.md`, `CLAUDE.md`, `docs/whats-new-4.5.md`; Create `claude_watch.py` (`build(...)`),
`dev/check_claude_hooks.py`, `dev/claude_settings.py`; Test `tests/test_claude_wiring.py`.

**Interfaces — Produces:** `claude_watch.build(env, ui, tablet, presence, activity, mode, queue,
usage_path=None, port=None) -> ClaudeWatch | None` holding `sessions`, `usage`, `news` (None with
`APPY_CLAUDE_WATCH=0`), `server`, `.route(text) -> tuple[str, str] | None` (the ready-made line
and expression), `.card_closed()`, `.stop()`; `badge_text(n) -> str | None` ("1 Claude waiting",
"2 Claudes waiting"); `dev/claude_settings.py` prints a unified diff of the proposed
`~/.claude/settings.json` and never writes.

- [ ] **Step 1: Failing tests:** `"claude"` in `main.SELF_STARTED` and `TALK_ONLY`; main's source
  calls `watch.news.result(` and `hello_result(`; `badge_text`; `build` with a fake ui/tablet
  on port 0: a waiting event sets the badge, Stop clears it; a "show my usage" route with data
  shows a sticky card and returns the line; "put it away" closes it; `APPY_CLAUDE_WATCH=0` →
  `news` None, the route still works; `proposed_settings(current, hook_path, python)` keeps
  every other key, drops PostToolUse, points each hook and the statusLine at appy-hook.
- [ ] **Step 2–4:** run, implement, run both full suites.
- [ ] **Step 5:** README "Claude Code" section (what, env vars `APPY_CLAUDE_WATCH`,
  `APPY_CLAUDE_PORT`, data file, the exact settings JSON, the backup step), PROTOCOL.md rows,
  CLAUDE.md line, what's new under "PR 3". **Commit** `feat(claude): wired into the brain; docs`.

## As built (notes for review)

- Interface changes from the blocks above: `claude_usage.route(text, card_open)` (no store);
  `claude_watch.build(env, *, ui, tablet, presence, activity, mode, queue, usage_path, port,
  claude_root)` returns a `ClaudeWatch` with `sessions`, `usage`, `news`, `server`, `port`,
  `route(text, expression)`, `show_hot_card()`, `stop()` (no `card_closed()`: the bridge itself
  forgets the card on `usage_card_closed`); `claude_watch.looking_at(activity, presence)`.
  `UiBridge` gained `usage_card`, `usage_card_close`, `usage_card_open()` (an announced card
  counts as up for 14 s) and `on_usage_card_closed`, `clock`.
- The startup tool schemas measured 10,914 characters (~3.4k tokens) before the printer and
  strips, so no `usage_card` tool: the route is code with a ready-made line, run right after
  the tablet's route.
- The self-started turn prompt starts `[claude]`; lines name the project (and a non-main
  branch). Live on 12 Dec against the Mac's Gemma (reasoning off, prompt.txt): 0.8–1.4 s each,
  e.g. "Claude on appy-44 in the feat/proactivity branch is waiting for your permission.",
  "RobotArmControl finished its turn after fourteen minutes and appy-vision-claude wrapped up in
  six.", "While you were out, Claude finished its turn on RobotArmControl and is waiting for
  permission on appy-44."
- `dev/check_claude_hooks.py` ran end to end (real `appy-hook` subprocesses into a test
  endpoint): badge, needs-you, finished, hot card, show / put away, SessionEnd.
- Not verified: the overlay's usage card on screen (no display test allowed while Tudor's away;
  it builds and its helpers are unit-tested), the real hooks (settings.json is Tudor's to
  switch). (The transcript "answered" check noted here first was replaced in the review fixes.)
- `tests.test_agent.ContextSizeTests.test_preheat_racing_a_turn_keeps_the_turns_ratio` fails
  now and then on the base branch too (a timing race, not touched here).

## Review fixes

After merging `feat/vision-look` (its tablet merge and review fixes; the only conflict was
main's shutdown, where `activity.stop()` moved to the top of the `finally`), one commit each:

1. **A second wait in the same turn** (a second permission prompt, or a question after one) is a
   new wait: every waiting Notification resets `since`, reports a change, and the news makes a
   fresh line (the repeat counts from it).
2. **"Answered" comes from hooks, not the transcript.** The transcript-mtime check
   (`answered()`, `ANSWER_GRACE_S`, `claude_root`, the `transcript_path` field) is gone: it was
   wrong both ways. `PostToolUse` is hooked again (async; the spec's piece 3 notes why) and
   `appy-hook` sends it with `agent_id`. A PostToolUse of the waiting thread, or a prompt, Stop
   or StopFailure, moves the session to `running`; a background subagent's tool calls don't
   answer the main thread's prompt (Claude Code sets `agent_id` only inside a subagent; a wait
   that came from a subagent is answered by that subagent's PostToolUse). The 5 s settle stays.
   The "needs you" line is withdrawn wherever it is: pending, kept, taken by the hello (not kept
   again if the hello is dropped) or queued (`ClaudeNews.recheck()`, called by main just before
   a claude turn, rebuilds the prompt from the lines still true, or drops it). PostToolUse is
   handled in memory only: no repo lookups, no row made, no disk writes.
   Not done: "a newer child of the claude pid means answered". Background subagents in the same
   claude process start Bash shells (and the status line and other hooks are children too), so
   a new child doesn't say the waiting thread moved on. Residual case, documented in README and
   claude_news: a tool approved within the 5 s settle that runs longer than that (a long Bash
   command) is announced once.
3. **Running hot said once:** `usage_changed` also looks at the queued and hello lines, and a hot
   line whose window was already warned (`UsageStore.is_warned`, now public) is dropped.
4. **The endpoint:** no Content-Length → 411, a negative one → 400 (it used to read to EOF past
   BODY_MAX), and the handler times out after 5 s (`HANDLER_TIMEOUT_S`).
5. **Dead sessions:** a row whose claude pid no longer runs a claude (`/proc/<pid>/comm` is
   `claude` or `node`, so a reused pid doesn't count; rows without a pid can't be told and keep
   the 12 h stale rule) is left out of `needing()` and the news' relevance check, and
   `ClaudeWatch` prunes every 60 s (`PRUNE_S`) on its own thread (it runs with
   `APPY_CLAUDE_WATCH=0` too), telling each as "gone", which forgets its lines and redoes the
   badge. The prune every 200 events is gone.
6. **Usage routes:** an ask has to name Claude, "my usage", the plan usage or the card ("what's
   the limit?", "how's the usage", "check the limits", "what is my limit now" are the model's).
   "Close/hide/put away the usage (card)" works whenever the card is up; a bare "put it away",
   "close it/that", "hide this", "close the card" only within 2 minutes (`RECENT_S`) of the card
   coming up or being talked about (the "show" route or the hot card). `route(text, card_open,
   recent=False)`.
7. **Smaller ones:** `appy-hook` sends `entrypoint` (`CLAUDE_CODE_ENTRYPOINT`) and `sdk-*`
   sessions are ignored; Stop and StopFailure clear `turn_started` (a later Stop with no new
   prompt isn't a finished turn); warned windows match when their `resets_at` is within
   SAME_WINDOW_S (also `still_hot` and the news' held check); warned entries are checked for the
   `window:resets_at:threshold` shape on load (a bad one used to fail every usage post).

`tests.test_agent.ContextSizeTests.test_preheat_racing_a_turn_keeps_the_turns_ratio` still fails
now and then in the full suite (also on `feat/vision-look` alone; a 0.3 s join in the test).
