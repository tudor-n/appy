# Appy 4.2, PRs 2–4: presence, alarms, proactivity (draft, not yet approved)

Written 2026-12-04 overnight while Tudor slept. He asked for these to be started "as best as
you can without my input", so the missing pieces could be brainstormed and finished the next
day. Every choice below is **my call** unless marked as Tudor's. **Open questions** are at the
end of each part. Each PR is its own branch, stacked: `feat/presence` on `feat/desk`,
`feat/alarms` on `feat/presence`, `feat/proactive` on `feat/alarms`.

Tudor's decisions (2026-12-03): the order is desk → presence → alarms → proactivity.
Presence: Appy knows whether Tudor is at the desk, greets him when he arrives, says bye when he
leaves, and stays silent while he's away. Alarms: Appy speaks due reminders, only while running
and only while Tudor is present. Proactivity: Appy starts conversations from memory or projects.
Alarms and proactivity work in banter mode only, never in focus mode.

## PR 2: Presence (`feat/presence`)

**Signal (my call):** the screen lock. KDE locks the screen after a few idle minutes, and Tudor
locks it himself when he leaves, so: locked = away, unlocked = back. Appy listens for
`org.freedesktop.ScreenSaver.ActiveChanged` on the session bus (jeepney, already used by
Riff) and reads `GetActive` at startup. Checked on his machine: those work, while
`GetSessionIdleTime` is "not supported on this platform" (Wayland), and logind's `IdleHint` is
never set. Hearing his voice also counts as "here" (it can't be locked then anyway).

Ruled out: idle polling (not available on Wayland without a protocol client); the webcam
(open question 1).

**Behaviour:**
- Startup: present unless the screen is locked.
- Locked (he left): Appy says a short bye if it's banter mode and the lock is "real": the last
  turn or unlock was over a minute ago, so locking right after asking something doesn't get a
  goodbye mid-answer. The bye is a model turn, so it fits the conversation ("Night, bud", or
  "Go eat something" at noon). Then away: Appy doesn't speak on its own. The mascot shows
  the away state (eyes closed, see 'sleepy'), music keeps going.
- Unlocked (he's back): if he was away at least 10 minutes, Appy greets him (a model turn
  that knows how long he was gone and the time of day, and may mention what's due today).
  Shorter breaks get no greeting. In focus mode the greeting is skipped (only the mascot
  wakes up); see open question 3.
- The model learns the state through the turn stamp (`· AWAY 25m` is not needed: presence
  turns get their own short system line), and the state is exported for PRs 3 and 4
  (`presence.is_present()`, `presence.on_arrive(cb)`).
- A presence turn is a real turn in the history (so "welcome back" has context) but is
  logged as `source: presence` and never forces a tool.

**Open questions:**
1. Webcam presence (sitting reading without touching anything, the screen locks and Appy
   thinks he's gone). Worth a later PR with the inbox webcam idea?
2. Greeting threshold: 10 minutes away? Bye: always on lock, or only after e.g. 7 pm ("good
   night") and long breaks?
3. Focus mode: greet quietly (mascot only, as drafted) or still say hi?

## PR 3: Alarms (`feat/alarms`)

**Source:** the desk's reminders (PR 1): `remind` is `YYYY-MM-DD HH:MM` or a date. Every 30 s
the laptop reads `/desk/agenda` (cheap, already exists) and fires reminders whose time has
come.

**Behaviour (my calls):**
- A due reminder is spoken by Appy: a model turn with the reminder's text, project and how late
  it is, so it sounds like Appy ("Bud, dentist. Ten o'clock, that's now.") and shows the to-do
  pill/card (opens the desk card on the agenda).
- Only while Appy runs, Tudor is present (PR 2) and the mode is banter. In focus mode, or while
  away, it waits; when he comes back or switches to banter, the waiting ones are said in one
  turn ("While you were gone: ..."). Date-only reminders fire at 09:00 (or at the first
  arrival after that).
- Fired once: the fired ids are kept in `~/.local/share/appy/alarms.json` (laptop), so a
  restart doesn't repeat them. Ticking the reminder off is up to Tudor ("done", or a click);
  Appy doesn't nag a second time (open question 2).
- Never during a turn: alarm turns queue behind his turns like typed text.

**Open questions:**
1. Focus mode: is a reminder he explicitly set an exception (a quiet pill without speech)?
2. Snooze/nag: repeat after N minutes until ticked, or once is enough?
3. Date-only reminders: 09:00, or "when he first arrives that day"?

## PR 4: Proactivity (`feat/proactive`)

**Behaviour (my calls):**
- Appy sometimes starts a conversation in banter mode, while Tudor is present and nobody has
  spoken for a while (at least 20 minutes since the last turn, at most one opener per hour,
  none in the first 10 minutes after arriving since the greeting covers that).
- What about: a model turn with a prompt listing a few candidates picked by code: an open task
  that's been sitting for a week, a project not touched for a while, a high-priority item due
  soon, a memory note's idea. The model picks one and says one short line, or answers
  `[skip]` to say nothing (a silent skip is logged).
- Music: never talks over a song he's singing along to... (it ducks like a normal reply).
- An off switch: "stop talking to me on your own" sets a setting (and banter → focus already
  silences it).

**Open questions:**
1. How chatty: one opener per hour at most? Only at certain times?
2. Which sources: tasks and projects only, or memory notes too (personal stuff)?
3. Should it ever ask questions to fill memory ("what did you end up doing about X?")?
