# Appy 4.2, PR 2: presence (2a: where Tudor is · 2b: what Appy says about it)

Brainstormed with Tudor on 2026-12-04, and approved by him the same day. This replaces the "PR 2: Presence" part of
`2026-12-04-presence-alarms-proactive-design.md`, which used only the screen lock. Each choice
is marked **Tudor** (he decided it) or **my call** (he can still overrule it).

## Why

Appy should seem aware of the room. It should know which part of the room Tudor is in, greet
him when he walks in, say bye when he walks out, and say something that fits the place he's
at: "Time for some hardware, sir? Want some rock on?" at the workbench. **Tudor:** "it's just
making him feel much smarter."

**Goals:**
- Appy knows *where* Tudor is (the coding desk, the workbench, the printer/whiteboard corner, or
  out of the room), and that it is *Tudor*.
- Hello and bye happen only at the room's edge. Moving between places inside the room is just
  Appy knowing where he is (**Tudor**).
- 2b: one remark per place, with an offer that fits it, plus a break nudge after an hour in one
  place.

**Non-goals:**
- Voice recognition. That's its own PR after the ReSpeaker mic array arrives (**Tudor**). Until
  then, any voice heard counts as "someone is here".
- Changing focus mode. For now focus mode still tracks where he is, but Appy says nothing
  (**Tudor**: he'll change focus mode in a future PR).
- Recording. No frame is saved or sent anywhere.

**Anti-goals** (it fails if this happens, even when it technically works):
- Repetition. Three remarks in five minutes make Appy feel needy, not smart (**Tudor**: "repetition
  would ruin the mood").
- A false bye or welcome back: a goodbye when he only walked to the printer, or a welcome back
  said to a friend.
- Deciding he left because a camera can't see him.

## The room

| Place | Seen by | How Appy knows |
|---|---|---|
| Coding desk | Laptop's built-in camera ("Integrated Camera") | Tudor seen in its frame, outside the doorway area |
| Doorway | Laptop camera | Marked once at setup as a box in its frame |
| Workbench | USB webcam on the workbench ("Vitade AF"), shared with Dummy | Tudor seen in its frame |
| Printer/whiteboard corner | Nothing (blind spot) | Deduced: Tudor isn't seen anywhere and wasn't seen leaving through the doorway (**Tudor**) |
| Out of the room | — | Tudor's last sighting was in the doorway area and then he vanished |

**Tudor:** the laptop camera for the desk and the doorway; the workbench camera stays Dummy's,
and Appy shares it.

**Finding the cameras (my call):** `/dev/videoN` numbers can change between boots, so cameras
are found by name in `/sys/class/video4linux` (the laptop one by "Integrated Camera", the
workbench one by Dummy's own rule: the first camera on a removable USB port). Each video
device's metadata twin (the odd-numbered one) is skipped. `APPY_CAMERA_LAPTOP` and
`APPY_CAMERA_BENCH` can override either with a device path.

## Approaches (for seeing Tudor)

1. **Person detector + face check + tracking.** **Tudor picked this one.** Each frame runs a
   small person detector, which finds bodies even from behind. When a face is visible it's
   checked against Tudor's, and that body stays "Tudor" until it leaves the frame. It handles
   his back turned at the workbench and a second person in the room.
2. **Faces only.** One model, but Appy loses him whenever he turns away, so the place would
   flicker. Rejected.
3. **Ask the vision language model on the Mac** what's in the frame. Seconds per frame, and it
   would compete with Appy's replies for the same model. Too slow to catch someone walking out.
   Rejected.

## 2a: where Tudor is

### Seeing

**My calls:**
- **Person detector:** YOLO11n (or YOLOv8n) exported to ONNX, run with `onnxruntime-gpu`, which
  Appy's venv already has. Persons only, about 5 frames a second on the laptop camera.
- **Getting the models:** the setup command downloads them into `~/.local/share/appy/models/`.
  They're not committed: the YOLO weights are AGPL, which is fine for Tudor's own use, but
  they shouldn't ship in the repo.
- **Face detector and face recognition:** OpenCV's YuNet and SFace (small ONNX models, Apache
  2.0), through `opencv-python`, which is a new dependency in Appy's venv. A face is checked only
  when a person box has no identity yet, and again every 10 s while it's visible, so a wrong
  match can't stick forever.
- **Tracking:** boxes are matched frame to frame by overlap (IoU). A track keeps its identity
  ("Tudor" or "someone else") until it's unseen for 2 s.
- **Two people crossing:** whenever two person boxes overlap, both tracks lose their identity
  and are face-checked again before either counts as Tudor. Tracks swapping when someone walks
  past is exactly how a friend would get "welcome back, sir".
- **Not Tudor:** a track whose face doesn't match is "someone else". It's ignored: no greeting,
  no remark, and it never counts as Tudor being here. A track with no face check yet is
  "unknown". It's Tudor only if a Tudor track just vanished at the same spot (he turned away
  and the tracker lost him for a moment), otherwise it's unknown until a face is seen.
- **Lighting:** if the room is too dark to detect anything, Appy treats the camera as blind, not
  as empty.

### The workbench camera, shared with Dummy

Two programs can't read the same webcam at once. Dummy's server (`RobotArmControl/server.py`)
opens it while it runs.

**My calls:**
- **"Dummy has the camera"** means Dummy's server answers on `127.0.0.1:8080` *and*
  `/frame.jpg` returns frames that keep changing. If the server runs without vision (its
  `--no-camera` flag, or vision disabled), Appy keeps or reopens the camera itself.
- **When Dummy has the camera**, Appy fetches the workbench frame from it over HTTP, about 2
  a second, and runs its own person detection and face check on it.
  - Today `/frame.jpg` serves the annotated frame (markers and hand drawings on it). A small PR
    in RobotArmControl adds `/frame.jpg?raw=1`, which serves the camera's frame without drawings,
    scaled down to 640 px wide.
  - Until that PR lands, Appy uses the annotated frame, which still works for people.
- **When Dummy's server is off**, Appy opens the workbench camera itself.
- **Handover:** Appy checks every 0.5 s whether Dummy's server answers (a local request, so it's
  cheap). As soon as the port answers, Appy releases the camera. Dummy's capture loop already
  reopens the camera after about 2.5 s of failed reads, so Dummy gets it back without a change
  on its side. A few seconds without vision when Dummy starts is acceptable. If no fresh frame
  comes from Dummy within 10 s, Appy takes the camera back. When Dummy's server stops answering,
  Appy opens the camera again.

### The doorway, and in vs out

- **Setup (my call):** a one-time command, `bin/appy --setup-presence`. It opens a window with a
  snapshot from the laptop camera, Tudor drags a box over the doorway, then it learns his face
  (below). It's saved in `~/.local/share/appy/presence.json`.
- **Left the room:** Tudor's track was last seen with its box mostly (≥50 %) inside the doorway
  area, and no camera sees him for 15 s after that (my call).
- **Corner (deduced):** Tudor isn't seen by any camera, and his last sighting wasn't in the
  doorway. He stays "in the corner" however long it takes, since Appy never decides he left
  because it can't see him.
- **Came back:** Appy sees him again (a face match on any camera) while he's out of the room.
- **His voice:** a turn from Tudor while he's "out" means he's back, but without a greeting,
  since his own turn comes next. Any turn also confirms he's in the room.

### Learning his face (my call)

- **The workbench camera sees no face** (Tudor, 2026-12-04): it looks down at the table and
  only sees part of his body. So setup learns his face at the laptop only. At the bench a body
  counts as him while he's already in the room, with a lower detection bar there (0.20, from a
  live test: working at the bench scored 0.07–0.76, the empty bench 0.01). A body at the bench
  while he's out, or before he's been seen, changes nothing and never triggers a hello.

### Fallbacks

**Tudor (2026-12-04):** the screen lock goes; it's deleted, not kept as a fallback.

**My call:** when the laptop camera is missing, failing, blind (dark), held by another app, or not
set up yet, Appy treats Tudor as in the room: no hello, no bye, no place in the turn. It never
decides he left because it can't see him. When the camera works again it picks up silently from
"in the room".
- **Seeing again after he'd left (fix, 13 Dec 2026):** out (or not seen yet) when the camera went
  blind, he stays so when it sees again, and the next sighting is a normal arrival: the hello
  with the real time away. Live, he left at 16:03, the room went dark, and coming back at ~17:30
  with the light on was a silent "corner", then an opener 26 s later. In the room when it went
  blind: as above, the corner, silently, even if he left during the blind stretch.
- **The workbench camera is unreachable:** the workbench is simply never seen, so time there
  counts as "the corner". No bye, since he didn't go through the doorway.
- **Off switch:** `APPY_PRESENCE=0`. `APPY_PRESENCE_CAMERAS=laptop` uses only the laptop camera.

### What Appy says in 2a

- **Hello:** the first time Appy sees him each day, or when he comes back after leaving through
  the doorway (**Tudor**). The last hello's time is kept on disk, so restarting Appy doesn't
  greet him again the same day (my call: with restarts during development, "first after
  Appy starts" would repeat). It's a short model turn that knows
  the time of day, how long he was gone (if he left), and where he is.
- **The hallway doesn't count (Tudor, 2026-12-04):** the laptop camera sees past the door into
  the hallway. In walk test 2 his track followed him out there, every hallway sighting counted as
  "passing the doorway", and the bye never came. A box in the doorway box but shorter than 80% of
  it is further off (live: him in the doorway 93%, three steps into the hallway 70%), and ignored.
- **Furniture (my call, 2026-12-04):** with nobody in view the detector still finds the empty
  chair (0.17-0.57). Setup learns these spots (`--furniture`: 15 s out of view), and Appy adds
  to them while he's at the workbench or out (same spot 10 s, no face). A box in one of them is
  nobody, so the chair can't inherit his name.
- **Live test with Appy (2026-12-04):** hello, desk, workbench, bye, silent return all worked.
  Changed after it: the bye comes 2 s after he's lost in the doorway, not 15 (4 s was still "a bit late") (Tudor: "you can't
  hear him after you've left for that long"); the blind spot is worded "somewhere the cameras
  can't see (probably by the printer/whiteboard)" since anywhere unseen counts; a name picked up
  without his face lasts 10 s unless a face confirms it, 3 s if the box never moves (the pushed-out
  chair got his name and kept it). Video calls: Tudor quits Appy for those, so the camera
  hand-over stays as it is (Discord never retried after its first try failed).
- **A bye every time he leaves (Tudor, 2026-12-04):** no "not right after talking" rule.
  The bye comes as he steps through the door: in the doorway box and under 88% of its height
  he's past the threshold walking away (standing in it is 93%). Before, the camera kept seeing
  him a few steps into the hallway (80-85%), and with the 2 s wait and the reply the bye came
  6-7 s after he left, out of earshot. Out, he's back only at 90% or more.
  Still late: the model took 0.8 s (warm) to 11 s (cold cache). So the bye is ready-made
  (presence/byes.py, 20 short lines, audio made at startup, no repeats until all are used), played
  at once and recorded in the history (Agent.record_said) so Appy knows it said it (Tudor OK'd).
  One sighting is no longer enough (many byes came with him still in the room): the last two in
  the doorway have to agree (same spot, both short enough), or the last three get shorter, walking
  away. Taller than the doorway is passing it inside the room. Seen in the room within 5 s of the
  bye, he never left: no hello.
- **How long, not since when (2026-12-04):** the stamp said "02:31 PM" and the place "since
  14:28", and the model made it "nearly an hour". The place now says "for 3 min" / "for 2 h 15
  min" (nothing under 2 min), and the blind spot reads "probably by the printer/whiteboard (out of
  the cameras' view)": 15/15 "where am I?" answers right in a live check.
- **The hello comes once Appy recognises him (Tudor, 2026-12-04):** at the door his face is too
  small to recognise (about 20 px), so the hello comes a few seconds after he walks in, as he
  gets near the desk. Greeting anyone who walks in the door was rejected: a friend or family
  member coming in while he's out would get his welcome back.
- **Short trips (Tudor):** bye always comes on the way out. The hello on his return first came
  only after 10 minutes or more out; after the live tests (2026-12-04) every return gets one
  ("we can tune it later on if it gets annoying"), worded "a quick trip" under 90 s. A shorter
  trip still counts as a break for the break nudge.
- **Bye:** when he leaves through the doorway (**Tudor**). The draft skipped it within a minute of
  a turn; Tudor dropped that after the live test: a bye every time he leaves.
- **Focus mode:** it still tracks, but there's no hello and no bye (**Tudor**).
- **Moving between places:** says nothing in 2a.
- **Where he is in every turn (my call):** the turn context gets one line, like "Tudor is at the
  workbench (since 10:20)." Then a normal reply can use it ("since you're at the bench...").
- **The turns** go through the turn queue as source `presence`, like the draft: dropped if Tudor
  spoke after it was queued or it waited over 30 s, and never forced to call a tool.

### Interfaces kept for PRs 3 and 4

Alarms and proactivity use `presence.is_present()` and `presence.here_for()`. Both are kept:
"present" means in the room (any place but "out"), and `here_for()` is the time since he last
came into the room.

### Resources

- **The camera light:** the laptop camera's light is on whenever Appy runs (**agreed**).
  Checking only every few seconds would make the light blink instead.
- **GPU:** the person detector shares the GPU with Whisper. It's a tiny model at a few frames a
  second. If CUDA isn't available, it runs on the CPU at fewer frames a second (my call: 2 fps on
  CPU).

## 2b: what Appy says about the place

**Remarks (Tudor's examples set the tone):**
- **Workbench:** "Time for some hardware, sir? Want me to put on some rock?"
- **Coding desk:** "Ah, you're on the clean side. Want me to turn on the lights?", or "At the
  main desk, I see. Here are today's tasks. Software, research, or just lounging?"
- **Printer/whiteboard corner:** "Doing some brainstorming, or checking the printer? Want me to
  turn on the lamp?"

**How (my calls, agreed with Tudor):**
- The model writes each remark from the place, the time of day and the desk agenda, so it
  doesn't repeat itself. Tudor's examples go in the instructions as the tone to aim for.
- Offers use what Appy already has: music, the LED strip, the power strip outlets (the lamp),
  and the desk's to-do card. A "yes" is a normal turn.
- **Settle first:** a place gets a remark only after he's been there for about a minute.
- **Once per place per stretch:** after a remark, that place says nothing for an hour.
- **Break nudge (Tudor):** the next remark at a place where he's been for an hour without a real
  break is a break suggestion ("How about a break, boss? You've been at it for an hour.").
  Then the hour starts over.
  - **What counts as a break (my call, agreed):** leaving the room, or being away from that
    place for 10 minutes or more. A two-minute printer trip doesn't reset it.
- **Banter mode only.** Focus mode says nothing (**Tudor**, his standing rule for anything Appy
  starts on its own).
- Hello and bye always happen (in banter), even right after a remark.

## Code layout (my call)

`presence.py` (the screen lock) is deleted and replaced by a package, `presence/`, which exports
what `main.py`, alarms and proactivity use (`is_present`, `here_for`, `heard`).

## Builds and tests

- **Pure logic, tested without cameras:**
  - The tracker and identities (`presence/tracker.py`).
  - The place machine (`presence/places.py`): sightings in → place and events out, with a fake
    clock.
  - The remark rules (`presence/remarks.py`).
  - Tests replay recorded sightings (no images): leaving through the doorway, walking to the
    corner, back turned at the workbench, a friend entering, a friend and Tudor leaving
    together, darkness, Dummy's server starting and stopping.
- **Cameras and models** (`presence/vision.py`) sit behind a small interface, so tests feed
  fake detections.
- **Live check:** `dev/check_presence.py` is extended so the hello, bye and remark turns are
  checked against Gemma for tone and length, like the draft's check.
- **On Tudor's machine:** a dev command prints the place live (`dev/watch_presence.py`), so
  he can walk around and see what Appy thinks before any speech is wired in.

## Left to the builder

- Exact thresholds beyond those above (IoU, face distance), tuned on the real cameras.
- The setup window's toolkit (OpenCV's own window is fine).
- How the turn context line is worded.
