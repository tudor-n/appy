# Appy 4.2, PRs 2–4: presence, alarms, proactivity (draft, not yet approved)

Written 2026-12-04 overnight while Tudor slept. He asked for these to be started "as best as
you can without my input", to brainstorm what's missing and finish them the next day. Every
choice below is **my call** unless it's marked as Tudor's. The **open questions** at the end of
each part are his to answer. Each PR is its own branch, stacked: `feat/presence` on `feat/desk`,
`feat/alarms` on `feat/presence`, `feat/proactive` on `feat/alarms`.

**Tudor's decisions (2026-12-03):**
- The order is desk → presence → alarms → proactivity.
- Presence: Appy knows whether Tudor is at the desk, greets him when he arrives, says bye when
  he leaves, and stays silent while he's away.
- Alarms: Appy speaks due reminders, only while it's running and Tudor is present.
- Proactivity: Appy starts conversations from memory or projects.
- Alarms and proactivity work in banter mode only, never in focus mode.

**Shared by all three:** each is a turn Appy starts on its own. main.py queues it in the turn
queue like typed text, as `(source, prompt, time queued)`, with source `presence`, `alarm` or
`proactive`.
- It's a real turn in the history, so later turns have its context.
- It's logged with its source and never forces a tool.
- A presence or proactive turn is dropped if Tudor spoke after it was queued, or if it waited
  more than 30 s. An alarm is never dropped: it waits behind his turn.
- The Mac's transcript shows these turns without their prompt ("Appy spoke up on its own"),
  so the consolidator learns nothing from text Tudor never said. This only takes effect after
  a Mac deploy.

## PR 2: Presence (`feat/presence`)

> **Superseded** by `2026-12-04-presence-design.md` (cameras, places, face recognition), which
> Tudor approved on 2026-12-04. The screen lock below is deleted (Tudor, 2026-12-04).

**Signal (my call):** the screen lock. KDE locks the screen after a few idle minutes, and Tudor
locks it himself when he leaves, so locked means away and unlocked means back.
`presence.ScreenLockWatcher` follows `org.freedesktop.ScreenSaver.ActiveChanged` on the
session bus (with jeepney, which Riff already uses) and reads `GetActive` when it connects.

What I checked on his machine:
- Lock state works.
- `GetSessionIdleTime` says "not supported on this platform" (Wayland).
- logind's `IdleHint` is never set.

Hearing his voice also means he's here.

**Behaviour:**
- **Startup:** present, unless the screen is locked.
- **Lock (he left):** in banter mode Appy says a short bye. It doesn't if a turn ended less
  than a minute ago, so locking right after asking something doesn't get a goodbye on top of
  the answer. While he's away, Appy doesn't speak on its own: alarms and openers wait. The
  overlay doesn't change, since the locked screen hides it anyway.
- **Unlock (he's back):** after 10 or more minutes away, in banter mode, Appy welcomes him back
  with a short turn that knows how long he was gone and the time of day. Shorter breaks and
  focus mode get no greeting. If he comes back by talking (his voice is heard while the screen
  is still locked), there's no greeting, because his own turn is next.
- **Off switch:** `APPY_PRESENCE=0`.

**Built:**
- `presence.py` and the main.py wiring.
- `dev/check_presence.py` (live, 9/9). Greetings lean on "coffee" there, because the check
  has no conversation history; in real use the history gives Appy something more specific.

**Open questions:**
1. Webcam presence. If he sits reading without touching anything, the screen locks and Appy
   thinks he's gone. Worth a later PR, together with the inbox webcam idea?
2. Thresholds. Is 10 minutes away right for a greeting? Should the bye come on every lock, or
   only for long breaks and the evening?
3. Focus mode: stay quiet (as built), or still say hi?

## PR 3: Alarms (`feat/alarms`)

**Source:** the desk's reminders from PR 1. `remind` is either `YYYY-MM-DD HH:MM` or a date.
Every 30 s the laptop reads `/desk/agenda` (cheap, and it already exists) and checks which
reminders are due. A task's due date is not an alarm.

**Behaviour (my calls):**
- **How it's said:** Appy speaks a due reminder as a model turn that gets the reminder's text,
  its project and how late it is, so it sounds like Appy ("Better get on that call to the
  dentist"). The prompt says not to call it missed unless it's from an earlier day; without
  that, Gemma said "you missed the dentist" a minute after the reminder was due.
- **When:** only while Appy is running, Tudor is present (PR 2) and the mode is banter. In
  focus mode or while he's away, due reminders wait, and are all said in one turn later.
- **Date-only reminders** are due from 09:00.
- **Once per remind time:** what fired is kept in `~/.local/share/appy/alarms.json` (id → the
  remind time it fired at). A restart doesn't repeat a reminder, and a pushed reminder fires
  again at its new time.
- **Ticking off** stays Tudor's job; Appy reminds him once.
- **Off switch:** `APPY_ALARMS=0`.

**Built:**
- `alarms.py` and the main.py wiring.
- `dev/check_presence.py` covers alarm turns (live, 6/6).

**Open questions:**
1. Focus mode: should a reminder he set himself be an exception (a quiet pill without speech)?
2. Snooze or nag: repeat after N minutes until it's ticked off, or is once enough?
3. Date-only reminders: due at 09:00, or when he first arrives that day?
4. Should an alarm also open the to-do card, or show a pill?

## PR 4: Proactivity (`feat/proactive`)

**When (my calls):** in banter mode, while Tudor is here, after he's been back for at least 10
minutes (the greeting covers his arrival), after 20 minutes with no turn and no speech heard
(talking on a call counts as not quiet), and at most one opener an hour.

**What about:** code picks one topic from the desk, most pressing first:
1. an overdue item
2. an urgent one
3. one due within two days
4. a project untouched for 7 days that still has open items

A topic isn't raised again for 3 days, and if nothing is worth raising, Appy says nothing. The
state is kept in `~/.local/share/appy/proactive.json`.

I dropped a design where the model picks the topic or answers `[skip]`, because a `[skip]`
reply would need new handling in the streaming path.

**What I learned from the live check:**
- When the prompt said how long it had been quiet, Gemma talked about the silence ("you're
  just staring at the screen"). Now the prompt is just the topic.
- Gemma said "two days ago" for yesterday, so days are now given as words.

**Off switch:** `APPY_PROACTIVE=0`, or focus mode.

**Built:**
- `proactive.py`, `presence.here_for()`, and the main.py wiring.
- Live check: 6/6 openers stayed on topic and short.

**Open questions:**
1. How chatty: is one opener an hour at most right? Only at certain times of day?
2. Which sources: tasks and projects only (as built), or memory notes too (personal things)?
3. Should it ever ask questions to fill memory ("what did you end up doing about X?")?
4. Should there be a spoken off switch ("stop bringing stuff up")?
