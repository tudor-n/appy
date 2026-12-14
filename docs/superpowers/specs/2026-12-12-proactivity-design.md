# Appy 4.4: proactivity (design)

Brainstormed with Tudor on 2026-12-12. **Tudor's** marks what he said or decided; everything else
is **my call** and can be corrected.

## Why

Tudor wants Appy to feel more alive. Everything Appy says on his own today is triggered by Tudor
moving around the room: the hello and bye, place remarks, "back at the desk", break nudges and
printer news. What started this was a line from the 12 Dec session. Tudor came back to the desk,
the music was off, and Appy said *"The silence is a bit much, sir. Should I get some music
going…?"* (session `2026-12-12_120404`, seq 128–133). Tudor liked it because it reacted to
something real and the offer followed from it. 4.4 makes that kind of moment common, and adds a
second system that keeps track of loose ends the way a partner would, not a secretary.

## Goals

1. **Version and startup.** Appy always knows his version. The first start on a new version, he
   mentions what's new, once. Every start gets a greeting; the start count comes up rarely.
2. **Spoken timed reminders.** "Remind me at 3pm" is actually said at 3pm.
3. **Conversation openers.** Appy starts conversations in quiet moments, about the room, things
   that just changed, memory, and project journals and notes.
4. **Loose-end questions.** Appy asks about unresolved tasks, bugs, ideas and journal threads, and
   Tudor's answer updates the desk.

One PR each, in that order (agreed). Each PR's what's-new entry is how Appy announces it.

## Non-goals

- GitHub or PR awareness ("a PR merged on Dummy") as an opener event: it needs GitHub access from
  the laptop. Left for later (my call).
- Changing the existing hello on return, bye, place remarks, break nudge or printer news, except
  where this doc says so.
- A new spoken settings dial ("be quieter today"). Backing off when ignored covers it for now.

## Anti-goals (a failure even if it works)

- **Sounding scripted:** lines at fixed times, the same shape of line twice in a row, repeated
  openings ("Back to the desk?", QA 2026-12-09).
- **A secretary:** reading out lists, or telling Tudor things as if he hadn't said them before
  (Tudor). Loose ends are questions between partners: *"Did you ever sort out Fifi drifting to
  the side, or is that still on the list?"*
- **Nagging:** asking about the same thing again soon, or carrying on after being ignored.
- **Making things up:** every line rests on one real thing the code handed over (same rule as
  greeting seeds and remark angles).

## Constraints

- Runs on Gemma via LM Studio on the Mac mini (24k context). The prompt stays fixed after startup
  (KV cache): anything new reaches the model as a turn or a hint, not a prompt edit.
- Startup context budget is ~2.9k tokens, mostly tool schemas. Avoid new tools where an existing
  one or code can do the job.
- Proactive lines are self-started turns (`main.SELF_STARTED`) and follow the existing rules:
  dropped if Tudor spoke after they were queued, or if they waited more than 30 s. Timed
  reminders are the exception: never dropped, they wait behind his turn (4 Dec draft).
- **Banter mode only**, except timed reminders, which are also spoken in focus mode, as one
  short line (**Tudor**, 12 Dec; this changes the 4 Dec "never in focus mode" rule for reminders
  he set himself).
- Only while Tudor is in the room (presence). With the cameras off he's treated as present, as
  today.
- Fixes go in code, not prompt wording (QA 9 Dec lesson).

## Approaches (for 3 and 4)

- **A. Extend the presence system. Picked by Tudor.** Openers are a new kind of line in
  `presence/remarks.py`'s scheduler, alongside remarks, "back" lines and breaks. They share its
  spacing, offers, yes-means-all, angle rotation and stale-drop handling. Code picks the topic
  from material gathered in the background (the `greeting_seeds.py` pattern). Loose ends come
  from a background pass on the Mac (the consolidator pattern) that keeps a list of open threads.
  The talking model only ever gets one real topic.
- B. Revive the 4 Dec `feat/proactive` branch. It predates the camera presence rewrite (it used
  the screen lock), so most of it would be rewritten. Only its ideas are kept.
- C. Give the model the room state and all open threads every so often, and let it choose what
  to say or stay quiet. Least code, but a "say nothing" reply needs new streaming handling, and
  Gemma choosing freely repeats itself (the QA's "Back to the desk?" problem).

---

## PR 1: version and startup (`jv4.4.0`)

**Version source.** A `VERSION` file at the repo root (`jv4.4.0`; the "jv" prefix is intentional,
Jarvis version) and a `WHATS_NEW.md` with one section per version: a few plain lines each,
written for Appy to retell. Every release PR bumps both. A test checks that `WHATS_NEW.md` has a
section for the current `VERSION`.

**Always known.** The version goes into the system prompt at startup: one line, "You are Appy,
version jv4.4.0." Asked "what version are you on?", he answers from it with no desk call. Today
his version only lives on a desk spec line (`Version  jv4.3.3`), which caused the 11 Dec failures
(`tools.py` ~2007). My call: keep the desk spec line but stop routing version questions to it.
Whether the desk line is written automatically is left to the builder.

**Greeting on every start (Tudor).** Each start queues a greeting turn right away, without
waiting for the cameras. It keeps today's style, one real thing from memory or journals through
`greeting_seeds` (**Tudor**: "I actually enjoy the current greetings"). The camera's first
sighting of the day stops greeting (`first_today` in `presence/places.py`): the first sighting
after a start already gives nothing (`away` is None), so removing `first_today` from
`hello_turn` is the change. A hello when he comes back into the room stays as it is.

**Start count.** `~/.local/share/appy/starts.json` keeps `{date, count, announced_version}`.
Every start of the main process counts. (The launcher updates *before* starting, so an update
never adds a start, and there is no auto-respawn.) The count goes into the greeting only:
- starts 1–2: never;
- from the 3rd: sometimes, about one in three, a bit more likely as it climbs (**Tudor**: "quite
  rare, and only when a number gets high enough"; the odds are my call).

**Whose starts count (my call).** Only runs of the launcher's checkout (`~/dev/appy-main` on
`main`) count as starts and can use up the announcement. Dev runs (`~/dev/appy`, worktrees,
test overlays) neither count nor announce, so testing a PR branch doesn't spend the news before
the merged version reaches the launcher. The builder picks how to tell them apart (the launcher
can pass an env var).

**What's new, once.** If `VERSION` is **newer** than `announced_version` (not just different, so
running an older checkout never re-announces), the greeting also carries
that version's `WHATS_NEW.md` section, and Appy tells it in his own words. If several versions
were skipped, it covers all of them, briefly. `announced_version` is saved only once the greeting
was actually said (the same "said" report main.py already gets back for self-started turns).
After that it's old news. If the count line is also due, the two combine: *"Third start today…
ah, that explains it: I've got new features."*

**Focus mode at start:** the greeting is still said (he just started Appy; it's not an
interruption). My call.

## PR 2: spoken timed reminders

Start from `feat/alarms` (`alarms.py`, 4 Dec, never merged), rebased onto main:
- Reads the desk agenda every 30 s. A reminder whose `remind` time has come is queued as an
  `alarm` turn. Date-only reminders are due from 09:00.
- Each fires once per remind time (`alarms.json`), so a restart doesn't repeat it and a pushed
  reminder fires again.
- Never dropped as stale; it waits behind his turn.
- **Change: spoken in focus mode too**, one short line (Tudor). Still only while he's in the room.
  The due ones wait while he's out and are said together when he's back.
- `APPY_ALARMS=0` turns it off.
- Ticking a reminder off stays Tudor's job.

## PR 3: conversation openers

**Two kinds of line (agreed):**

1. **Event lines** react to something that just happened. They can come mid-conversation, after
   the existing short pause (`quiet_s`, 30 s), like the 12 Dec line that came 38 s after Appy's
   previous reply (Tudor liked that). Events:
   - he settled back at a place (exists: "back", remarks);
   - the music stopped and stayed off (new; ~10 min after the last track, from `player`);
   - a print finished or failed (exists: printer news);
   - it's suddenly late (first quiet moment after 21:00 and after 00:00);
   - Dummy or the USB ports have been on and idle for a long time (new, my call: an hour).
2. **Openers** need no event. They come after a **random** quiet stretch, while he's in the room.
   What breaks the quiet (my call): any speech the ear hears, so Appy never cuts into a phone
   call or a visitor. **But while music is playing**, the ear hears lyrics, so then only Tudor's
   accepted turns (and Appy's own replies) count. Appy's self-started lines don't reset the
   stretch; they start the growing gap below. Starting range 4–15 min (Tudor: "randomize the time… so it
   doesn't feel scripted"; he first suggested 10). After each opener the next range grows by a
   random factor (roughly ×1.5–2.5), so a long quiet afternoon doesn't get a line every few
   minutes. Anything Tudor says resets it to the starting range.

**What an opener is about.** Each opener is one topic picked by code, from these kinds:
- **room:** what's on or off right now and what it could do. Silence becomes a music offer; the
  lights; the USB ports, with what's plugged in (Dummy's tablet charger, the magnifying glass
  light: Tudor). Uses the existing offers, yes-means-all, and `Offers.plan` limits.
- **moment:** a journal win or event, recalled. *"Remember that edge run on Fifi? Good thing she
  didn't fall like the first time!"* (Tudor's example).
- **follow-up:** asks how something turned out, with no desk write. *"How's the hot glue holding
  up on the modules?"* (Tudor's example). Built from a journal or note line that describes a fix
  or a change.
- **idea:** Appy's own opinion on a note or spec line. *"That old Samsung tablet Dummy's interface
  is using is holding up for now, but I was thinking we could upgrade in the future. What do you
  think, sir?"* (Tudor's example).
- **memory:** something from long-term memory (core facts, notes index), as greeting seeds use.
- **loose end:** from PR 4, once it exists.

The kind rotates: every kind that has material gets a turn before any comes back, and never the
same kind twice in a row (the `Angles` pattern in `presence/turns.py`). Each topic has a
cooldown (`greeting_seeds.COOLDOWN_S`, ~3 days, my call), shared with the greeting seeds so the
greeting and an opener don't both bring up the same thing. Nothing worth saying: no opener.

**Topic gathering.** A background gatherer like `greeting_seeds` reads the desk (journals, notes,
specs, tasks), memory and room state. Seeds already sort journal lines into wins and to-dos with
regexes. Telling a "follow-up" line from an "idea" line may need more than that. The builder
picks between regexes and a small classification step in the PR 4 pass on the Mac.

**USB knowledge.** The strip only knows "usb" as one switch. Add what's plugged in to its
`location` line in `~/nedis-strip/config.toml` (Tudor's file; tell him the exact line to add):
`"all USB ports (one switch): Dummy's tablet charger and the magnifying glass light"`. Room offers
use it, at the workbench and the desk, worded as charging the tablet or turning on the magnifier
light. The workbench offers are "powering up Dummy" and "powering up the USB ports" (each only
while it's off, since 14 Dec); the USB ports' things are added to the second, at the workbench
and the desk alike.

**Backing off (agreed).** An opener or event line Tudor doesn't answer within `REPLY_S` (180 s)
counts as ignored. After two ignored in a row, Appy says one dry line, *"Alright, you're in no
mood for conversation."* (Tudor), in his own words. Then no openers and no **new** event lines
(music stopped, late, idle devices) for an hour, or until Tudor speaks to him first (my call). A
no to an offer keeps working as today (`decline_s`). An answered line resets the ignored count.

**Scope of backing off (my call):** only the lines 4.4 adds count toward "ignored" and go quiet.
The existing hello, bye, place remarks, "back" lines, break nudge and printer news are untouched:
they don't count, and they're never silenced (a failed print must always be said). Backing-off
state lives beside `Remarks`, not inside `Remarks.result()`.

**Without cameras (my call):** openers and the new event lines run only when the cameras do,
like place remarks today (`hub.remarks` exists only in `presence._start`, ticked by the camera
watcher). No cameras, or a blind laptop camera, means none of them. That keeps approach A as
designed. The cameras are normally on, so this costs little.

**Prompt shape.** Like `remark_turn`: one fact or topic, one angle, the offer rules, "one short,
spoken line". A question is allowed for follow-ups, ideas and loose ends.

**Off switch.** `APPY_OPENERS=0`, or focus mode.

## PR 4: loose-end questions

**What counts (Tudor):** unresolved tasks; feature ideas, bugs and "need to look into" items in
notes; journal lines left unresolved. Examples from the live desk (12 Dec):
- Fifi journal, 6 Dec: "Tends to drive a bit to the side; need to look into a software fix."
  Nothing later says it was fixed.
- Fifi journal, 8 Dec: "Fifi fell off the table… diagnostic and desk test run planned."
- Dummy task t-9c5e "Look into Dummy's hearing and glare issues" is open, while the 12 Dec journal
  says "Glare issues are mostly resolved". That's a likely-done item worth asking about.

**Finding them: a pass on the Mac.** Nothing marks a journal line as open or resolved, so Gemma
has to judge. A new job beside the consolidator (`appy_memory/`) reads each project's tasks,
notes and journal and keeps `threads.json` in the desk repo: one entry per open thread, with a
stable id (hash of project + source line), project, source (task id, or file + line), the line,
date, and a status of `open` or `maybe_done` (with the later line that suggests it). It runs when
the desk changes (debounced) and at most every few hours otherwise. New endpoint:
`GET /desk/threads`. Open tasks come straight from the desk; the model only judges
notes and journal lines, plus "maybe done" for tasks.

**Asking.** A loose end is one opener kind (PR 3), so it follows the same timing, rotation and
backing off. Each thread is asked about at most once every few days (my call: 3). Where it fits,
the place matters: Dummy's threads come up at the workbench, others anywhere. The prompt hands
Appy the thread and its date and asks for one question in his voice that can close it, no list,
no "reminder:" tone. `maybe_done` threads are asked as "did that sort itself out?".

**The answer updates the desk (agreed):**
- "fixed it" / "done": a task is ticked off (existing desk item tool); a journal or note thread
  gets a short journal line ("Drift to the side fixed"), so the next pass sees it resolved.
- "not yet" / "still on the list": nothing written; the thread waits its cooldown.
- "drop it" / "forget it": a task is removed; a journal or note thread is marked dismissed in
  `threads.json` and never asked again.
- Anything else is a normal conversation.

Preferably no new tool: the model uses the existing desk tools, with a hint carrying the thread's
source. Code records the asked/answered/dismissed state, as `presence.remarks.Offers` does for
offers. The builder decides whether "dismissed" needs a tool or can be read from the reply in
code (as `is_decline` does).

**Off switch.** Part of `APPY_OPENERS`; `APPY_THREADS=0` turns off only the Mac pass.

## Checking it

Each PR gets unit tests and a live check like `dev/check_presence.py`: real Gemma, lines judged
on distinctness, staying on the topic given, no lists, no made-up facts. Openers also get a
simulated afternoon (the 9 Dec harness pattern): counts of lines per hour, repeated kinds, and
how many times backing off kicked in.

## Left to the builder

- "Idle" for Dummy and the USB ports: the strip meters only the whole strip, so likely "on for an
  hour and he hasn't been at the workbench".
- Queue the start greeting once startup has finished, so the 30 s stale limit doesn't drop it.
- Exact timing numbers beyond those above, and where they live (`presence/remarks.Timings`).
- How event detection hooks into `player`, the power strip and the clock.
- Regexes versus Mac classification for topic kinds.
- Whether the desk's `Version` spec line is written automatically from `VERSION`.
- The format of `threads.json` and the Mac job's schedule.
- How the self-started sources are named (`proactive` exists in `SELF_STARTED`, unused).
