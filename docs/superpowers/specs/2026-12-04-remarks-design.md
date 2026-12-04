# Appy 4.2, PR 2b: what Appy says about the place (remarks and the break nudge)

Brainstormed with Tudor on 2026-12-04, after PR 2a (presence, #37) was merged. It builds on
`2026-12-04-presence-design.md` ("2b" section) and replaces that section where they differ.
Each choice is marked **Tudor** (he decided it) or **my call** (he can still overrule it).

## Why

Appy already knows where Tudor is in the room (desk, workbench, the printer/whiteboard corner,
out). 2b makes it *notice*: a line that fits the place when he moves there, with an offer that
fits it, and a nudge to take a break after an hour. **Tudor:** "it's just making him feel much
smarter."

Tudor's examples set the tone:
- **Workbench:** "Time for some hardware, sir? Want me to put on some rock?"
- **Coding desk:** "Ah, you're on the clean side. Want me to turn on the lights?", or "At the
  main desk, I see. Here are today's tasks. Software, research, or just lounging?"
- **Printer/whiteboard corner:** "Doing some brainstorming, or checking the printer? Want me to
  turn on the lamp?"
- **Break:** "How about a break, boss? You've been at it for an hour."

**Goals:**
- One short remark when he settles at a new place inside the room, with at most one offer that
  fits the place and what's actually on.
- A break nudge after an hour at one place without a real break.

**Non-goals:**
- Changing the hello or the bye (2a). They stay as they are.
- Focus mode. It says nothing on its own; it gets its own PR after the ReSpeaker (**Tudor**).
- Doing anything without being asked. A remark only *offers*; a "yes" is a normal turn.

**Anti-goals** (it fails if this happens, even when it technically works):
- Repetition: two lines in a row, the same place commented on again and again (**Tudor**:
  "repetition would ruin the mood").
- Offering what's already on ("want the lights?" with the lights on, rock while music plays).
- Talking over a conversation: a remark landing while he's in the middle of talking to Appy.
- A remark for walking past a place, not settling there.

## Approaches (picked: 1, **Tudor**)

1. **The model writes each remark (picked).** When he's settled somewhere new, Appy reads what's
   on (lamp, LED strip, music, and at the desk today's tasks) and asks the model for one line,
   the way the hello is made. The 1-2 s it takes doesn't matter: he's staying put, unlike the
   bye. It's the only option that doesn't repeat itself and can react to what's on.
2. Ready-made lines, like the bye: instant but repetitive within days, blind to what's on.
3. No remark of its own, only the place in the next turn's stamp: quiet, but it's not Appy
   noticing him, which is the point.

## When a remark comes

- **No remark where he arrives (Tudor).** Every return already gets a hello; a remark a minute
  later would be two lines in a row. The arrival place is the **first place he settles after a
  hello or after Appy starts** (my call: he usually walks in through the doorway and then sits
  down, so "the place he was first seen" would almost always be the doorway). That place counts
  as remarked on.
  - It's the first of desk, workbench or corner to **settle** (60 s, corner 120 s) after an
    arrival, after Appy starts, or after the camera sees again following a blind stretch (my
    call). Doorway, then desk for 20 s, then the workbench for good: the workbench is the arrival
    place, and the desk gets nothing (he never settled there).
- **Moving inside the room:** desk, workbench and corner can get a remark. The doorway never
  does (it's a passage), and neither do "out" or "unknown".
- **Settle first (my call):** he must stay at the new place 60 s before its remark. The corner
  waits 120 s, since "corner" is only a guess (he's out of view and didn't leave) and a short
  unseen stretch on the way somewhere shouldn't trigger it. The corner remark is worded as a
  guess ("Over by the whiteboard?").
  - Settling is measured from when the place took over. A flicker to another place (for example
    a few seconds as "corner" when the desk camera loses him) restarts the settle clock for the
    new place; it doesn't cost the old place anything. Desk, corner for 5 s, desk again: the desk's
    settle clock starts over (my call; at the desk it's settled again a minute later).
- **Once per place per hour (my call, from the 2a design):** after a remark at a place, or after
  it was his arrival place, that place says nothing for 60 min, even after a trip out. The hour
  counts from when the remark was actually said (or the arrival place settled).
- **Not during a conversation (my call):** nothing is said within 60 s of the end of any turn:
  his, or one Appy started itself (hello, bye, alarm, another remark). `main.py` tells presence
  when each turn finishes, after the speech ends. A remark that's due waits until it's quiet,
  however long, then goes, as long as he's still at that place. If he moved on, it's dropped.
- **Said, not just queued (my call):** `main.py` tells presence whether a remark was said or
  dropped (the existing stale check). Only a said remark counts; a dropped one is still due and
  waits for the next quiet minute.
- **Banter mode only (Tudor).** In focus mode nothing is said, and nothing is saved up: what
  came due in focus is marked as done, so switching to banter doesn't trigger a burst.
- **Blind camera:** no remarks (the place is frozen and unreliable then). When it sees again it
  starts over like a fresh start: the next place he settles is the arrival place (my call).

## The break nudge (Tudor)

- After **60 min at one place without a real break**, the next line Appy says on its own at that
  place is a break suggestion ("How about a break, boss? You've been at it for an hour.").
  Then the hour starts over.
- **One hour per spot (Tudor):** each place keeps its own hour. Desk 40 min, then the workbench
  30 min: no nudge yet (the bench's hour has only reached 30). Time at another place doesn't add
  to it; a short trip there pauses it, a long one resets it (below).
  - Desk 40 min, bench 5 min, desk again: the desk's hour carries on from 40 (the 5 min don't
    count).
- **What counts as a break (my call, agreed in 2a):** leaving the room, or being away from that
  place for 10 min or more. A two-minute printer trip doesn't reset the hour; neither does a
  flicker to "corner".
- It follows the same quiet rules as a remark: banter only, not within 60 s of a turn, waits
  until it's quiet. The arrival place gets the nudge too (it's only exempt from the remark).
- In focus mode the hour keeps counting but nothing is said; when it comes due in focus, it's
  marked done and the hour starts over (no catch-up later).
- A nudge that is due takes the place of a remark due at the same moment: one line, never two.

## What the model is given

- A `[presence]` turn like the hello's, in `presence/turns.py`: the place (in its words), the
  time of day, how long he's been there, and **what's on right now**:
  - the lamp: the power strip outlet named `lamp` (it is, in `~/nedis-strip/config.toml`), on or
    off. No outlet by that name: the lamp is left out;
  - the LED strip, on or off, from its status;
  - music: playing or not, from the DJ's `riff_state()` (enough: Appy's music is the DJ);
  - at the desk only: up to 3 of today's tasks from the desk agenda, overdue first, then due
    today, so it can bring them up like Tudor's example.
- Instructions: one short, casual line about the place, with **at most one** offer, and only of
  something that's off or not playing (lamp or LED strip, music, today's tasks). Tudor's
  examples go in as the tone to aim for, not lines to repeat. No tool calls. A "yes" from Tudor
  is a normal turn, where the model has its tools as usual.
- The break nudge is its own instruction: suggest a break, mention how long; no offer needed.
- **Reading the state (my call):** done in a background thread just before the remark is
  queued, each part with a 3 s limit. A part that fails or isn't back in time is left out of the
  turn (the slow call is abandoned, not killed; it finishes on its own), never a crash. Cameras
  and the main loop never wait on it.
- The remark goes through the normal self-started path in `main.py` (source `"presence"`), so it
  lands in the history and the overlay, the ear pauses while it speaks, and the existing stale
  check drops it if Tudor spoke meanwhile.

## Code layout (my calls)

- `presence/remarks.py`: the rules, pure logic with a fake clock: settle times, once per place
  per hour, the arrival place, the break hour, the quiet window, focus handling. It's told the
  current place every second (from the watcher's housekeeping tick), about each arrival, and
  when the last turn was; it calls back with `("remark", place)` or `("break", place, minutes)`.
- `presence/turns.py`: `remark_turn(...)` and `break_turn(...)`, like `hello_turn`.
- A small "what's on" reader (lamp, LED strip, music, desk agenda), wired in `main.py` from the
  objects that already exist there (`tools` power and LED strip, the DJ, the desk client).
- `presence/__init__.py` `build()` wires it all and keeps its promise: it never crashes Appy.

## Tests and checks

- Unit tests (no cameras, fake clock): settle times; no remark at the arrival place (including
  doorway then desk); once per place per hour; flickers; the quiet window; focus (nothing said,
  nothing saved up); break after 60 min, reset by 10 min away or leaving, not by a 2 min trip;
  nudge beats remark; blind camera; the state reader leaving out a part that fails.
- `dev/check_presence.py`: remark and break cases against the real model (tone, length, one
  offer at most, no offer of what's on, no tool calls).
- **Live test:** a dev setting (`APPY_PRESENCE_FAST=1`, my call) shortens every timing (settle
  10 s, corner 20 s, the once-per-place hour 3 min, the break hour 2 min, 10 min away 1 min, the
  quiet window 10 s), so Tudor can walk desk → workbench → corner and see a break nudge in one
  short session.

## Left to the builder

- Exact names and signatures, and how `remarks.py` hears about turns (a callback from `main.py`
  is fine).
- The wording of the turns, within the rules above.
- Feeding `remarks.py`: from the watcher's housekeeping tick (every 0.5 s), through the hub so a
  blind camera freezes it. The mode comes from `tools.current_mode()` ("banter" or "focus").
