# Context Meter and 24k Window Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The compact ring shows how full the conversation is, using one steady count, and each compaction frees a real share of a 24k context.

**Architecture:** The agent keeps the server's `prompt_tokens` from the last request, plus the estimate of what it sent. Its count is that real number plus a scaled estimate of whatever changed since: added, deleted or pruned messages. The scale factor (real ÷ estimated) is learned from every request and from the startup preheat. The preheat also measures the fixed part (system prompt + tool schemas). The ring then shows the conversation only: (count − fixed) ÷ (`COMPACT_AT` − fixed). The defaults move to a 24k window that compacts at 16k with a bigger kept tail. Gemma on the Mac is reloaded at 24k to match.

**Tech Stack:** Python 3 (`agent.py`, `compaction.py`, `main.py`, unittest), Rust/GTK4 (`appy-ui/src/input.rs`), LM Studio `lms` CLI on the Mac mini.

**Spec:** the Background section below. It was decided in conversation with Tudor on 2026-12-08, and there is no separate spec doc.

## Background (the spec)

Measured on main at 5145de8 against the Mac's LM Studio:
- The ring jumps because it switches between two counts. `estimate_tokens` (`len(json)/3.2`) is about 22% high: the fixed part is estimated at 6024 tokens but really 4923. Startup and every compaction (`last_usage = None`) use the estimate, and later turns use the server count.
- The server count goes stale after the end-of-turn cleanup. `drop_stale_tool_exchanges` and `prune_old_tool_outputs` shrink the history after `last_usage` was measured. `_usage_messages` is a list position, so deleted messages also make it skip the final reply.
- Compaction frees little. The fixed part is about 52% of `COMPACT_AT` = 9500, `TAIL_BUDGET` = 2500 is kept as is, and a simulated auto-compaction freed 344 tokens (4% of the ring).
- Mac mini M4, 24 GB, GPU lock limit 20 GB. With Gemma loaded at 32k, reading a cold 30k prompt took 99 s and peaked at 20.2 GB with 10% free. Turns on a cached 28k history took 2.5–3 s and peaked at 18.8 GB. Tudor chose **24k**.

Tudor's choices: all three ring fixes, a bigger tail, and the 24k window. Compacting in the background is out of scope.

## Global Constraints

- New defaults: `CONTEXT_TOKENS = 24576`, `COMPACT_AT = 16000`, `TAIL_BUDGET = 3500` (`SUMMARY_MAX` stays 700).
- The scale factor `token_ratio` starts at 1.0 and is clamped to [0.5, 1.5].
- The UI protocol keeps its shape: `{"type":"context","tokens":int,"limit":int}`. Only the meaning changes: `tokens` is the conversation and `limit` is the room before auto-compaction.
- The system prompt stays byte-for-byte fixed within a run (KV cache). Nothing here may change `messages[0]` or the tool list.
- Don't merge before Task 4 has reloaded the Mac at 24k: `~/.local/bin/appy` updates itself to `origin/main` on every start, and prompts over 16k would fail on a 16k load.
- Run the Python tests from the worktree with `.venv/bin/python -m pytest tests -q`. Run the Rust tests from `appy-ui/` with `cargo test`.

## Review Focus

- A forced tool round sends only one tool's schema. The count must still include all the tools a normal request sends. Test in Task 1.
- A turn rolled back after an error deletes its messages. The count must return to what it was before that turn. Test in Task 1.
- The preheat answers after the first turn has already measured a ratio. It must not overwrite the ratio from a real conversation. Test in Task 2.
- If `COMPACT_AT` is at or below the fixed part (a huge memory core, or a tiny `COMPACT_AT` for testing), the ring must show full, without dividing by zero. Test in Task 2.
- If the server never sends usage, or the preheat fails, the ring must still move, using the unscaled estimate. Test in Task 2.

---

### Task 1: One count that follows every change to the history

**Files:**
- Modify: `agent.py` (`Agent.__init__` usage fields ~200-204, `context_tokens` ~245, `maybe_compact` ~356, `_stream_round` ~582-583 and ~638-640)
- Test: `tests/test_agent.py` (class with `test_usage_chunk_sets_context_tokens` ~740, `MaybeCompactTests` ~814)

**Interfaces:**
- Produces: `Agent.token_ratio: float` (real ÷ estimated, starts at 1.0, clamped to [0.5, 1.5]); `Agent.last_usage: int | None` (unchanged meaning); `Agent._sent_estimate: int` (`estimate_tokens(messages) + estimate_tokens(tools)` of the request that `last_usage` measured); `Agent.context_tokens() -> int`; module constants `RATIO_MIN = 0.5`, `RATIO_MAX = 1.5` in `agent.py`.
- `_usage_messages` is removed.

- [ ] **Step 1: Write the failing tests** in `tests/test_agent.py`, beside the usage tests:

```python
def test_ratio_is_learned_from_the_server(self):
    agent, client, _, _ = make_agent([[text_chunk("Hi."), usage_chunk(1, 5)]])
    sent = None
    def responder(kwargs):  # answer with 80% of what the agent's own estimate says it sent
        nonlocal sent
        sent = estimate_tokens(kwargs["messages"]) + estimate_tokens(kwargs["tools"])
        return iter([text_chunk("Hi."), usage_chunk(round(sent * 0.8), 5)])
    client.responder = responder
    run_quietly(agent, "hi")
    self.assertAlmostEqual(agent.token_ratio, 0.8, places=2)

def test_count_drops_when_the_history_shrinks(self):
    agent, _, _, _ = make_agent([[text_chunk("Hi."), usage_chunk(9000, 5)]])
    prefill(agent, 2)
    run_quietly(agent, "hi")
    before = agent.context_tokens()
    removed = estimate_tokens(agent.messages[1:3])
    del agent.messages[1:3]
    self.assertEqual(before - agent.context_tokens(), round(agent.token_ratio * removed))

def test_stale_tool_exchange_is_not_counted_after_the_turn(self):
    # get_weather is a stale tool: its big result leaves the history once the turn is over
    agent, _, _, _ = make_agent(
        [[tool_chunk(0, "c1", "get_weather", "{}"), usage_chunk(5000, 5)],
         [text_chunk("Sunny."), usage_chunk(8000, 5)]],
        run_tool=lambda name, args: "w" * 6000,
        stale_tools=frozenset({"get_weather"}),
    )
    run_quietly(agent, "weather?")
    self.assertLess(agent.context_tokens(), 8000)

def test_forced_round_still_counts_every_tool(self):
    # A forced request carries one schema; the next normal request sends them all
    agent, client, _, _ = make_agent([[text_chunk("Hi."), usage_chunk(3000, 5)]])
    run_quietly(agent, "hi", force="get_weather")  # forced round answered with text only
    self.assertEqual(len(client.calls[-1]["tools"]), 1)
    self.assertGreater(agent.context_tokens() - agent.last_usage,
                       estimate_tokens(agent.tools) // 2)

def test_rolled_back_turn_leaves_the_count_as_it_was(self):
    agent, _, _, _ = make_agent([[text_chunk("Hi."), usage_chunk(5000, 5)],
                                 [usage_chunk(5200, 0), ConnectionError("down")]])
    run_quietly(agent, "hi")
    before = agent.context_tokens()
    run_quietly(agent, "again")
    self.assertEqual(agent.context_tokens(), before)
```

If a forced round answered with text is retried or held back in a way that sends a second request, script one more stream for it. The point is that the last request carried one schema. For the rollback test, the failing stream must raise after its usage chunk. Use `stalled([usage_chunk(5200, 0)], ConnectionError("down"))` from `tests/fakes.py`.

Update the existing tests that pin the old arithmetic:
- `test_usage_chunk_sets_context_tokens`: expect `9000 + round(agent.token_ratio * estimate_tokens([{"role": "assistant", "content": "Hi."}]))`.
- `test_maybe_compact_over_threshold`: replace `assertIsNone(agent.last_usage)` with `self.assertLess(agent.context_tokens(), 9500)`.
- `test_context_is_reported_after_each_turn_and_compaction`: same change for the first assertion. Task 2 changes it again.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_agent.py -q -k "ratio or shrinks or stale_tool_exchange_is_not or forced_round_still or rolled_back_turn_leaves"`
Expected: FAIL (`token_ratio` doesn't exist, and the counts are off)

- [ ] **Step 3: Implement it in `agent.py`**

- At each request in `_stream_round`, compute `pending = estimate_tokens(self.messages) + estimate_tokens(tools)`, using the tools actually sent. Don't reset `last_usage` here.
- When a usage chunk arrives: `self.last_usage = usage.prompt_tokens`, `self._sent_estimate = pending`, and `self.token_ratio = clamp(usage.prompt_tokens / pending, RATIO_MIN, RATIO_MAX)` (skip the ratio when `pending` is 0).
- `context_tokens()`: with a `last_usage`, return `last_usage + round(token_ratio * (estimate_tokens(self.messages) + estimate_tokens(self.tools) - _sent_estimate))`. Without one, return `round(token_ratio * (estimate_tokens(self.messages) + estimate_tokens(self.tools)))`.
- `maybe_compact` no longer sets `last_usage = None`: the difference already covers the folded history.
- Update the docstring and the comment at the usage fields to explain the scheme in two lines.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest tests -q`
Expected: all pass

- [ ] **Step 5: Commit**

```bash
git add agent.py tests/test_agent.py
git commit -m "fix: one context count that follows pruning, dropped tool calls and compaction"
```

### Task 2: Measure the fixed part at startup, ring shows the conversation only

**Files:**
- Modify: `agent.py` (`preheat` ~232, `report_context` ~252, new `fixed_tokens` / `conversation_tokens`)
- Modify: `tests/fakes.py` (`completion` gets an optional usage)
- Modify: `appy-ui/src/input.rs:340-345` (tooltip copy) and its test at ~518
- Modify: `PROTOCOL.md:26`, `dev/mock_backend.py:339-344`
- Test: `tests/test_agent.py`, `appy-ui/src/input.rs` tests

**Interfaces:**
- Consumes: `Agent.token_ratio`, `Agent.last_usage`, `Agent.context_tokens()` from Task 1.
- Produces: `Agent.base_tokens: int | None` (the server's count for system prompt + tools, from the preheat); `Agent.fixed_tokens() -> int`; `Agent.conversation_tokens() -> int`; `report_context()` sends `ui.context(conversation_tokens(), max(1, compact_at - fixed_tokens()))`; `completion(text: str, prompt_tokens: int | None = None)` in `tests/fakes.py` (adds `usage=SimpleNamespace(prompt_tokens=..., completion_tokens=1)` when given).

- [ ] **Step 1: Write the failing tests**

```python
def test_preheat_measures_the_fixed_part(self):
    agent, client, _, ui = make_agent([], compact_at=16000)
    sent = estimate_tokens([agent.messages[0], {"role": "user", "content": "."}]) + estimate_tokens(agent.tools)
    client.scripts = [completion("", prompt_tokens=round(sent * 0.8))]
    agent.preheat()
    self.assertEqual(agent.base_tokens, round(sent * 0.8))
    self.assertAlmostEqual(agent.token_ratio, 0.8, places=2)
    self.assertEqual(ui.contexts[-1], (0, 16000 - agent.base_tokens))

def test_preheat_keeps_a_ratio_measured_in_conversation(self):
    # a turn answered at 0.8 of the estimate (responder as in Task 1's ratio test), then a
    # late preheat whose count would give 1.2: the turn's ratio stays
    ...same responder setup, run_quietly(agent, "hi")...
    client.responder = None
    client.scripts = [completion("", prompt_tokens=round(1.2 * preheat_estimate))]
    agent.preheat()
    self.assertAlmostEqual(agent.token_ratio, 0.8, places=2)

def test_failed_preheat_falls_back_to_the_estimate(self):
    agent, _, _, ui = make_agent([ConnectionError("down")], compact_at=16000)
    agent.preheat()
    self.assertIsNone(agent.base_tokens)
    fixed = estimate_tokens(agent.messages[:1]) + estimate_tokens(agent.tools)
    agent.report_context()
    self.assertEqual(ui.contexts[-1], (0, 16000 - fixed))

def test_ring_counts_only_the_conversation(self):
    agent, _, _, ui = make_agent([completion("", prompt_tokens=4000),
                                  [text_chunk("Hi."), usage_chunk(4600, 5)]])
    agent.preheat()
    run_quietly(agent, "hi")
    self.assertEqual(ui.contexts[-1][0], agent.context_tokens() - 4000)

def test_ring_is_full_when_the_fixed_part_exceeds_compact_at(self):
    agent, _, _, ui = make_agent([], compact_at=10)
    agent.report_context()
    self.assertEqual(ui.contexts[-1][1], 1)
```

Update `test_context_is_reported_after_each_turn_and_compaction`. After the turn, assert `ui.contexts[-1] == (agent.conversation_tokens(), 9500 - agent.fixed_tokens())`. After compaction, assert the conversation figure dropped below the one before.

In `input.rs`, update the tooltip test to expect `"Conversation 64% full. Click to compact it"`.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_agent.py -q -k "preheat or ring_" && (cd appy-ui && cargo test ring_)`
Expected: FAIL

- [ ] **Step 3: Implement it**

- `preheat()`: read `response.usage.prompt_tokens` when present and set `base_tokens`. If `last_usage is None` (no turn measured yet), also set `token_ratio` from it, with the same clamp. Then call `report_context()`. Exceptions stay swallowed, as now. `report_context` already guards itself, and `ui.context` is safe from the preheat thread, because `UiBridge.emit` hands off to its own loop.
- `fixed_tokens()` returns `base_tokens` if set, otherwise `round(token_ratio * (estimate_tokens(messages[:1]) + estimate_tokens(tools)))`. `conversation_tokens()` returns `max(0, context_tokens() - fixed_tokens())`.
- `ring_tooltip` copy: `"Conversation {}% full. Click to compact it"`.
- `PROTOCOL.md` context row: `tokens` is the conversation's size, without the system prompt and tool schemas. `limit` is the room it has before it's compacted automatically (`COMPACT_AT` minus that fixed part). Keep the rest of the row.
- `dev/mock_backend.py`: rename `MOCK_COMPACT_AT` to `MOCK_CONTEXT_LIMIT = 11000` and start its tokens at 0.

- [ ] **Step 4: Run both suites**

Run: `.venv/bin/python -m pytest tests -q && (cd appy-ui && cargo test)`
Expected: all pass, including the protocol drift test

- [ ] **Step 5: Commit**

```bash
git add agent.py tests/fakes.py tests/test_agent.py appy-ui/src/input.rs PROTOCOL.md dev/mock_backend.py
git commit -m "feat(ui): the compact ring shows the conversation only, measured at startup"
```

### Task 3: 24k defaults and a bigger kept tail

**Files:**
- Modify: `compaction.py:14-20`, `main.py:466-469`, `README.md:77-80`
- Test: `tests/test_agent.py` (`MaybeCompactTests`)

**Interfaces:**
- Consumes: `Agent.conversation_tokens()` from Task 2.
- Produces: the defaults `COMPACT_AT = 16000`, `CONTEXT_TOKENS = 24576` and `TAIL_BUDGET = 3500`, in `compaction.py` and as `main.py`'s env fallbacks.

- [ ] **Step 1: Write the failing tests**

```python
def test_defaults_leave_room_for_a_turn(self):
    from agent import REASONING_HEADROOM, REPLY_MAX_TOKENS
    self.assertEqual((compaction.COMPACT_AT, compaction.CONTEXT_TOKENS, compaction.TAIL_BUDGET),
                     (16000, 24576, 3500))
    # compaction point + a reply with thinking + ~2k of user message and tool results
    self.assertLessEqual(compaction.COMPACT_AT + REPLY_MAX_TOKENS + REASONING_HEADROOM + 2000,
                         compaction.CONTEXT_TOKENS)

def test_compaction_frees_at_least_half_the_conversation(self):
    # same responder as test_long_conversation_stays_bounded, but the agent built with defaults
    # run turns until maybe_compact() returns True; record conversation_tokens() just before it
    self.assertLessEqual(after, before / 2)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_agent.py -q -k "defaults_leave or frees_at_least"`
Expected: FAIL (the defaults are still 9500 / 16384 / 2500)

- [ ] **Step 3: Change the defaults**

- Change the defaults in `compaction.py` and the env fallbacks in `main.py` (`"16000"`, `"3500"`, `"24576"`).
- `README.md`: give the new default, and add one sentence: `CONTEXT_TOKENS` must match the context length the model is loaded with in LM Studio (the Mac's `~/start-mind.sh`).

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest tests -q`
Expected: all pass

- [ ] **Step 5: Commit**

```bash
git add compaction.py main.py README.md tests/test_agent.py
git commit -m "feat: 24k context, compact at 16k, keep a 3.5k tail"
```

### Task 4: Reload the Mac at 24k, check its memory, try it in the app, open the PR

No code. Each step changes something on the Mac or checks it live.

- [ ] **Step 1: Make the 24k load survive a reboot.** On `macmini`: `sed -i.bak-20261208 's/--context-length 16384/--context-length 24576/' ~/start-mind.sh`, then `grep context-length ~/start-mind.sh`.
Expected: `lms load google/gemma-4-26b-a4b --context-length 24576 --identifier gemma`

- [ ] **Step 2: Reload now.** `lms unload gemma && lms load google/gemma-4-26b-a4b --context-length 24576 --identifier gemma -y && lms ps`
Expected: `CONTEXT 24576`. The current Appy (16k settings) keeps working on it unchanged.

- [ ] **Step 3: Check memory at the worst case.** While sampling once a second on the Mac (wired memory from `vm_stat`, `sysctl vm.swapusage`, free % from `memory_pressure -Q`), send one uncached ~20k-token prompt with `max_tokens` 8 from the laptop.
Expected: peak wired ≤ 20.0 GB, lowest free ≥ 12%, swap grows < 100 MB, and it takes ≤ 70 s. If it fails, stop: put `start-mind.sh` back from the `.bak` file, reload at 16k, and report to Tudor.

- [ ] **Step 4: Try it in the app.** Run the worktree's Appy, with a second overlay if the main one is busy (see the test-overlay memory note). Then:
  - Hover the ring at startup. Expected: about 0%.
  - Send "hi". Expected: the tooltip goes up a little.
  - Ask about the weather. Expected: it goes up a little, with no jump up that falls back on the next turn.
  - Click the ring. Expected: it drops close to empty.

- [ ] **Step 5: Push and open the PR** against `main`. The body lists Background's measurements and says the Mac is already at 24k. Don't merge: Tudor merges.
