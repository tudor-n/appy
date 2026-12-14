# Robots: Appy drives Dummy (and later fifi)

Brainstormed with Tudor on 12 Dec 2026. Tudor approved the direction and asked for it to be
built, merged on a local mock main and tested without further questions. Calls marked
**(my call)** are mine, made after he left; check those first.

## Why

Tudor wants one voice for the lab. Appy is already the voice at the desk; Dummy (the arm on
the workbench, repo RobotArmControl) has its own wake word and ~50 spoken commands; fifi (the
desk robot, repo fifi) will get a head with Wi-Fi soon. Instead of three things that each
listen and answer, Appy becomes the front door in banter mode, and an equal in focus mode.

## Goals

1. **"Wake up Dummy"** (any wording: turn on, start, get Dummy up): Appy switches on the
   power strip's `usb` and `dummy` outlets, waits for the arm, opens the DUMMY desktop app,
   turns Live on, sends the arm to the START POSE and plays a new "just woke up" gesture
   (a stretch and a shake-off).
2. **Live is the gate.** Appy may drive Dummy only while Live is on. Tudor turning Live off by
   hand locks Appy out until Live is on again. The only time Appy turns Live on is the wake-up;
   saying "wake up Dummy" again counts as asking **(my call)**.
3. **Banter mode: Appy is the router.** Every spoken request goes through Appy (the model),
   even "Dummy, up a bit". Appy acts it out ("On it, sir. Dummy, boss wants the pliers, get
   on it"), the command itself goes to Dummy over HTTP (never through the speakers), Dummy
   beeps and does it, and when it is *finished* Appy says how it went ("The robot puppy did
   it, sir"). Tudor chose this over a fast lane for jogs: focus mode is the fast lane.
4. **Focus mode: equals.** Everything needs a name: "Appy, …", "Dummy, …", "fifi, …". Each
   answers directly. Dummy works exactly as today. Appy answers only what is addressed to him
   (typed text always is) and controls no robot.
5. **Picks Appy asks for need no "yes".** Tudor's request is the confirmation; Dummy skips
   its hover-and-ask step for them. (Tudor's choice.)
6. **"Stop" never waits for the model.** In both modes, "stop" / "Dummy stop" / "everyone
   stop" / "freeze" reaches Dummy straight from the ear. Dummy's own ear keeps acting on its
   own "stop" whatever Appy is doing.
7. **Putting Dummy to bed**: "Dummy, go to sleep" / "turn Dummy off" in banter: park and go
   limp at rest, close the app, switch the `dummy` outlet off. Never cut power to an arm that
   still holds itself up. The `usb` outlet stays on (other things may charge from it)
   **(my call)**.
8. **fifi**: the same link on paper. A contract in the fifi repo for its head firmware; on
   Appy's side fifi is "not online yet" until `FIFI_URL` is set.
9. **One set of ears.** While Appy routes, Dummy's ear (the workbench webcam mic) forwards
   what it hears to Appy instead of acting, except "stop". If Appy is gone, Dummy goes back
   to acting on its own.

## Non-goals

- The ReSpeaker / unified hardware mic. This builds the routing so the mic can be swapped
  in later.
- fifi's head firmware. Only the contract and Appy's side.
- New Dummy abilities beyond the wake-up gesture.
- A UI for any of this in the overlay.

## Anti-goals (a failure even if it works)

- Appy counting as "an open page" for Dummy. Dummy's rule that a STOP button is on screen
  before anything moves must stay true.
- Appy turning Live on outside the wake-up, or moving the arm with Live off.
- A stop that waits behind a model reply.
- Dummy acting twice on one thing said (both ears heard it), or acting on Appy's own voice.
- Breaking Dummy when Appy isn't running: everything Dummy does today keeps working alone.

## Constraints

- Two other sessions are working on Appy: keep the routing in new modules and touch
  `main.py`, `hearing.py`, `tools.py` as little as possible.
- Gemma (the model) ignores prompt wording more often than not (QA 9 Dec): requests are routed
  in code (forced calls), not left to the prompt.
- Dummy's `server.py` is a large file with a 10-PR stack open against it (pick/detect work).
  Keep Dummy's changes in a new `appy_link.py` with small hooks in `server.py`.
- Nothing in the tests touches the real power strip, the real arm or a real mic. Dummy's
  `server.py --sim --no-camera` serves as the end-to-end stand-in.

## Approaches

**A. A small "Appy API" on Dummy that reuses its voice layer (picked).** Dummy grows
`/appy/*` HTTP endpoints. Appy hands Dummy *phrases* ("pick up the pliers", "up 3 cm"), and
Dummy runs them through its own matcher and `voice_act`, with all its checks (Live, held
object, pose health, joint limits). Appy is a plain HTTP client, so it never counts as an open
page. Long jobs report back through a long-poll event feed, which also carries Live changes
and the forwarded ear. fifi implements the same API on its head.

**B. Appy as a second browser on Dummy's WebSocket**, sending the UI's raw messages
(`live`, `pick_click`, …). Rejected: Appy would count as an open page (anti-goal), it would
duplicate the voice layer's checks, and it would break with every UI change.

**C. Appy plays Dummy's voice**: Appy speaks "Dummy, pick up the pliers" through the speakers
and Dummy's mic acts on it. Rejected: it is slow and unreliable, mishearing turns into
movement, and it is the exact echo problem goal 9 avoids.

## Design

### Dummy (RobotArmControl, branch `feat/appy-link`)

New `appy_link.py` (pure where it can be, tested offline) plus hooks in `server.py`:

| Endpoint | What it does |
|---|---|
| `GET /appy/state` | `{live, awake (no arm joint limp), arm (link up), page_open, busy, held, voice_mode, moving}` |
| `POST /appy/say` `{text, need_wake}` | Run a phrase through Dummy's matcher and act on it as Appy's request: `{id, kind, cmd, result, ok, pending}`. `need_wake: false` for banter (Appy already decided it's for Dummy); `true` for text Appy's ear heard in focus mode (Dummy decides whether it was addressed to him). |
| `POST /appy/stop` | STOP, as the button. Always works (no Live, no page needed). |
| `POST /appy/wake` | Live on, Wake all, START POSE, then the `wake` gesture. Refused with no page open. |
| `POST /appy/sleep` | The spoken relax (park on the desk, then limp). Done when the event says so. |
| `GET /appy/events?since=N&mode=banter\|focus` | Long-poll (≤5 s). Events: `done` (an Appy job finished: `{id, ok, result}`), `live` (`{on}`), `heard` (the ear's transcript, routed), `stopped`. Each poll also tells Dummy Appy is alive and which mode it is in. Answer `{seq, events, boot?}`; `boot` (newer Dummy) is a per-process id. A fresh Appy's first poll (`wait=0`) only takes its `since` from `seq` and keeps the `done` events: the feed from before it started was handled by the Appy before it. A new `boot` (or `seq` below `since`) is a restart: read from 0, forget the job ids sent while the old run still answered: only those sent since a poll failed (his app was gone) are the new run's. A window close answers the poll in flight, so a restart seen right after an answer forgets them all. A bedtime ends only on a `done` with `cmd` `relax`. |

Rules:
- **The Live gate lives in Dummy**: with Live off, `/appy/say` refuses everything except
  read-only questions and stop ("refused: Live is off"). `/appy/wake` is the only Appy call
  that turns Live on.
- **Picks from Appy skip the "say yes"** step (`pick_confirm` is ignored for them).
- **A finished job** is reported with the outcome the log gave while it ran (the last `ok`,
  `warn` or `err` line, e.g. "PICK finished: holding it above where it was", "Pick refused:
  …"), plus whether something is held.
- **Routed ear**: while Appy has polled within the last 8 s (`APPY_ALIVE_S`): in banter, every
  transcript except a stop goes to Appy as a `heard` event and Dummy does not act on it; in
  focus, Dummy acts on what's addressed to it as today and forwards only the rest. With Appy
  gone, Dummy acts as today. Dummy's own "stop" always acts locally.
- **Double hearing**: the same command (cmd + arg) arriving from the other ear within 3 s is
  dropped, so one "Dummy, up" heard by both mics moves once.
- **The wake gesture** (`gestures.py`, "wake"): a slow stretch up, a look around (base left,
  right) and a shake-off of the wrist, ending where it started, planned like the others.

### Appy (branch `feat/robots`)

New package `robots/`:
- `link.py`: `RobotLink`, the HTTP client for the API above (timeouts, no exceptions out:
  errors become `{"error": …}`), and the event long-poll thread.
- `dummy.py`: `Dummy`: the wake-up and sleep sequences (power strip → wait for the arm on
  the network or USB → launch the app → wait for `/appy/state` with a page open → `/appy/wake`),
  each step with a deadline and a plain-words failure ("the arm didn't answer within 20 s").
  Already-done steps are skipped. Sleep cuts power only once `/appy/state` says limp, or the
  server is gone *and* the last state said limp.
- `fifi.py`: the same link at `FIFI_URL`; empty → every call answers "fifi isn't online yet".
- `router.py`: what happens to a heard line before the model:
  1. **Stop**: a stop word alone or with a robot name (a cheer or a scold with it too: "Dummy,
     stop, bad boy") → `/appy/stop` to every awake robot, no
     turn. In banter, Appy says a short line ("Stopped him, sir.") **(my call)**.
  2. **Focus**: addressed to Appy (his name, or within 8 s of his last reply) → Appy's turn;
     else, if Dummy is up, `/appy/say {need_wake: true}` (Dummy decides); "fifi …" → fifi;
     otherwise dropped as not for him. Typed text always goes to Appy.
  3. **Banter**: everything is Appy's turn.
  4. **Dedupe**: a line from Dummy's ear within 4 s of a similar line from Appy's ear (or the
     other way around) is dropped. Lines from Dummy's ear while Appy is talking are his own
     voice and are dropped.
- Tools (banter only; in focus they answer "focus mode: talk to Dummy directly"):
  `dummy(say)`: a phrase for Dummy; `dummy_power(on)`; `robot_status(robot)`;
  `fifi(say)`. Forced in code for clear requests: "wake up / turn on / start Dummy" →
  `dummy_power{on: true}`; "turn off / shut down / put Dummy to sleep" → `dummy_power{on:
  false}`; "tell Dummy to X", "Dummy, X", "ask Dummy to X" → `dummy{say: X}`. Praise, thanks and
  scolding for him ("tell Dummy he did great", "thanks Dummy", "Dummy, you're stupid") →
  `dummy{say}` with the phrase his hearing knows ("good job", "thanks", "you're stupid"); with an
  order ("Dummy, wave, good boy") the order goes alone. A cheer is his reaction, not a job: it
  isn't refused while he's busy and gets no "finished" turn.
- **Reporting**: `dummy` and `dummy_power` return at once ("Dummy is on it") with the job id,
  so the turn ends and the ear opens again (stop stays possible). When the job's `done` event
  arrives, a self-started `robot` turn ("[Dummy finished: picked up the pliers]") makes Appy
  say how it went, in banter only. In focus Dummy's own beep is the answer.
- `main.py` gets: building the robots, the router call at the top of the voice path, the
  `robot` self-started source, and the dedupe/echo timestamps.

### fifi (branch `docs/appy-link`)

`docs/APPY_LINK.md`: the same API for the head (ESP32-S3) to serve: `GET /appy/state`,
`POST /appy/say`, `POST /appy/stop`, `GET /appy/events`, the trips as phrases ("bring it to
desk 2", "come to desk 1", "go home"), stop always works, the Pico keeps all the safety.

### Dummy's personality (agreed with the Dummy-life session, 12 Dec)

Another session is designing Dummy's mood engine (`life.py`, RobotArmControl branch
`feat/dummy-life`, built on top of `feat/appy-link`). It uses this API as-is (no WebSocket):
- `POST /appy/say` carries an optional `intent`: `tudor_asked` (Appy's default: Tudor's relayed
  request), `appy_own`, `appy_tease`, `appy_praise`. A phrase that isn't a command but has an intent
  other than `tudor_asked` goes to `server.APPY_ON_UNMATCHED` (life.py's hook).
- Dummy emits `report {did, why, at, mood}` events. Appy may answer one with a line (a talk-only
  turn, banter only, at most one a minute) but **never sends a new tease or order in reply to a
  report**: one comeback per exchange. Today Appy only ever sends `tudor_asked`.
- `Link.mode == "focus"` means no attitude and no comebacks.
- `POST /appy/presence` (Tudor's place) will be added by that session.

### Appy and Dummy, the interaction (built 12 Dec, to the Dummy-life session's spec)

- **Where Tudor is** (`POST /appy/presence {place, first_today, away_s, t}`): every change of
  place and every arrival (presence `Places.on_place`), plus every 60 s; Appy's own place names.
  Fire-and-forget, never blocking the camera thread; only while Dummy is there.
- **Appy's own lines** (`robots/banter.py`, banter only, after Appy has said them): every dig at
  Dummy goes as `appy_tease` (none within 2 min of a Dummy report; the 15 min gap only decides
  whether the hint invites one, and Dummy's own brake, one comeback a minute, limits his
  reactions); every grudging compliment or thanks as `appy_praise`; an order of Appy's own as
  `appy_own` (one per 30 min), **gestures only** (wave, bow, dance, sent as Dummy's own phrase),
  never a pick, a carry or a move; other talk about him as `appy_about` (a head tilt), only to a
  Dummy whose `/appy/state` lists it in `talk_intents` (an older one would act on a command phrase
  in it). About him: names him ("dummy" the common word doesn't: a dummy variable, a crash-test
  dummy), or says "he" on Tudor's turn about him. Nothing on a turn that passed a request of
  Tudor's on, never in reply to a report. Found in code; the model
  gets the framing ("you'd rather have another robot; an overeager puppy you underestimate; fond
  underneath") only on turns about Dummy, with whether a dig is welcome right now.
- **Dummy enforces it too**: `appy_tease`/`appy_praise`/`appy_about` are never acted on as orders, even with a
  command inside; `appy_own` acts only on the spoken reactions (gestures). A stop is always a stop.
- **Reports**: answered in one line (banter, at most one a minute), never with a new dig or order;
  his mood shapes it (grudge > 0.5 sulking at Appy, score < -0.3 Tudor upset him, energy < 0.3
  sleepy; not ok or interrupted: nothing about success).

## Built as (12 Dec)

- A step from Appy also reports when the arm has arrived, and `dummy` waits (up to 20 s) for the
  previous request to finish, so chained requests don't cut each other off (found by the end-to-end
  test against Dummy's sim server).
- The power strip tool refuses to switch Dummy's outlet (or "all") off while he isn't limp, or
  while his app is closed (nobody can tell then); bedtime with the app closed needs a limp
  reading from the last 30 s.
- After the whole-branch review: stops are caught the moment either ear hears them (before the
  turn queue and the music filter), in more forms ("Dummy, no, stop!"), and cancel a wake-up
  still booting; the dummy tool answers "busy" rather than cutting off a running job; the two-ear
  dedupe compares heard times; Dummy's mic can't quit Appy; Appy tells Dummy when it talks
  (`POST /appy/talking`) so his ear ignores Appy's voice in focus; a job a STOP or Live-off cut
  short is reported not done; the forced intents need a command word.

## Left to the builder

Exact timeouts; message wording; the gesture's keyframes; how the self-started turn's text
is phrased to the model.
