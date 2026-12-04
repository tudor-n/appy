# Appy 4.2, PR 1: the desk (tasks, reminders, notes, project specs and journal)

**Status:** design, brainstormed with Tudor on 2026-12-03. First of four PRs for Appy 4.2.

## Intent

Tudor wants Appy to act as his project manager, project journal and calendar, as ATLAS
(`/mnt/data/ATLAS`) tried to, but simpler, and running on the Mac mini's local model instead of
a Claude subscription. ATLAS's log stops on 2026-11-14; Appy takes over the role, but nothing is
imported from ATLAS (Tudor: "no need").

He says what he wants in plain words ("remind me to call the dentist Friday at 10", "Dummy's
wrist servo is an MG996R now", "note for Fifi: try the bigger wheels"). Appy files it right
away into a folder of Markdown files on the Mac, kept separate from long-term memory. Asked
"what do I need to look into?" or "show my tasks", Appy brings up a card listing what's open,
ordered by deadline and then priority, and Tudor clicks an item to mark it done.

**Why it isn't memory.** Memory is what Appy remembers about Tudor: a summary that gets rewritten
and approved in the panel. Project notes are a project's own exact record: specs, version
numbers and milestones, with dates. Appy looks up the exact state of a project there instead of
relying on what he remembers.

**Success:** Tudor files things by voice or text in one sentence and Appy gets the kind, project
and date right most of the time. When he doesn't, the fix is one click (Undo) or one sentence.
"What do I need to look into?" gets the right few things in the right order. "What's the wrist
servo on Dummy?" is answered from Dummy's spec, word for word.

## The 4.2 roadmap (for context; only PR 1 is designed here)

1. **The desk (this doc):** tasks, reminders, notes, project spec and journal, the card, the agenda.
2. **Presence:** Appy can tell whether Tudor is at the desk, greets him when he arrives, says bye
   when he leaves, and doesn't talk while he's away. Brainstormed separately.
3. **Alarms:** Appy says due reminders out loud while Tudor is at the desk. Banter mode only.
4. **Proactivity** (may ship with 3): now and then Appy searches memory and projects and starts a
   conversation. Banter mode only, never focus mode.

The "alarm" is only ever Appy speaking while he runs on the laptop. Nothing reaches Tudor when
Appy is off (Tudor's decision). So PR 1 stores reminder times but doesn't act on them.

## Goals, non-goals, anti-goals

- **Goals:** file tasks, reminders, notes, spec lines and journal entries by voice or text; a list
  card with click-to-done; an agenda ordered by deadline, then priority; search and read of a
  project's files by the model; every change in git, with undo.
- **Non-goals (PR 1):** speaking reminders when they come due (PR 3); presence (PR 2);
  proactivity (PR 4); recurring reminders; a phone, the tablet, or Google Calendar; importing from
  ATLAS; a browser or editor UI for the files; editing the files by hand while the service runs
  (it's allowed but not designed for: see Builder notes).
- **Anti-goals:** the desk leaking into long-term memory, or memory facts copied into the desk
  (two stores that disagree); the model writing files directly (it calls a tool and code writes);
  more than two new tool schemas in every request; anything that needs Claude or the internet.

## Constraints (checked in the code, 2026-12-03)

- **Two machines.** The Mac mini is on 24/7 and runs LM Studio (`google/gemma-4-26b-a4b`, 16k
  context) and the memory service (`appy_memory/server.py`, FastAPI, Bearer token, deployed by
  `appy_memory/deploy/deploy.sh` under launchd). Appy runs on the laptop only while started.
- **Tool budget.** Every schema goes out with every request. There are 13 tools today
  (`tools.py` `TOOL_MAP`). The desk adds exactly two.
- **The system prompt is byte-for-byte fixed within a run** (KV cache; `Agent.preheat`). Anything
  that changes mid-run goes in tool results, not the prompt.
- **Gemma skips tool calls** and claims to have done things ("I've saved it", "skipped!"). That
  was seen live for memory, mode and music, and fixed with forced calls (`tools.forced_call`).
  The desk needs the same for unmistakable phrasings.
- **The turn stamp has no date.** `tools.turn_stamp` gives `[10:32 PM · BANTER]`. To place "Friday
  at 10", the model needs today's weekday and date.
- **Cards today** (`appy-ui/src/card.rs`) are 104 px squares that fly back into Appy after ~14 s
  or on a click. A clickable list needs a different, taller card that stays up.
- **The consolidator reads session logs**, including tool calls (`appy_memory/transcript.py`).
  Without a rule, it would also learn things that were just filed to the desk ("Tudor has to call
  the dentist") and propose them for memory.

## Approaches considered

**Filing (Tudor picked A):**
- **A. Appy files it during the conversation (chosen).** The live model fills in the tool call:
  kind, project, date, priority, text. The service only checks it and writes it. One round trip,
  the result shows within a second, and it never competes with the live chat for the Mac's GPU.
  The cost is that filing is only as good as Gemma's tool call in the middle of a chat, so
  mistakes are fixed after the fact (the Undo on the pill, or one sentence).
- **B. ATLAS-style: save the raw words, then a separate run on the Mac files them.** It uses a
  filing-only prompt, but it's slower ("filing…" while waiting), competes for the GPU (see the
  consolidator OOM), and is more code. ATLAS felt slow. Rejected.
- **C. Files on the laptop.** No 24/7 home, and it goes against "our personal server". Rejected.

**Calls Claude made, which Tudor accepted:**
- The desk is served by the **existing memory service** process on the Mac (one deploy, one
  token), under its own routes, with its **own folder and its own git repo**.
- Appy files right away; there is **no approval step** like ATLAS's ✓. A pill confirms each change
  and has Undo.
- A **project is created** the first time Tudor names one Appy doesn't know.
- **Two tools**, not one per feature.
- Each project has a **spec** (current state, updated in place), a **journal** (dated,
  append-only), **notes** and **tasks**.
- From now on the memory consolidator **leaves project specs to the desk**, and memory keeps only
  a pointer ("Dummy's specs live in its project notes").

## Design

### Storage: `DESK_DIR` on the Mac (default `~/appy-desk`), its own local git repo

```
appy-desk/
  general/                     # things that belong to no project
    tasks.md
    notes.md
  projects/<slug>/             # slug: [a-z0-9-]+, checked in code
    tasks.md
    spec.md
    journal.md
    notes.md
  log/YYYY-MM.md               # raw: every add, verbatim, append-only, never rewritten
  _projects.md                 # generated: slug | title | open items | last change
```

Files are created on first write. Each project's files start with `# <Title>`. Every change is one
commit whose subject is `desk: <what>` and whose body names the session id (same pattern as
`appy_memory/gitrepo.py`; reuse that class with a `desk: ` prefix).

**tasks.md**: one item per line, parsed and written only by code:

```
- [ ] Order two more servos · due 2026-12-05 · prio high · id t-3f2a
- [ ] Call the dentist · remind 2026-12-05 10:00 · id r-91c0
- [x] Reprint the wrist sleeve · prio normal · id t-77b1 · done 2026-12-03
```

- **Kinds:** a *task* has an optional `due` (a date, or a date and time). A *reminder* has a
  `remind` date and time (PR 3 speaks it). ATLAS's separate "deadline" kind is folded into a task
  with a due date. Ids start with `t-` or `r-`.
- `prio` is `high`, `normal` (the default, left off the line) or `low`. Appy picks it from how
  Tudor said it ("urgent", "whenever"), and Tudor can change it.
- Done items stay, ticked, with their date. The card and the agenda show open items only.

**spec.md**: the current state, as one list of `Key: value` bullets, one fact per line
(changed 2026-12-04 after Tudor's first test: Gemma made up section names, so there are no
sections; an older file's `## ` sections are still read, and new lines go above them):

```
# Dummy
- Wrist servo: MG996R
- Controller: ESP32-S3
- Version: v0.9
```

Several facts in one `desk_add` (one per line of `text`, or `a: 1; b: 2`) become several lines
in one commit.

Filing a spec line whose key already exists (case-insensitive) in that project **replaces** it,
and the service writes the change to the journal by itself (`2026-12-03 · spec: Wrist servo MG90S
→ MG996R`). That way the spec stays "how it is now" and the history isn't lost. A spec line
without a colon is appended as-is.

**journal.md**: `## YYYY-MM-DD` headings, newest at the bottom, with bullet entries. Milestones,
version bumps, "what happened today". Append-only from the tools.

**notes.md**: dated bullets (`- 2026-12-03 · try the bigger wheels`). Ideas, things to know, things
that are neither a task nor a spec.

**log/YYYY-MM.md**: for every add, Tudor's own words for that turn (taken by code from the
turn's user message, not from the model) plus what was filed and where. If Appy files something
wrong, the original words are still there.

### Service: routes in `appy_memory/server.py`, logic in a new `appy_memory/desk.py`

All routes are behind the same Bearer token, with their own lock (the desk never blocks memory
writes, and the other way round). Proposed routes (the builder may adjust them):

| Route | Does |
|---|---|
| `POST /desk/add` | `{kind, text, project?, due?, remind?, prio?, section?, said, session}` → writes, commits, and returns the filed line, its file, any project created, and the commit |
| `GET /desk/agenda?project=` | open items, sorted (below) |
| `GET /desk/search?q=&project=` | matching lines across tasks, spec, journal and notes: file, date, line; capped |
| `GET /desk/read?project=&part=` | one part (`spec`, `journal`, `notes`, `tasks`), capped; the journal is newest first |
| `POST /desk/item/{id}` | `{action: done, undone, change, delete, …fields}` |
| `POST /desk/undo` | `{expect}`: revert the newest desk commit (the same guard as memory undo) |
| `GET /desk/projects` | the project list, for the system prompt at startup |

**Agenda order:** (1) overdue, and reminders/due items for today; (2) due in the next 7 days,
soonest first; (3) everything else by priority (high, normal, low), then by due date, then
oldest first. Code does the sorting, so it's stable and testable. Appy reads the result and talks
about the top few in his own words.

**Caps:** results the model sees stay under ~1,500 tokens (≈4,800 chars). Search returns at most
~15 lines. A read returns the whole part when it fits, otherwise the newest entries (journal,
notes) or the first sections (spec) plus "N more lines, search to find them".

### Laptop: two tools, `desk_add` and `desk` (`tools.py`, plus `desk_client.py` or a class in `memory_client.py`)

Both are only sent when `MEMORY_URL` is set, like the memory tools.

- **`desk_add(kind, text, project?, due?, remind?, prio?)`** (no `section` since 2026-12-04), where kind is one of
  `task`, `reminder`, `note`, `spec`, `journal`. The description tells the model that dates are
  ISO (`2026-12-05` or `2026-12-05 10:00`), worked out from the turn stamp. `project` is a slug
  from the projects list, or a new one; leave it out for general. `said` is filled in by code.
- **`desk(action, project?, query?, part?, id?, …)`**, where action is one of `agenda`, `projects`,
  `open` (project, part?), `close`, `search`, `read`, `done`, `change` (due, remind, prio, text, project), `delete`.

Tool results are short JSON for the model. Results that come with a UI event:
- **add, done, change, delete** → a `desk_committed` pill in the chat, like `memory_committed`
  ("Filed under Dummy · due Fri 10:00", "Marked done: Order servos") with **Undo**. Reuse the
  memory pill's code and its grouping; the Undo sends `desk_undo`.
- **agenda** → opens the **desk card** (below), filtered to the project when one was asked for
  (or switches an open card to that list). **projects** → the card's projects view. **open** →
  the card's project view for that project, on the asked part (spec by default). The model gets
  a short result (counts, last change), not the whole text, to keep the context small; it already
  has the spec through attachment and reads more with `read`. **close** → closes the card,
  whatever view it shows.

**The projects list** goes into the system prompt once, at startup, as a short
`[Projects]` line: slugs and titles only. A project made mid-run reaches the model in the tool
result ("created project `fifi-v2`"), so the prompt doesn't change.

**Turn stamp with the date:** `[Thu 3 Dec · 10:32 PM · BANTER]`. Update
`streaming.py`'s echoed-stamp stripping (it matches the old shape) and its tests.

**Forced calls** (same machinery as memory, music and mode), only for unmistakable requests at
the start of a message:
- "remind me to/about …" → `desk_add`, and the model fills in the rest.
  Today, "remember to buy milk" is deliberately not a memory call (`tools.py`); it becomes a desk
  reminder/task.
- "add (a) task …", "add … to my to-do(s)/list", "put … on my list" → `desk_add` task.
- "show my tasks/to-dos/list", "what do I need to (look into|do)", "what's on my plate/list"
  → `desk` agenda.
- "close/hide the list/tasks/to-dos/card/projects", "put it away" while the card is open → `desk` close.
- "bring up / show / open (the|my) projects" → `desk` projects.
- "bring up / show / open <project>" (and "<project>'s spec/journal/notes/tasks"), only when
  <project> matches a known project's slug or title → `desk` open, with the part pinned when
  named. "Bring up Dummy" opens Dummy's card; "bring up the weather" is untouched.
The builder writes the regexes. As with the others, they need tests with both matching and
non-matching sentences. Only the tool is forced, never the kind: the model picks `task` or
`reminder` (see below).

**Reminders without a time (Claude's call).** "Remind me Friday to …" is a reminder for that
day with no time. It sorts under that day in the agenda, and PR 3 will bring it up the first
time Tudor is at the desk that day. "Remind me to call the dentist" (no date at all) is filed as
a task with no due date, and Appy says so ("no time given, I put it on your list"). The service
accepts `remind` as a date or a date and time.

**"Remember that …" about a project (Claude's call).** `_REMEMBER_FACT` forces `memory_remember`
today. When the fact names a known project (its slug or title words, the same matching
`note_attach.py` uses), the forced call becomes `desk_add` instead, with the kind left to the
model. Otherwise it's still forced to memory, so the 29 Nov fix stays in place.

**Prompt:** a short section in `prompt.txt` (Tudor's local, gitignored file, so the PR includes
the text for him to paste) covering the difference between memory and the desk; that project
facts and specs go to the desk, facts about Tudor go to memory; that he checks a project's spec
before answering a spec question; and that he never says something is filed without calling the
tool.

### Overlay: the desk card (`appy-ui`): to-do, projects, project

A new card kind, taller than the weather and music cards, beside Appy:

```
┌─ TO DO ─────────────── 5 ┐
│ ○ Call the dentist   10:00│  ← reminder today (accent)
│ ○ Order 2 servos   Fri !  │  ← due Fri, high prio
│ ○ Reprint wrist sleeve    │
│ ○ Networks homework  Mon  │
│ ○ Try bigger wheels  fifi │
│                  + 2 more │
└───────────────────────────┘
```

- Up to ~6 rows. Each row shows the text, then a due/remind label, a `!` for high priority, and
  the project name when the list is mixed. Overdue labels are in the warning colour.
- **Clicking a row** ticks it (struck through, then it fades out). The overlay sends
  `desk_done {id}`, and the backend calls the service, sends the pill and re-sends the card.
  Clicking a struck row before it fades undoes the click (`desk_undone`).
- **Opened and closed by asking (Tudor's decision).** It stays open until Tudor asks Appy to
  close it: no timeout, and a click outside doesn't close it. While it's open, it updates in place
  after every add, done, change or undo. The open/closed state lives in the backend (it's
  replayed to an overlay that reconnects), so the model can be told "the list is open" in tool
  results.
**Projects and project views (Tudor's addition).** The same card has three views, and only one is
shown at a time (Claude's call: one card that switches is simpler than stacked cards, and
"close it" is never ambiguous):

```
"bring up the projects"            "bring up dummy"
┌─ PROJECTS ──────────────── 4 ┐   ┌─ DUMMY ─────────────────────────┐
│ Dummy       3 open  · today  │   │ SPEC  tasks  journal  notes     │
│ Appy        5 open  · 2d     │   │ Hardware                        │
│ Fifi        1 open  · 1w     │   │  Wrist servo   MG996R           │
│ Workbench   —       · 3w     │   │  Controller    ESP32-S3         │
└──────────────────────────────┘   │ Software                        │
   click a row → that project       │  Version       v0.9             │
                                    │                       ▾ scroll  │
                                    └─────────────────────────────────┘
```

- **Projects view:** every project with its open item count and when it last changed, most
  recently changed first. Clicking a row opens that project.
- **Project view:** a row of tabs (spec, tasks, journal, notes). Clicking a tab or asking
  ("show Dummy's journal") switches it. The body scrolls. Spec is shown by section as `key  value`.
  Journal is newest first. Notes are dated. Tasks are the same rows as the to-do view, and clicking
  one ticks it. Read-only apart from ticking tasks: changes go through Appy.
- **Agenda view:** the to-do list above. It's wider than the to-do sketch where needed; the
  builder sizes the project view to fit spec lines (about 320 px wide and up to ~420 px tall,
  scrolling past that).
- The card carries the view in its messages, and the open/closed state plus the current view are
  replayed on reconnect.
- Its look follows the existing card and memory panel style (same colours, fonts, pop-in/out).
  Tudor reviews the look when the build runs.

### Protocol additions (`PROTOCOL.md`, `protocol.rs`, the drift test)

- Backend → UI: `widget` kind `desk` with `view` (`agenda`, `projects`, `project`) and that
  view's fields: agenda `title`, `items: [{id, text, label, prio, overdue, project}]`, `more`;
  projects `projects: [{slug, title, open, changed}]`; project `slug`, `title`, `part`, and that
  part's content (spec `sections: [{name, lines: [{key, value}]}]`, journal `days: [{date,
  entries}]`, notes `lines: [{date, text}]`, tasks as agenda `items`); `desk_committed` (the same shape as `memory_committed`); `desk_card_close`; `desk_error`.
- UI → backend: `desk_done {id}`, `desk_undone {id}`, `desk_undo {commits?}`,
  `desk_open {slug, part?}` (a click on a project row or a tab).

### Keeping memory and the desk apart

**The split (Tudor's decision):** Appy should work like a person. Memory holds what he
*remembers* about a project, and he can bring it up to talk about it: ideas, plans, why something
was decided, how Tudor feels about it, what the project is for. For architecture, numbers, part
numbers, versions, tasks and dates, he **looks it up** in the project notes, and memory doesn't
keep those.

- **Consolidator:** `ROUTE_PROMPT`'s project line (today: "design, parts, numbers, names, ideas,
  plans, decisions and status") becomes ideas, plans, decisions and the reasons for them, what a
  project is and is for, and how Tudor feels about it. It says outright that specs, part numbers,
  measurements, versions, tasks, reminders and dates are not memory facts. A code check as well:
  lines in the window that match a `desk_add` tool call's text are dropped before routing. A
  passing spec that the live model didn't file is lost from memory by design. Tudor says "add that
  to Dummy's spec". Add `dev/check_consolidator.py` cases: an idea is still learned, and a spec
  line and a filed task are not.
- **Looking it up, not guessing (Claude's call).** Gemma often doesn't open a note before
  answering, which is why `note_attach.py` exists. So when a message names a project, the brain
  attaches that project's `spec.md` the same way: capped at ~600 tokens, once per conversation,
  and again after the spec changes. The journal, notes and tasks are not attached; the model
  searches or reads them with `desk`. The prompt rule: answer questions about numbers, specs,
  architecture and tasks from the project notes, never from memory.
- **Existing memory notes (Tudor's decision):** a one-off migration when PR 1 ships. A script
  (`dev/migrate_specs.py`) reads `dummy-tech`, `appy-tech`, `fifi` and `workbench-prints`. It
  drafts each project's `spec.md` (projects `dummy`, `appy`, `fifi`, `workbench`) with the
  exact facts, and drafts what's left in each memory note: the loose facts plus one pointer line
  ("Dummy's specs live in its project notes"). It writes nothing until Tudor has read the drafts
  and said yes. Then the specs go in through the desk service and the memory notes through the
  memory service (both committed, so both can be undone). Projects for those four exist from day
  one, so the `[Projects]` line isn't empty.
- `memory_remember`'s description gets one clause: "not for tasks, reminders or project specs:
  use desk_add".

### Errors

The Mac being unreachable means Appy can't think either, so there's no offline queue. A desk call
that fails returns an error to the model ("the desk is unreachable") and a `desk_error` notice
pill. Bad input (an unparseable date, a bad slug, an unknown id) gets a 4xx with a message the
model can act on ("due must be YYYY-MM-DD[ HH:MM]").

### Version

The UI label becomes `AI assistant v4.2.0` when PR 1 merges. The `jv4.1.3` line in core memory is
updated through the memory service when it ships (Tudor approves it, like the cleanup on
2026-12-03).

## Testing

- **Service:** unit tests for parsing and writing each file kind (round-trip), spec replace and the
  journal entry it adds, agenda order (overdue, today, 7 days, prio), search and read caps, slug
  checks, undo with `expect`, and that the raw log is never rewritten.
- **Laptop:** tool dispatch and errors, forced-call regexes (matches and non-matches), the turn
  stamp and stripping the echoed stamp, the protocol drift test.
- **Overlay:** `cargo test` for the card model (row labels, overflow, click → event).
- **Live check** (like `dev/check_consolidator.py`): `dev/check_desk.py` replays ~20 real
  phrasings against Gemma on the Mac with the real tool schemas and the stamp, and scores kind,
  project, date and prio. The goal is ≥ 17/20 before merging. Phrasings include "remind me
  Friday at 10 to call the dentist", "Dummy's wrist servo is an MG996R now", "Appy is on 4.2",
  "note for Fifi: …", "I need to finish the networks homework by Monday, it's urgent", "what
  do I need to look into?", "bring up the projects", "show me Dummy's journal" and "close it".

## Decisions from the builder check (2026-12-03)

- **Existing memory project notes:** migrate once, with Tudor's review (see "Keeping memory and the
  desk apart").
- **What memory still learns about projects:** the loose things (ideas, plans, reasons,
  feelings). The exact things are looked up in the project notes (Tudor: "like a human").
- **Reminders without a time** and **"remember that …" about a project:** Claude's calls, under
  Forced calls.

## Left to the builder

The exact tool and route names and fields; the regexes; the card's pixel layout within the
existing style; how the backend shares the pill code between memory and desk; parsing details
(ids, spacing). Hand edits to the files while the service runs are allowed: the service re-reads
each file on every call and keeps lines it can't parse untouched.
