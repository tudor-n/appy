# Appy knows what's finished: design

Status: approved by Tudor 23 Dec 2026 (approach B, the 30-day rest), with a full comparison with
and without the changes at the end. Nothing is built yet.

## Why

Appy talks about finished things as if they were still coming: the smart board he runs on, his own
proactivity, repairs made weeks ago. Tudor wants him to know what he has, where he runs and what
state the projects are in.

A search of all 141 session logs (27 Nov to 23 Dec) gave 49 such mistakes and 11 correct replies to
keep. That dataset is private and stays out of this public repo:
`~/.local/share/appy/datasets/stale-status/`.

| Cause | What happens now |
|---|---|
| Openers trust old lines | `presence/topics.py` picks notes, specs and journal lines by regex. Nothing asks whether a later line, or a release, settled them. |
| Releases are invisible | A feature idea in the desk is never compared with `WHATS_NEW.md`. |
| Answers are forgotten | A topic comes back after 3 days (`COOLDOWN_S`), whatever Tudor answered. |
| Journal news stays in the journal | The consolidator drops a fact already filed with `desk_add`, so an older memory line that it contradicts stays. |
| Wrong page read | `desk read` without `part` returns the spec, and the model took it for the journal. |
| No picture of himself | The system prompt has his version, but not where he runs or what works without a tool. |

## Goals

- He doesn't present a built thing as an idea, or a solved problem as open.
- He doesn't ask again what Tudor answered lately.
- He knows the newest journal news of each project from the first turn.
- He knows where he's running, on the workstation and as the lite one.

Not goals: telling where a sound comes from, new opener kinds, fewer openers, a new project tracker
for Tudor to maintain.

It has failed if he stops asking about things that really are open, or starts reciting his features.

## Approaches

**A. Prompt only.** Add his features and "check whether it's done" to the prompt. Cheapest, but an
opener is told about one line and never sees the entry that settled it. It also goes stale.

**B. Settle topics before they're picked, and give him current state. (Recommended)** The Mac
already reads each project's notes and journal when idle, to find loose ends (`appy_memory/threads.py`).
It also marks what's settled, with releases as evidence. Costs some idle model time and one more
Mac deploy.

**C. A status on every desk line** (idea, building, live, dropped). The most exact, but Tudor would
have to maintain it or the model guess it at filing time, and the old lines need migrating.

## Fix 1: current state reaches him

**Desk read.** In `DeskView._run`, a `read` without `part`:
- uses the part named in Tudor's message of this turn (journal, notes, tasks, spec), if it names
  exactly one;
- otherwise still returns the spec, plus a line saying this is only the spec and the journal, notes
  and tasks are separate.

A part the model did give is never changed.

**Latest news in the prompt.** `projects_block` gets, under each project, its newest journal entries:
at most 2, from the last 14 days, 160 characters each, without `spec:` lines. This is what covers a
message that doesn't name the project ("her Pico"): notes and specs attach only when it's named, so
a corrected memory note alone would not have helped. It's built at start, as the block is now, so
the prompt cache holds. Lite gets it from the same function.

**Memory correction.** What was filed in a project's *journal* corrects the memory note with that
project's slug. Code takes it from the conversation, since the routing model leaves out what's already
in the desk; a journal fact it does name for another note counts too. New facts go through the rewrite as today; then a separate,
small model call gets the note and the news and names the lines that are no longer true, each with
its new wording or to be removed. Code makes those edits: only on a line copied exactly, at most two
per piece of news, never adding a line and never touching another one. An edit it can't use is
skipped, and a correction that keeps failing is left out, so it never costs the new facts. So memory
doesn't become a second journal. Specs, tasks, reminders and notes are dropped as today. Tudor still
reviews every change.

## Fix 2: openers check first

**Settled lines.** The idle pass in `threads.py` gets a third question, asked on its own like the
other two: which note and journal lines does a later line, or a release, show as built, fixed or
replaced? The answer must copy both the line and its evidence exactly; anything else is ignored.
Each pair then gets a small call of its own, and counts only if the later line did all of what the
first is about, or makes it untrue. The result is saved with the threads and served with them.

**Releases as evidence.** At start, if the version changed, the laptop sends `WHATS_NEW.md` to a new
endpoint on the memory service. The pass adds it to the `appy` and `smart-board` projects only. The
service keeps the newest version it was sent, so an older laptop checkout can't undo it.
It keeps the notes whole; the model reads the newest part, and what an older release settled stays settled.

**What each opener does with a settled line:**

| Kind | Settled line |
|---|---|
| `idea`, `loose_end` | not picked |
| `follow_up` | not picked. A line that itself reports the fix isn't settled, so it still is |
| `moment` | still picked: it's a memory |
| greeting seed | not picked |

With the Mac away or no pass yet, openers work as they do now.

**Spec lines** reach the model as "how it is today, already in place", unless the line itself says
it's planned.

**Answered topics.** When Tudor replies within 3 minutes of an opener and that turn calls no tool
except the desk's, the topic rests for 30 days instead of 3. A command or silence isn't an answer.
A loose end that is still open comes back after the 30 days.

## Fix 3: he knows himself

A new `self_block.py` builds one block for the system prompt from what's switched on at start, next
to the version line. Lite builds its own from its own parts. About 150 words, for example:

> [You, right now]
> You run in several places at once: your voice, hearing and overlay on Tudor's workstation, your
> brain on his Mac mini, and the lab board on the 60" TV, where you're live too. The lab board, the
> hub, the smart board and the dashboard are the same thing. It's built and in use.
> Without being asked, you see where Tudor is in the lab through the cameras, start conversations,
> say reminders when they're due, and tell him about prints and Claude Code sessions. He can also
> write to you by hand on the board.
> When the workstation is off, a lite you takes over on the board.
> These are finished. Never call them plans. Don't list them unless he asks.

- A part that is off isn't mentioned.
- Tools aren't listed: their own descriptions cover them.
- A test checks every line against its switch, for both Appys.

`prompt.txt` is gitignored, so Tudor changes this line by hand. The replacement keeps the ban on
invented senses:

> You have no body: never claim a song is stuck in your head, that you're tired, cold or hungry, or
> that you smelled something. You do see through the lab's cameras and his screen, but only say you
> saw something when a tool or a note this turn told you.

## Testing

Unit tests for each piece, then one comparison of Appy with and without the changes: same model, same
settings, same moments, the desk and memory rebuilt from their git history as they were then. The
comparison is built first and run on today's code before anything changes.

**Four versions:** today's code, then fix 1, fixes 1+3, and all three. That shows what each fix adds.

| Part | What | Measures |
|---|---|---|
| Openers | the 28 opener and greeting mistakes | could the topic still be picked; if so, is the line right |
| Replies | the 21 reply mistakes, 5 runs each | share of right replies |
| Correct rows | the 11 correct replies | still correct, and really open topics still picked |
| New questions | 24 written before any fix, never used for tuning: himself, project state, things really open, small talk | share of right replies |
| Memory | the logs from 14 Dec on, replayed through both consolidators | stale lines corrected, none wrongly changed or added |
| Everyday use | the repo's existing live checks (openers, desk, memory, startup, printer, strips) | passes, with and without |
| Cost | the same requests | system prompt tokens, time to first token |

**Grading** is blind: each reply is judged against the row's truth by a grader that isn't told which
version wrote it. Tudor gets every reply whose verdict changed, side by side, and has the last word.
A mistake that today's code doesn't repeat in 5 runs is reported apart, not counted as fixed.

**Targets**, all three fixes against today's code:
- at least 24 of 28 openers not picked, or right
- at least 15 of 21 replies right in 4 of 5 runs
- none of the 11 correct rows lost
- new questions: better overall, and the ones about open things and small talk no worse
- everyday checks: no check that passed before fails in 2 of 3 runs
- first token at most 10% slower

The result is a report in the private dataset folder, with the misses listed. The scripts are in the
repo; the data, replies and report never are.

Limits: the logs hold no system prompt, tool calls are missing from the saved history, and memory
and desk are rebuilt by date. The labels are Claude's until Tudor has checked them.

## Order

The comparison and its first run on today's code, then three PRs, each useful alone, then the full
comparison:

1. **Fix 1.** Laptop, plus a Mac deploy for the memory correction.
2. **Fix 3.** Laptop only. Moved ahead of fix 2 because it's small and covers most smart board cases.
3. **Fix 2.** Laptop and Mac; the largest.

After PR 1, Tudor reviews a one-off correction of the memory notes that are already stale
(`smart-board`, `fifi`). Version numbers are agreed with him for each PR.

## Left to the builder

The settled question's exact wording and the endpoint's name.
