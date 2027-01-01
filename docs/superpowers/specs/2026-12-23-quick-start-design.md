# Quick start: Appy's first word without the 20-second read

Status: approved by Tudor 24 Dec 2026. The bigger cache turned out not to be possible (part 2), so the
warm-up carries that case, as the design foresaw. Nothing is built yet.

## Why

After a launch the first reply often waits about 20 s while the Mac reads Appy's whole prompt
(about 7,100 tokens). Tudor wants that gone, and wants it bulletproof: after a version bump, a
memory change, a busy evening or a Mac restart too.

## What was measured (23 Dec 2026)

- The Mac reuses a prompt only up to the first difference. The model's template puts the tools after
  the system text, so memory, version and projects sit in front of them. Launches right after
  another often reused only 1,500-2,300 tokens.
- Test with a 5,200-token copy, twice: version changed, today's order 9.6 s, new order 0.7 s. Start
  of the memory part changed, new order 2.0 s. Nothing cached 13.8-13.9 s either way.
- Other launches found nothing cached. The cache is on disk, limited to 5.3 GB and full. In nearly
  all of those launches, 3-14 GB had been written since the prompt was last used.
- The cache is emptied when the model unloads, so a restart always starts from nothing.

## Goals

1. First word of the first turn within 3 s in at least 19 of 20 launches, whatever changed in memory,
   version or projects, and after the Mac has been busy or restarted (once the warm-up has run).
2. Appy answers as well as before: checked with the with/without comparison.
3. If any part fails, Appy starts as he does today. Never worse.

Not goals: normal replies (about 0.8 s to the first word), speech to text, the voice.

## Approaches

- A, reorder only: fixes changes, not a full cache or a restart.
- B, A plus a bigger cache: also fixes busy days, not a restart.
- **C, B plus the warm-up: Tudor's choice.** More code, covers restarts too.

## Design

### 1. Fixed part first, changing part after the tools

- System message: `prompt.txt`, the "what you are" block and the memory rules. Then the tools, in a
  fixed order, with those that depend on what's running (cameras, robots) last.
- The facts: memory, note index, version, projects. They go in one message after the tools, marked
  as background and not something Tudor said, with a one-word reply after it.
- The agent keeps the facts apart from the chat history and adds them when it sends a request. So
  summaries, trimming, handover and the logs never see, fold or lose them.
- The lite Appy uses the same order.
- `APPY_FACTS_LAST=0` brings today's order back.

### 2. Bigger cache on the Mac: not possible

Checked 24 Dec: `omlxPromptCacheMaxSizeGiB` belongs to another engine. The one that runs Gemma sets
its own limit after the first request: room for one full context (24,576 tokens, 5.16 GB), whatever
the settings say. A longer context length would raise it, but also lets requests use more GPU memory,
which has crashed the model before; and the engine's own files aren't ours to edit. So the setting
stays as it is and the model isn't reloaded.

What this means for the warm-up: the fixed part takes about 1.4 GB of the 5.16. Each turn of Appy's
keeps it fresh, so only other work pushes it out, and that's when the warm-up puts it back.

### 3. Warm-up on the Mac

- After his own start-up read, Appy sends the memory service the fixed part only: system message and
  tools. No memory text, so something forgotten can't live on in it. One copy, replaced each time.
- The service sends it to the model with a one-token answer:
  - after a memory or loose-ends pass;
  - when the model has been loaded again or the Mac restarted (checked every minute);
  - otherwise every 30 minutes, which costs under a second when it's still cached.
- It never gets in the way: not within 2 minutes of a turn, never two at once, and it's dropped at
  once when Appy pings that he's starting. Appy sends that ping first thing.
- Any failure is logged and tried again later. Appy never waits for it.

### 4. Seeing that it works

Each launch logs the wait for the first word, and a short fingerprint of the fixed part and of the
facts. A slow launch then says which one changed.

## What stays slow

The first launch after an update that changes the tools or `prompt.txt`, about 20 s once: the Mac
hasn't seen the new text yet. Also a launch within about 20 s of the model loading.

## Testing

- Unit tests: the fixed part is byte-for-byte the same across memory, version and project changes;
  the facts survive summaries, trimming and handover; the warm-up yields, retries and never overlaps.
- On the Mac: 20 launches' worth of requests, with memory changed, version changed, 6 GB of other
  work in between, and one model reload.
- The stale-status comparison, today's order against the new one: no part worse beyond chance. Plus
  the everyday checks, 3 runs each.
- A week of real launches from the log.

## Order

1. Reorder, then the comparison. If he answers worse, stop and tell Tudor.
2. Warm-up, then the launch tests.

Built on top of the three stale-status branches, since they change the same prompt.
