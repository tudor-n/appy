# One ear: the ReSpeaker hears for Appy, Dummy and fifi

Brainstormed with Tudor on 2026-12-23. **Tudor** = he decided it; **my call** = he can overrule it.

## Why

The ReSpeaker XVF3800 is here. Tudor wants one hearing module for the whole setup instead of an ear
per robot. In banter Appy routes everything; in focus Appy, Dummy and fifi each answer to their own
name, at the same rank (**Tudor**). Voice recognition of Tudor comes after this works (**Tudor**).

## Goals

- One mic, transcribed once, each line sent to whoever it's for.
- Focus: a line needs a name. One that names nobody is ignored.
- fifi needs nothing new here when she comes online (`FIFI_URL`).

## Non-goals

- Voice ID, guests, mute: `2026-12-19-politeness-design.md` (still untracked in appy-main), next.
- Direction of arrival, the board's LEDs, flashing firmware. (The LED ring was added after all, at
  Tudor's request: `ring.py`.)
- Deleting the music workaround: it switches itself off once echo cancelling works, and is deleted after
  that has held up with the Pebble V3s.
- Appy falling silent when Tudor talks over him. He'll hear it and take it next; cutting himself short is
  its own feature.

## It fails if

- "Stop" for the robots gets slower, or starts to need a name.
- Unplugging the ReSpeaker leaves everybody deaf.
- Dummy acts twice on one line, or on talk that wasn't for him.

## Approaches

- **A. The ear stays inside Appy. Picked (Tudor).** Smallest; pausing while he talks, ducking and later
  voice ID stay in one place. With Appy off, Dummy falls back to his webcam mic and fifi is deaf.
- **B. A hearing service of its own**, Appy and the robots as clients. Robots hear with Appy off, but
  it changes both repos much more, is one more program to run, and needs Appy's talking state live.

The ear keeps no knowledge of robots or routing, so it can move into B later.

## Hardware, as measured 2026-12-23

USB 2886:001a, firmware reported as 2.11. Capture: 2 channels, 16 kHz, 16 bit. Playback: 16 kHz only.
A 5 s recording worked. Speech and echo cancelling haven't been tried yet. What each capture channel
carries in the 2-channel firmware isn't documented. The USB node is root-only for writing, so
reading the board's settings would need a udev rule; nothing in this design needs that.

## Design

### The mic (`hearing.py`)

- `MIC_DEVICE` still wins if set. Otherwise: the ReSpeaker, found by name; then Bluetooth; then the
  default source, as today.
- Take **one** channel, not the mix of both that `--channels=1` gives now. Tudor says a few lines
  from the desk and the workbench, both channels go through Whisper, and the better one is the default.
- Unplugged: go to the next mic. Plugged back in: return to it. Today the ear's loop simply ends when
  `parec` does (**my call**).

### Focus (`robots/router.py`)

- The wake words are found in the transcript, as Dummy's is today; no separate wake word model
  (**my call**). A name counts near the start of the line or at its very end ("skip it, Appy"). If
  there are two, the first wins.
- Named: Appy's lines are a turn, Dummy's and fifi's go to `/appy/say`.
- **Changes today's rule:** a line naming nobody was Appy's (QA 12 Dec). It's now ignored, except
  within 8 s of the last exchange, when it goes to whoever that was with: Appy after his reply, a
  robot after a line to it (**my call**).
- Just "Appy": his listening face and the same 8 s, nothing said (**my call**).
- A stop still goes out at once with no name, in both modes. Typed text is always Appy's.

### Banter

Unchanged: every line is Appy's turn, and he passes requests on.

### While music plays

The workaround stays. Its "say his name" rule now also accepts "Dummy" and "fifi" in focus;
today it drops "Dummy, wave" during a song.

### Dummy (RobotArmControl, a small PR of its own)

- Appy's event poll also says whether the ReSpeaker is working (`ear=1`). While it is, Dummy's
  webcam ear acts only on a stop and forwards nothing (**my call**). Otherwise he does what he does today.
- `/appy/say` takes `follow_up`: a line without his name, held to the same few commands his own
  no-name window allows (steps, again, undo, speed, stop).
- Either side works with an older version of the other.

### Ready for the speakers (**Tudor**, 23 Dec: cancel Appy's voice and the music)

- The board gets everything the speakers play, Appy's voice and music alike, whichever app it comes from.
  One setting, `APPY_ECHO_CANCEL`: `off` (default until the speakers are in), `copy` (speakers on the
  computer, the board gets a silent copy) or `board` (speakers on the board's own jack, 16 kHz).
- While it's working, Appy keeps listening as he talks and the music rules are off. If the board or the
  copy goes, both come back by themselves.
- What's left of his own voice is never taken as Tudor: a line that repeats what he's saying is dropped.

### Echo test (throwaway, not shipped)

Play a song on the laptop speakers and a silent copy to the ReSpeaker, then compare Whisper on spoken
commands with and without the copy. The result decides how the Pebbles get wired: a copy, or straight
through the board at 16 kHz.

## Tests

Offline: picking the mic, unplug and replug, one channel, the focus table (named, unnamed, follow-up,
two names, stop), music with robot names, Dummy's ear with and without `ear`. No test opens a real
mic or reaches a robot. Then live with Tudor: each name in focus, banter, unplugging the board.

## Left to the builder

How often to look for the mic again, how near the start a name must be, how "ignored" is logged.
