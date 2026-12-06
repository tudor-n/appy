# Appy: the 3D printer (what it's printing, and when it starts, finishes or fails)

Brainstormed with Tudor on 2026-12-05, after presence 2b (#38, v4.3.1). Each choice is marked
**Tudor** (he decided it) or **my call** (he can still overrule it).

## Why

Appy's corner remark is a guess: when the cameras lose Tudor and he didn't leave, he's "probably
at the 3D printer". Appy doesn't know whether the printer is even on. Tudor wants Appy to know
for real: whether it's printing, how far along, which file, and to say something when a print
starts, finishes or fails. It's part of making Appy "an inhabitant of the room".

**Goals**
- The corner remark adapts to the printer (**Tudor**):
  - printing: the print's percentage and file name, so Appy knows what's being made. It may ask
    what the part is for, or offer to note it in the project it belongs to;
  - finished and waiting, paused or failed: acknowledged in the corner remark;
  - off, or on and idle: the corner remark is about the whiteboard only, no printer talk.
- Appy speaks up on its own, wherever Tudor is in the lab (**Tudor**), when a print:
  - starts ("Print started, sir: dummy_gripper_v3, about 2 h 14 min.");
  - finishes;
  - pauses or fails (with the printer's reason when it gives one).
- "How's the print going?" gets a real answer anywhere (my call: a read-only status tool).

**Non-goals**
- Controlling the printer (pause, stop, start, temperatures, fans). The one exception is its
  light (**Tudor**, below); everything else is read-only.
- Bambu's cloud or the Bambu account. Local network only (**Tudor** picked the direct
  connection; the lab runs local on purpose).
- The printer's camera.

**Anti-goals** (it fails if this happens, even when it technically works)
- Printer talk when the printer is off or idle.
- The same news twice: "it finished" said on its own and then again as fresh news in the next
  corner remark; a "finished" print on the bed mentioned at every corner visit for days.
- A broken or slow printer connection stalling Appy, a remark, or a turn.
- The access code in a log, a test, the repo, or anything the model sees.

## What the printer sends (checked live, 2026-12-05)

- **Printer:** Bambu Lab A1 ("BAMBUU"), serial 03919D560403977, firmware 01.09.00.00, at
  192.168.0.8 (no router reservation yet), in **cloud mode**.
- **Read-only access works in cloud mode**, with no setting changed:
  - MQTT over TLS on port 8883, user `bblp`, the printer's LAN access code as password;
  - subscribe to `device/<serial>/report`;
  - publish `{"pushing": {"sequence_id": "0", "command": "pushall"}}` to
    `device/<serial>/request` once to get the full status; after that the printer pushes
    changes.
- **Fields that matter:**
  - `gcode_state`: `IDLE` now. Expected while printing: `PREPARE`, `RUNNING`, `PAUSE`,
    `FINISH`, `FAILED` (not seen live yet: confirm during the build);
  - `subtask_name`: the file / job name;
  - `mc_percent`, `mc_remaining_time` (minutes), `layer_num`, `total_layer_num`;
  - `print_error` (a code, 0 = none), `hms` (a list of health messages), `mc_print_stage`,
    `stg_cur`.
- **Off:** the connection fails or drops. That means "off or unreachable", and Appy says nothing
  about the printer.

## Approaches (picked: 1, **Tudor**)

1. **A direct connection inside Appy (picked).** A background thread keeps one MQTT connection
   to the printer and gets each change within a second or two. New dependency: `paho-mqtt` in
   Appy's venv. Starts, finishes and failures are known the moment they happen.
2. A separate printer program like `powerstrip`, which Appy polls every ~30 s. A terminal command
   and reusable by Dummy or ATLAS, but news is up to 30 s late, each poll reconnects (slow), and
   it's another project to keep up.
3. Bambu's cloud: needs his login and the internet, against the lab's local-only setup. Dropped.

## Settings (my calls)

- `.env`: `PRINTER_IP`, `PRINTER_SERIAL`, `PRINTER_ACCESS_CODE`. Any missing: the printer is off
  in Appy, with one log line, never a crash (like `POWER_STRIP_CMD`).
- The access code is copied once from Bambu Studio's saved config into `.env` during setup (by
  Tudor, or by Claude without printing it). It never appears in logs or in what the model sees.
- A router reservation for 192.168.0.8 (Tudor, in the router, like the strip). Until then, if
  the printer's IP changes, Appy just sees it as off.

## How Appy follows the printer (my calls)

- One background thread connects at startup, subscribes, asks for the full status once, then
  keeps the latest status in memory. The printer's updates are partial: they're merged into it.
- If the connection drops (printer off), it retries every 30 s, quietly (one log line when the
  printer goes away, one when it's back).
- What the rest of Appy reads is a small summary: on/off, state, file name, percentage, minutes
  left, error text. Reading it never waits on the network.
- **Events** come from state changes, each said at most once per print (per `subtask_name` plus
  when it started):
  - **started:** to `RUNNING` from idle / finished / failed (not from `PAUSE`: that's a resume);
  - **finished:** to `FINISH`;
  - **paused / failed:** to `PAUSE` or `FAILED`, with the printer's reason when there is one
    (`print_error` / `hms` codes mapped to plain words for the common ones: out of filament,
    clog, spaghetti, first layer; otherwise "the printer reports an error");
  - **cancelled by him (Tudor):** a `FAILED` whose error code says the user stopped it (from
    the printer's screen or Bambu Studio) says nothing at all, anywhere: he knows. It's not a
    failure in the corner remark either; the printer counts as idle;
  - a resume (`PAUSE` to `RUNNING`) says nothing on its own.
- **Appy restarting mid-print:** the first status after connecting is a baseline, not an event:
  no "print started" for a print that was already running.
- **A print's identity** is the printer's own job id (`task_id`, with `subtask_id`; seen in the
  report), so the same file printed twice is two prints.
- **What has been said is saved** (my call, after the builder check) to a small file next to
  `presence_state.json`: per print id, which news was already told (start, finish, failure). A
  restart doesn't bring old news back. A finish Appy never saw happen (overnight, Appy off) is
  still mentioned once.

## What Appy says on its own (Tudor: anywhere in the lab)

- A printer event becomes a self-started turn, never over him: it waits for a few quiet seconds
  (`LIVELY.quiet_s`, 5 s) after any turn, like a remark.
- **It's never lost (my call, after the builder check):** it has its own small pending queue
  with the same "said or dropped" report back as a remark. Dropped because he spoke, it waits
  for the next quiet moment and tries again; once said, it's done. It doesn't go through
  `Remarks.still_wanted()` (that only knows place remarks and needs banter).
- **With the cameras off** (`APPY_PRESENCE=0`, or no cameras) the printer still speaks, treating
  him as always in the room (my call): its quiet-window timing lives with the printer events,
  fed by the same turn-started / turn-done calls `main.py` already makes.
- One short line, model-written, with the facts in the turn: the event, the file name, the time
  it took or the time left, the reason for a pause or failure.
- **"What's it for?" (my call, after the builder check):** asked once per print. At the start if
  the file name doesn't clearly match one of his desk projects; if the start was never said (he
  was out and it finished, Appy restarted mid-print), at the first corner remark of that print.
- **"Note it in its project?"** is offered when the print finishes (the finish line or the first
  corner remark after it), not mid-print.
- **Where he is:**
  - in the room: said when it's quiet;
  - out of the room: kept, and folded into the next hello ("The gripper finished while you were
    out."). Only the latest event per print is kept; a start and finish both while he's out is
    just "it finished";
  - back with no hello (focus mode, or he came back talking): the kept news is said on its own
    once he's back, under the focus rules below (my call, after the builder check);
  - camera blind (lights off): said as normal; he's in the room.
- **Focus mode (my call):** start and finish are kept until banter, then mentioned once (if still
  current); a pause or failure is still said in focus, as one short line, because a failed print
  wastes hours of filament.
- A printer event and a place remark due at the same moment: the printer event goes first; the
  remark waits for the next quiet window (it's not dropped).

## The corner remark (Tudor)

- The corner's turn reads the printer summary, like the lamp:
  - **printing:** percentage, file name, minutes left; "what's it for?" only if it wasn't asked at
    the start (see above);
  - **finished:** mentioned (with the file name), but only once per print: after the corner
    remark that mentions it, or the finish event said on its own, it's old news (my call). A
    corner remark after that treats the printer as idle;
  - **paused:** mentioned with the reason at every corner remark while it lasts (it needs him);
  - **failed (Tudor):** said once (on its own, or the first corner remark), then old news like a
    finished print: later corner remarks treat the printer as idle;
  - **cancelled by him:** idle (never mentioned);
  - **idle or off:** the whiteboard only (brainstorming, planning); the printer isn't mentioned.
- The tone line changes with it: printing "Checking on the gripper, sir? 64%, about 40 minutes
  to go."; idle/off "Brainstorming, sir? Want me to turn on the lamp?".
- The camera's place words (`places.PLACE_WORDS["corner"]`, used in the turn stamp) and
  `turns.CORNER_WORDS` follow the printer: printing / finished / paused / failed: "probably at
  the 3D printer"; idle / off: "probably at the whiteboard". Both "(out of the cameras' view)".
- The "back at the desk" line names the corner the same way ("after 20 min at the whiteboard").

## Noting a print in a project (Tudor: "might ask about adding it to its respective project")

- The model gets the file name and his desk project names (already read for the desk remark),
  and matches them itself; nothing is written unless Tudor says yes.
- On a yes, it's a normal turn with tools: the model uses `desk_add` to add a note to that
  project's journal (e.g. "Printed dummy_gripper_v3 (2 h 14 min)"). No new desk tool.

## The status tool (my call)

- `printer_status`: read-only, no arguments. Returns the summary as JSON (on/off, state, file,
  percent, minutes left, layer x of y, error text). "How's the print going?", "is the printer
  done?", "what's printing?". Not offered when the printer isn't set up.

## The printer's light (Tudor, 2026-12-05)

- Tudor asked for one tool to switch the printer's light (the A1's `chamber_light`, the light
  on the print head) on and off. Tested live in cloud mode: the command
  `{"system": {"command": "ledctrl", "led_node": "chamber_light", "led_mode": "on"|"off",
  "led_on_time": 500, "led_off_time": 500, "loop_times": 0, "interval_time": 0,
  "sequence_id": ...}}` on `device/<serial>/request` is answered `result: success`, and the next
  report's `lights_report` shows the new mode.
- `printer_light(on: bool)`: sends the command, waits (a few seconds at most) for a report with
  the new mode, and returns the light's state, or an error if the printer is off or didn't
  confirm. Like the power strip, nothing changes unless the tool is called; the description
  says so, so the model never claims it switched the light without calling it.
- The light's state is part of the summary (`printer_status` and the corner turn).
- The corner remark can offer it when the printer is on and its light is off ("Want me to light
  up the printer?"), alongside the lamp and music. Not when the printer is off.

## Code layout (my calls)

- `printer.py` (top level, like `power_strip.py` and `led_strip.py`): the connection thread, the
  merged status, the summary, the events (pure, testable with fake messages: no network in
  tests), `printer_status` and `printer_light` schemas. `from_env()` returns None when not set up.
- `presence/turns.py`: the corner remark, its tone and place words take the printer summary; a
  `printer_turn(event, ...)` like `break_turn`; `hello_turn` takes an optional printer line.
- `presence/state.py` / `main.py room_state`: a `printer` reader for the corner (and the desk's
  project names, already there).
- `main.py`: start the printer thread, route its events (in the room: queue; out: keep for the
  hello; focus rules), register the tool.
- Tests never touch the network or the real printer; the access code never appears in a test.

## Tests and checks

- Unit tests with recorded-style messages (built by hand from the fields above): merging partial
  updates; each event once; a restart mid-print is no "started"; a resume is silent; paused and
  failed reasons; off and back on; the corner remark per state; finished mentioned once; place
  words per state; events while out folded into the hello; focus rules; nothing about the
  printer when it isn't set up.
- `dev/check_presence.py`: corner cases per printer state, and the printer event lines, against
  the real model (no printer talk when idle, no "whiteboard" when printing, short).
- **Live check** with a real print (a small one): start, the corner remark mid-print, finish,
  and a paused print (pause it from the printer's screen) to see the real state names and codes.

## Left to the builder

- Exact names, the summary's shape, the retry timing within "quiet and every ~30 s".
- Which `print_error` / `hms` codes get plain words (the common ones, from Bambu's public lists).
- The wording of the turns, within the rules above.

## Builder check (2026-12-05)

A fresh reviewer read this as a builder. Tudor answered the one question that was his (a cancel
says nothing; a failure is said once, then old news). The rest were settled as my calls and are
marked "after the builder check" above: printer news has its own retrying queue, works with the
cameras off, kept news without a hello is said on its own, "what's it for?" once per print, the
told news is saved across restarts, and a print is identified by the printer's job id.
